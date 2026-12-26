#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Extrai as frases traduzíveis (chamadas `_("...")`, `t("...")`) dos módulos da
interface e grava `locales/pt-BR.json` (a lista do idioma de origem).

Uso:  python3 tools/extract_strings.py           # regrava locales/pt-BR.json
      python3 tools/extract_strings.py --check   # falha se o arquivo estiver velho
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ("webui.py", "tui.py")
NAMES = {"_", "t", "tr"}


def literals(path: Path) -> set:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
        if name not in NAMES:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            if any(ch.isalpha() for ch in first.value):  # só "{code}"/"·" não se traduz
                found.add(first.value)
    return found


def collect() -> list:
    strings = set()
    for name in SOURCES:
        strings |= literals(ROOT / name)
    return sorted(strings)


def main() -> int:
    strings = collect()
    target = ROOT / "locales" / "pt-BR.json"
    text = json.dumps(strings, ensure_ascii=False, indent=2) + "\n"
    if "--check" in sys.argv:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current != text:
            print("locales/pt-BR.json desatualizado: rode python3 tools/extract_strings.py")
            return 1
        print(f"locales/pt-BR.json ok ({len(strings)} frases)")
        return 0
    target.write_text(text, encoding="utf-8")
    print(f"{len(strings)} frases gravadas em {target.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
