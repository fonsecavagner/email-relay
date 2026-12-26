#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Confere os catálogos de tradução: toda frase do pt-BR existe nos outros
idiomas, sem tradução vazia e com os mesmos campos `{nome}` do original.
Uso:  python3 tools/check_locales.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from i18n import LANGUAGES, SOURCE_LOCALE, placeholders  # noqa: E402


def main() -> int:
    folder = ROOT / "locales"
    sources = json.loads((folder / f"{SOURCE_LOCALE}.json").read_text(encoding="utf-8"))
    problems = 0
    for code in LANGUAGES:
        if code == SOURCE_LOCALE:
            continue
        path = folder / f"{code}.json"
        catalog = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        missing = [k for k in sources if not (catalog.get(k) or "").strip()]
        wrong = [k for k, v in catalog.items() if k in sources and placeholders(v) != placeholders(k)]
        extra = [k for k in catalog if k not in sources]
        print(f"{code}: {len(sources) - len(missing)}/{len(sources)} traduzidas, "
              f"{len(wrong)} com campos diferentes, {len(extra)} obsoletas")
        for key in missing[:5]:
            print(f"   falta: {key[:80]!r}")
        for key in wrong[:5]:
            print(f"   campos: {key[:80]!r}")
        problems += len(missing) + len(wrong)
    if problems:
        print(f"\n{problems} problema(s)")
        return 1
    print("Catálogos ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
