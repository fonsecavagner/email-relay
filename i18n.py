# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Tradução da interface (i18n) do Email Relay.

O português do Brasil é o idioma de origem: **a chave é o próprio texto em
pt-BR** (`_("Contas")`). Assim o código continua legível e uma frase que
ainda não foi traduzida aparece em português, nunca em branco.

Catálogos
- Padrão (vêm com o programa):  `locales/<idioma>.json`
  `{"Texto em português": "Translation"}`. O `locales/pt-BR.json` é a lista
  das frases usadas no código (extraída por `tools/extract_strings.py`).
- Do administrador:             `<pasta do config>/locales/<idioma>.json`
  (normalmente `/etc/email-relay/locales/`). Só guarda o que foi mudado ou
  completado pela aba **Idiomas** da tela web; por cima do padrão.

Interpolação: `_("Enviadas em {n} horas", n=3)` usa `str.format`.
"""
from __future__ import annotations

import json
import os
import string
import threading
from pathlib import Path

SOURCE_LOCALE = "pt-BR"
LANGUAGES = {
    "pt-BR": "Português (Brasil)",
    "en": "English",
    "es": "Español",
    "zh-Hans": "简体中文",
}
DEFAULT_LOCALE = SOURCE_LOCALE
BUILTIN_DIR = Path(__file__).resolve().parent / "locales"

# apelidos aceitos no config (language): "pt", "pt_br", "en-US", "zh", "zh_CN"...
_ALIASES = {
    "pt": "pt-BR", "pt-br": "pt-BR", "pt_br": "pt-BR", "ptbr": "pt-BR", "br": "pt-BR",
    "en": "en", "en-us": "en", "en_us": "en", "en-gb": "en", "english": "en", "inglês": "en",
    "es": "es", "es-es": "es", "es_es": "es", "es-419": "es", "spanish": "es", "español": "es",
    "zh": "zh-Hans", "zh-cn": "zh-Hans", "zh_cn": "zh-Hans", "zh-hans": "zh-Hans", "zh_hans": "zh-Hans",
    "zh-sg": "zh-Hans",
    "chinese": "zh-Hans", "mandarim": "zh-Hans",
}


def normalize_locale(value) -> str:
    """Converte o valor do config para um idioma suportado (padrão: pt-BR)."""
    text = str(value or "").strip().lower().replace(" ", "")
    for code in LANGUAGES:
        if code.lower() == text:
            return code
    return _ALIASES.get(text, DEFAULT_LOCALE)


def is_supported(value) -> bool:
    """True se o valor é um idioma suportado ou um apelido conhecido."""
    text = str(value or "").strip().lower().replace(" ", "")
    return text in _ALIASES or any(code.lower() == text for code in LANGUAGES)


def placeholders(text: str) -> set:
    """Campos `{nome}` usados numa frase (para conferir as traduções)."""
    names = set()
    try:
        for _lit, field, _spec, _conv in string.Formatter().parse(str(text)):
            if field:
                names.add(field.split(".")[0].split("[")[0])
    except ValueError:
        pass
    return names


def _load(path: Path) -> dict:
    """Lê um catálogo; aceita dict (traduções) ou lista (frases do pt-BR)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(raw, list):
        return {str(k): str(k) for k in raw if str(k)}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if str(k) and isinstance(v, str)}
    return {}


def atomic_write_private(path: Path, data: str) -> None:
    """Grava JSON (0600, troca atômica) — o catálogo do administrador."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            os.unlink(tmp)


class Translator:
    """Tradutor de um idioma, com padrão + ajustes do administrador."""

    def __init__(self, locale: str = DEFAULT_LOCALE, builtin_dir: Path | None = None,
                 user_path: Path | None = None):
        self.locale = normalize_locale(locale)
        self.builtin_dir = Path(builtin_dir or BUILTIN_DIR)
        self.user_path = Path(user_path) if user_path else None
        self._lock = threading.Lock()
        self._builtin: dict = {}
        self._user: dict = {}
        self._sources: list = []
        self.reload()

    # -- arquivos --------------------------------------------------------
    @property
    def builtin_path(self) -> Path:
        return self.builtin_dir / f"{self.locale}.json"

    @property
    def source_path(self) -> Path:
        return self.builtin_dir / f"{SOURCE_LOCALE}.json"

    def reload(self) -> None:
        with self._lock:
            self._sources = list(_load(self.source_path))
            if self.locale == SOURCE_LOCALE:
                self._builtin, self._user = {}, {}
            else:
                self._builtin = _load(self.builtin_path)
                self._user = _load(self.user_path) if self.user_path else {}

    def signature(self):
        """Estado dos arquivos, para recarregar só quando algo mudou."""
        marks = []
        for path in (self.source_path, self.builtin_path, self.user_path):
            if path is None:
                continue
            try:
                st = path.stat()
                marks.append((str(path), st.st_mtime_ns, st.st_size))
            except OSError:
                marks.append((str(path), 0, 0))
        return (self.locale, tuple(marks))

    # -- tradução --------------------------------------------------------
    def get(self, text: str) -> str | None:
        """Tradução efetiva (None = sem tradução: mostrar o original)."""
        if text in self._user and self._user[text].strip():
            return self._user[text]
        value = self._builtin.get(text)
        return value if value and value.strip() else None

    def tr(self, text, **kwargs) -> str:
        text = str(text)
        out = text if self.locale == SOURCE_LOCALE else (self.get(text) or text)
        if kwargs:
            if out != text and placeholders(out) != placeholders(text):
                # tradução com campos trocados: usa o padrão ou o original
                fallback = self.builtin_value(text) if self.locale != SOURCE_LOCALE else None
                out = fallback if fallback and placeholders(fallback) == placeholders(text) else text
            try:
                out = out.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                # tradução com campo errado: cai para o original formatado
                try:
                    out = text.format(**kwargs)
                except (KeyError, IndexError, ValueError):
                    pass
        return out

    __call__ = tr

    def status(self, text: str) -> str:
        """'source' | 'default' | 'custom' | 'missing'."""
        if self.locale == SOURCE_LOCALE:
            return "source"
        if text in self._user and self._user[text].strip():
            return "custom"
        if (self._builtin.get(text) or "").strip():
            return "default"
        return "missing"

    def sources(self) -> list:
        """Todas as frases do programa (pt-BR), em ordem."""
        return list(self._sources)

    def stats(self) -> tuple[int, int]:
        keys = self._all_keys()
        done = sum(1 for k in keys if self.status(k) in ("source", "default", "custom"))
        return done, len(keys)

    def _all_keys(self) -> list:
        keys = list(self._sources)
        for extra in (self._builtin, self._user):
            for key in extra:
                if key not in keys:
                    keys.append(key)
        return keys

    # -- edição (aba Idiomas) --------------------------------------------
    def builtin_value(self, text: str) -> str | None:
        value = self._builtin.get(text)
        return value if value and value.strip() else None

    def user_values(self) -> dict:
        return dict(self._user)

    def save_changes(self, changes: dict, removed=()) -> int:
        """Aplica traduções (texto->tradução) e remoções; grava o arquivo."""
        if self.locale == SOURCE_LOCALE:
            raise ValueError("o português (origem) não é editado: as frases vêm do código")
        if not self.user_path:
            raise ValueError("sem caminho para gravar o catálogo")
        with self._lock:
            user = dict(self._user)
            for text, value in changes.items():
                value = str(value or "").strip()
                if not value or value == self.builtin_value(text):
                    user.pop(text, None)  # igual ao padrão: volta a seguir o padrão
                else:
                    user[text] = value
            for text in removed:
                user.pop(text, None)
            atomic_write_private(self.user_path,
                                 json.dumps(dict(sorted(user.items())), ensure_ascii=False, indent=2) + "\n")
            self._user = user
        return len(changes)


def user_catalog_path(config_path, locale: str) -> Path:
    return Path(config_path).resolve().parent / "locales" / f"{normalize_locale(locale)}.json"


_cache: dict = {}
_cache_lock = threading.Lock()


def translator_for(config_path, data=None, builtin_dir=None) -> Translator:
    """Tradutor do idioma do config (recarrega quando os arquivos mudam)."""
    locale = normalize_locale((data or {}).get("language"))
    key = (str(config_path), locale, str(builtin_dir or BUILTIN_DIR))
    candidate = Translator(locale, builtin_dir, user_catalog_path(config_path, locale))
    signature = candidate.signature()
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == signature:
            return hit[1]
        _cache[key] = (signature, candidate)
        return candidate


def forget_cache() -> None:
    with _cache_lock:
        _cache.clear()
