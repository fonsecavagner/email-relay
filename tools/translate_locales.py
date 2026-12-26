#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Completa os catálogos `locales/en.json`, `es.json` e `zh-Hans.json` a partir do
`locales/pt-BR.json`, traduzindo as frases que ainda faltam com um modelo de
linguagem (API compatível com OpenAI; usa OPENAI_API_KEY / OPENAI_API_BASE).

As traduções geradas são ponto de partida: revise antes de publicar (dá para
ajustar na aba **Idiomas** da tela web e depois copiar de
`<config>/locales/<idioma>.json` para `locales/`).

Uso:  python3 tools/translate_locales.py [--model gpt-6-sol] [--locale en,es]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from i18n import LANGUAGES, SOURCE_LOCALE, placeholders  # noqa: E402

TARGETS = {"en": "inglês (English, en)", "es": "espanhol (Español, es)",
           "zh-Hans": "chinês mandarim simplificado (简体中文, zh-Hans)"}
CONTEXT = ("Email Relay é uma interface web/TUI e um servidor SMTP local que "
           "encaminha e-mails por contas Microsoft 365 (Graph/OAuth2) ou SMTP com "
           "OAuth2/senha, com fila e reenvio.")
SYSTEM = """Você traduz a interface de um programa para {target}.
Regras: traduza cada frase com fidelidade e de forma curta (a interface é
compacta; rótulos de botão devem caber em ~14 caracteres quando possível).
Mantenha EXATAMENTE iguais os campos entre chaves ({{nome}}), o Markdown
(**negrito**, `código`), emojis, siglas (SMTP, OAuth2, STARTTLS, TLS, Client ID,
Tenant, F7...), nomes de produto (Email Relay, Microsoft 365, Google) e
caminhos/comandos. Use linguagem técnica e direta, como um administrador de
sistemas falaria. Contexto do programa: {context}"""


def translate(client, model, keys, target):
    schema = {"type": "object", "additionalProperties": False,
              "required": ["items"],
              "properties": {"items": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": ["source", "translation"],
                  "properties": {"source": {"type": "string"}, "translation": {"type": "string"}}}}}}
    prompt = "\n".join(json.dumps(k, ensure_ascii=False) for k in keys)
    resp = client.chat.completions.create(
        model=model, max_completion_tokens=16000,
        extra_body={"reasoning": {"effort": "low"}},
        messages=[{"role": "system", "content": SYSTEM.format(target=target, context=CONTEXT)},
                  {"role": "user", "content": prompt}],
        response_format={"type": "json_schema", "json_schema": {"name": "traducao", "strict": True, "schema": schema}})
    items = json.loads(resp.choices[0].message.content)["items"]
    return {i["source"]: i["translation"].strip() for i in items if i["source"] in keys}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6-sol")
    ap.add_argument("--locale", default=",".join(TARGETS))
    args = ap.parse_args()
    from openai import OpenAI

    client = OpenAI()
    folder = ROOT / "locales"
    sources = json.loads((folder / f"{SOURCE_LOCALE}.json").read_text(encoding="utf-8"))
    for code in [c for c in args.locale.split(",") if c in LANGUAGES and c != SOURCE_LOCALE]:
        path = folder / f"{code}.json"
        catalog = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        missing = [k for k in sources if not (catalog.get(k) or "").strip()]
        for start in range(0, len(missing), 40):
            chunk = missing[start:start + 40]
            done = translate(client, args.model, chunk, TARGETS[code])
            for key, value in done.items():
                if placeholders(value) == placeholders(key):
                    catalog[key] = value
            print(f"{code}: {min(start + 40, len(missing))}/{len(missing)}")
        catalog = {k: catalog[k] for k in sources if catalog.get(k)}
        path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                        encoding="utf-8")
        print(f"{path.relative_to(ROOT)}: {len(catalog)} frases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
