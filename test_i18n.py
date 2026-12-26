#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""Testes da tradução (i18n.py) e dos catálogos que vêm com o programa.

Uso: .venv/bin/python test_i18n.py
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import i18n  # noqa: E402
from i18n import (LANGUAGES, SOURCE_LOCALE, Translator, is_supported,  # noqa: E402
                  normalize_locale, placeholders, translator_for)

failures = []


def check(cond, label):
    if cond:
        print(f"[ok] {label}")
    else:
        print(f"[FALHA] {label}")
        failures.append(label)


def main() -> int:
    # idiomas e apelidos
    for value, expected in [("pt-BR", "pt-BR"), ("pt_BR", "pt-BR"), ("en-US", "en"),
                            ("EN", "en"), ("es-419", "es"), ("zh-CN", "zh-Hans"),
                            ("zh-Hans", "zh-Hans"), ("zh_hans", "zh-Hans"),
                            ("francês", "pt-BR"), (None, "pt-BR"), ("", "pt-BR")]:
        check(normalize_locale(value) == expected, f"normalize_locale({value!r}) == {expected}")
    check(set(LANGUAGES) == {"pt-BR", "en", "es", "zh-Hans"}, "4 idiomas suportados")
    check(all(is_supported(v) for v in ("zh", "EN", "pt_br", "es-419", "zh-Hans")), "is_supported")
    check(not is_supported("klingon") and not is_supported(""), "is_supported recusa")

    check(placeholders("Olá {nome}, {n} itens") == {"nome", "n"}, "placeholders")

    # catálogos de origem completos e sem frases repetidas
    sources = json.loads((HERE / "locales" / f"{SOURCE_LOCALE}.json").read_text(encoding="utf-8"))
    check(len(sources) == len(set(sources)) and len(sources) > 50, "pt-BR.json sem repetidas")
    for code in LANGUAGES:
        if code == SOURCE_LOCALE:
            continue
        catalog = json.loads((HERE / "locales" / f"{code}.json").read_text(encoding="utf-8"))
        missing = [k for k in sources if not catalog.get(k, "").strip()]
        wrong = [k for k, v in catalog.items() if placeholders(v) != placeholders(k)]
        check(not missing and not wrong, f"{code}.json traduzido ({len(sources)} frases)")

    proc = subprocess.run([sys.executable, str(HERE / "tools" / "check_locales.py")],
                          capture_output=True, text=True)
    check(proc.returncode == 0, "tools/check_locales.py")
    proc = subprocess.run([sys.executable, str(HERE / "tools" / "extract_strings.py"), "--check"],
                          capture_output=True, text=True)
    check(proc.returncode == 0, "locales/pt-BR.json em dia com o código")

    # tradutor: padrão, campos e ajuste do administrador
    tmp = Path(tempfile.mkdtemp(prefix="i18n-test-"))
    builtin = tmp / "builtin"
    builtin.mkdir()
    (builtin / "pt-BR.json").write_text(json.dumps(["Salvar", "Enviadas {n}"], ensure_ascii=False))
    (builtin / "en.json").write_text(json.dumps({"Salvar": "Save", "Enviadas {n}": "{n} sent"}))
    cfg = tmp / "config.json"
    tr = Translator("en", builtin, tmp / "user-en.json")
    check(tr.tr("Salvar") == "Save", "tradução padrão")
    check(tr.tr("Enviadas {n}", n=3) == "3 sent", "campos {n}")
    check(tr.tr("Desconhecida") == "Desconhecida", "sem tradução mostra o original")
    check(tr.status("Salvar") == "default" and tr.status("Desconhecida") == "missing", "situação")
    check(Translator("pt-BR", builtin).tr("Salvar") == "Salvar", "origem não traduz")

    tr.save_changes({"Salvar": "Store", "Desconhecida": "Unknown", "Enviadas {n}": "x"})
    user_path = tmp / "user-en.json"
    check(user_path.exists(), "catálogo do administrador gravado")
    check(stat.S_IMODE(user_path.stat().st_mode) == 0o600, "catálogo 0600")
    tr2 = Translator("en", builtin, user_path)
    check(tr2.tr("Salvar") == "Store" and tr2.status("Salvar") == "custom", "ajuste prevalece")
    check(tr2.tr("Desconhecida") == "Unknown", "tradução que faltava completada")
    check(tr2.tr("Enviadas {n}", n=2) == "2 sent", "campo errado cai para o padrão")
    tr2.save_changes({"Salvar": "Save"})  # igual ao padrão: volta a seguir
    check(Translator("en", builtin, user_path).status("Salvar") == "default", "igual ao padrão = padrão")
    tr2.save_changes({}, removed=list(tr2.user_values()))
    check(not Translator("en", builtin, user_path).user_values(), "restaurar padrão")
    try:
        Translator("pt-BR", builtin, tmp / "x.json").save_changes({"Salvar": "S"})
        check(False, "origem recusa edição")
    except ValueError:
        check(True, "origem recusa edição")

    # translator_for: escolhe pelo config, sem quebrar com language inválido
    os.environ["EMAIL_RELAY_CONFIG"] = str(cfg)
    i18n.forget_cache()
    check(translator_for(cfg, {"language": "es"}).locale == "es", "translator_for pelo config")
    check(translator_for(cfg, {"language": "klingon"}).locale == "pt-BR", "language inválido = pt-BR")
    check(translator_for(cfg, {}).locale == "pt-BR", "sem language = pt-BR")

    print()
    if failures:
        print(f"FALHAS: {failures}")
        return 1
    print("TODOS OS TESTES DE I18N PASSARAM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
