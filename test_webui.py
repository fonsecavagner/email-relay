#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""Teste da interface web (Streamlit AppTest) sem subir servidor.

Cobre o caminho que quebrava a tela: conta cadastrada mas nenhuma marcada
como padrao (is_default=False) — a selecao inicial nao pode lancar
StopIteration. Tambem exercita config vazia e conta padrao explicita.

Cada cenario roda num processo filho proprio: o ConfigStore da web e
cacheado por recurso (@st.cache_resource) e a chave de segredos pertence ao
config de cada cenario, entao reaproveitar o processo misturaria lojas.
Uso: .venv/bin/python test_webui.py [cenario]
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SCENARIOS = ("sem-padrao", "vazio", "com-padrao")


def _run_scenario(name: str) -> int:
    """Roda UM cenario neste processo (filho). Retorna 0 se a tela abriu."""
    cfg = Path(os.environ["WEBUI_TEST_CONFIG"])
    # A webui resolve o config por EMAIL_RELAY_CONFIG: aponta para o
    # temporario do cenario (com a sua propria secret.key) antes de rodar.
    os.environ["EMAIL_RELAY_CONFIG"] = str(cfg)
    from config import ConfigStore, hash_password, new_account

    store = ConfigStore(str(cfg))

    hashed = hash_password("senha-de-teste")
    store.update_settings(web_password=hashed)

    def add(**overrides):
        acc = new_account()
        acc.update(
            name="Servico Teste",
            provider="microsoft365",
            host="smtp.office365.com",
            port=587,
            security="starttls",
            username="svc@empresa.com.br",
            auth_method="oauth2",
            client_id="abc-123",
            refresh_token="token-falso",
            enabled=True,
            is_default=False,
        )
        acc.update(overrides)
        return store.persist_account(acc)

    if name == "sem-padrao":
        add(is_default=False)
    elif name == "com-padrao":
        add(name="Segunda", username="segunda@empresa.com.br", is_default=False)
        add(name="Padrao", username="padrao@empresa.com.br", is_default=True)
    elif name == "vazio":
        pass
    else:
        print(f"cenario desconhecido: {name}")
        return 2

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(HERE / "webui.py"), default_timeout=60)
    at.session_state["auth"] = hashed  # ja autenticado
    at.run(timeout=60)
    if at.exception:
        print(f"[{name}] EXCECAO na tela:")
        for exc in at.exception:
            for line in (getattr(exc, "stack_trace", None) or [str(exc)]):
                print("   ", line)
        return 1
    titles = [t.value or "" for t in at.title]
    if not any("Email Relay" in t for t in titles):
        print(f"[{name}] titulo nao renderizou: {titles!r}")
        return 1
    destinos = [t for t in at.text_input if t.label == "Enviar teste para"]
    if not destinos:
        print(f"[{name}] campo 'Enviar teste para' nao encontrado")
        return 1
    if name == "com-padrao":
        destinos[0].set_value("outro@exemplo.com").run(timeout=60)
        if at.exception:
            print("[com-padrao] EXCECAO ao trocar o destino do teste")
            return 1
    print(f"[ok] cenario '{name}': tela abre sem excecao")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in SCENARIOS:
        return _run_scenario(sys.argv[1])

    failures = []
    for name in SCENARIOS:
        tmp = Path(tempfile.mkdtemp(prefix="webui-test-"))
        cfg = tmp / "config.json"
        env = dict(os.environ, WEBUI_TEST_CONFIG=str(cfg))
        env.pop("EMAIL_RELAY_CONFIG", None)
        proc = subprocess.run(
            [sys.executable, str(HERE / "test_webui.py"), name],
            cwd=str(HERE),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        out = "\n".join(
            line for line in (proc.stdout + proc.stderr).splitlines()
            if "missing ScriptRunContext" not in line
        ).strip()
        print(out[-2000:] if out else f"(sem saida, codigo {proc.returncode})")
        if proc.returncode != 0:
            failures.append(name)

    if failures:
        print(f"\nFALHA nos cenarios: {failures}")
        return 1
    print("\nTODOS OS TESTES DA WEB PASSARAM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
