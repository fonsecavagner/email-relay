#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Textos traduzíveis do site (pasta site/, que fica fora do branch main).

Lê os elementos `data-i18n="chave"` / `data-i18n-attr="alt,content"` de
site/index.html e site/404.html e gera site/i18n/<idioma>.json:

    python3 tools/site_i18n.py            # regrava pt-BR.json e completa os outros
    python3 tools/site_i18n.py --extract  # só regrava site/i18n/pt-BR.json
    python3 tools/site_i18n.py --check    # falha se faltar chave/tag/campo {x}

Chaves fixas usadas por theme.js (rótulos do tema e da cópia) ficam em EXTRAS.
As traduções já gravadas são preservadas; só as que faltam vão para o modelo
(API compatível com OpenAI, OPENAI_API_KEY).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
PAGES = ("index.html", "404.html")
TARGETS = {"en": "inglês (English)", "es": "espanhol (Español)",
           "zh-Hans": "chinês mandarim simplificado (简体中文)"}
EXTRAS = {
    "lang.label": "Idioma",
    "theme.auto": "Automático", "theme.light": "Claro", "theme.dark": "Escuro",
    "theme.title": "Tema: {tema} (clique para trocar)",
    "copy.done": "Copiado", "copy.manual": "Selecione e copie manualmente", "copy.fail": "Falha",
}
# o pedido de pizza é literal (Pix): fica igual em todos os idiomas
VERBATIM = {"support.title"}
TAGS = re.compile(r"<(/?)([a-z0-9]+)[^>]*>")


VOID = {"meta", "link", "img", "input", "br", "hr", "source", "wbr", "area", "base", "col", "embed"}


class Extract(HTMLParser):
    """Coleta conteúdo (innerHTML, sem decodificar entidades) e atributos."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.found: dict = {}
        self.stack: list = []  # [tag, key, buffer]

    def _open(self, tag, attrs):
        attrs = dict(attrs)
        key = attrs.get("data-i18n")
        if key:
            names = [a.strip() for a in (attrs.get("data-i18n-attr") or "").split(",") if a.strip()]
            for name in names:
                self.found.setdefault(f"{key}.{name}", attrs.get(name) or "")
            if names and "data-i18n-text" not in attrs:
                key = None
        if tag in VOID:
            if self.stack:
                self.stack[-1][2].append(f"<{tag}>")
            return
        self.stack.append([tag, key, []])

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                while len(self.stack) > i:
                    t, key, buf = self.stack.pop()
                    text = "".join(buf).strip()
                    if key and text:
                        self.found.setdefault(key, text)
                    if self.stack:
                        self.stack[-1][2].append(f"<{t}>" + "".join(buf) + f"</{t}>")
                return

    def _text(self, text):
        if self.stack:
            self.stack[-1][2].append(text)  # só o elemento mais interno; o pai recebe na saída

    def handle_data(self, data):
        self._text(data)

    def handle_entityref(self, name):
        self._text(f"&{name};")

    def handle_charref(self, name):
        self._text(f"&#{name};")


def extract() -> dict:
    result = {}
    for page in PAGES:
        parser = Extract()
        parser.feed((SITE / page).read_text(encoding="utf-8"))
        for key, value in parser.found.items():
            result.setdefault(key, value)
    result.update(EXTRAS)
    return dict(sorted(result.items()))


def tag_names(text: str) -> list:
    return sorted(t[1] for t in TAGS.findall(text))


def fields(text: str) -> set:
    return set(re.findall(r"\{[a-z_]+\}", text))


def problems(sources: dict, catalog: dict) -> list:
    out = [f"falta: {k}" for k in sources if not (catalog.get(k) or "").strip()]
    out += [f"tags diferentes: {k}" for k in sources if k in catalog
            and tag_names(catalog[k]) != tag_names(sources[k])]
    out += [f"campos diferentes: {k}" for k in sources if k in catalog
            and fields(catalog[k]) != fields(sources[k])]
    out += [f"obsoleta: {k}" for k in catalog if k not in sources]
    return out


def translate(client, model, keys, sources, target):
    schema = {"type": "object", "additionalProperties": False, "required": ["items"],
              "properties": {"items": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": ["key", "text"],
                  "properties": {"key": {"type": "string"}, "text": {"type": "string"}}}}}}
    payload = [{"key": k, "pt": sources[k]} for k in keys]
    system = (
        f"Você traduz para {target} os textos de uma página web (o site do Email Relay: "
        "relay SMTP local em Python para Microsoft 365, Google e SMTP com OAuth2, AGPL-3.0). "
        "Cada item traz a chave e o texto em português do Brasil. Regras: traduza o texto; "
        "mantenha EXATAMENTE as mesmas tags HTML e a mesma ordem/estrutura (<code>, <b>, <br>, <em>, "
        "<strong>, <span>, <li>, <p>...), os campos entre chaves ({tema}), o Markdown leve, emojis, "
        "setas (↗ ↓), siglas (SMTP, STARTTLS, SSL/TLS, OAuth2, TLS, AGPL-3.0, systemd, sudo, cidr, "
        "CAP_NET_BIND_SERVICE, UMask...), nomes de produto (Email Relay, Microsoft 365, Google, Gmail, "
        "Workspace, Streamlit, Python), caminhos, comandos de terminal e o e-mail pix@vagnerfonseca.com.br. "
        "Comentários dentro de blocos de código (# ...) devem ser traduzidos. Os textos de código "
        "iguais em português, como os itens de lista de comandos, ficam alinhados: conserve os espaços. "
        "Tom: claro, técnico e direto, para administradores de sistemas. Para zh-Hans use chinês "
        "simplificado. Devolva um item por chave recebida, sem acrescentar outras.")
    resp = client.chat.completions.create(
        model=model, max_completion_tokens=20000,
        extra_body={"reasoning": {"effort": "low"}},
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        response_format={"type": "json_schema", "json_schema": {"name": "site", "strict": True, "schema": schema}})
    items = json.loads(resp.choices[0].message.content)["items"]
    return {i["key"]: i["text"].strip() for i in items if i["key"] in keys}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--model", default="gpt-6-sol")
    ap.add_argument("--locale", default=",".join(TARGETS))
    args = ap.parse_args()

    sources = extract()
    folder = SITE / "i18n"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pt-BR.json").write_text(
        json.dumps(sources, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"pt-BR: {len(sources)} textos")
    if args.extract:
        return 0

    codes = [c for c in args.locale.split(",") if c in TARGETS]
    catalogs = {}
    for code in codes:
        path = folder / f"{code}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        catalogs[code] = {k: v for k, v in data.items() if isinstance(v, str) and k in sources}
        for key in VERBATIM:
            catalogs[code][key] = sources[key]
        if not args.check:
            missing = [k for k in sources if k not in VERBATIM and not (catalogs[code].get(k) or "").strip()]
            if missing:
                from openai import OpenAI
                client = OpenAI()
                for start in range(0, len(missing), 25):
                    chunk = missing[start:start + 25]
                    got = translate(client, args.model, chunk, sources, TARGETS[code])
                    for key, text in got.items():
                        if tag_names(text) == tag_names(sources[key]) and fields(text) == fields(sources[key]):
                            catalogs[code][key] = text
                        else:
                            print(f"   descartada (tags/campos): {key}")
                    print(f"{code}: {min(start + 25, len(missing))}/{len(missing)}")
        catalogs[code] = {k: catalogs[code][k] for k in sources if k in catalogs[code]}
        found = problems(sources, catalogs[code])
        print(f"{code}: {len(catalogs[code])}/{len(sources)} textos" +
              (f", {len(found)} problema(s)" if found else ""))
        for line in found[:8]:
            print(f"   {line}")
        if args.check and found:
            return 1
        if not args.check:
            path.write_text(json.dumps(catalogs[code], ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
