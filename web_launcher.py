#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Launcher da interface web (Streamlit) do Email Relay.

Le `web_listen_host`/`web_listen_port` do mesmo config.json do relay e sobe o
Streamlit nesses enderecos. E o que a unit email-relay-web.service executa:
assim, mudar a escuta pela aba Rede da propria web (que grava o config e
reinicia o servico) passa a valer sem editar a unit na mao.

Uso direto (manual, sem servico): continua valendo o comando classico
    streamlit run webui.py --server.port 8501 --server.address 0.0.0.0
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from config import normalize_listen_host, normalize_web_theme, resolve_config_path  # noqa: E402


def _web_bind() -> tuple[str, int]:
    host = "0.0.0.0"
    port = 8501
    try:
        data = json.loads(resolve_config_path().read_text(encoding="utf-8"))
    except Exception:
        return host, port
    host = normalize_listen_host(data.get("web_listen_host", host))
    try:
        port = int(data.get("web_listen_port", port) or port)
    except (TypeError, ValueError):
        port = 8501
    if not (1 <= port <= 65535):
        port = 8501
    return host, port


def _web_theme() -> str:
    try:
        data = json.loads(resolve_config_path().read_text(encoding="utf-8"))
    except Exception:
        return "dark"
    return normalize_web_theme(data.get("web_theme", "dark"))


def build_argv(host: str, port: int, theme: str = "dark") -> list:
    """Argumentos do Streamlit (funcao pura, testavel sem subir o servidor)."""
    webui = str(HERE / "webui.py")
    argv = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        webui,
        "--server.port",
        str(port),
        "--server.address",
        host,
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--server.maxUploadSize",
        "1",
        "--client.toolbarMode",
        "minimal",
        "--theme.primaryColor",
        "#2F6FDB",
        "--theme.base",
        normalize_web_theme(theme),
        # Segurança explícita (padrões do Streamlit, fixados para não mudarem
        # numa atualização): proteção XSRF em formulários/websocket e CORS.
        "--server.enableXsrfProtection",
        "true",
        "--server.enableCORS",
        "true",
        "--server.runOnSave",
        "false",
        "--server.maxMessageSize",
        "16",
    ]
    if normalize_web_theme(theme) == "dark":
        argv += ["--theme.backgroundColor", "#0F172A", "--theme.secondaryBackgroundColor", "#1E293B",
                 "--theme.textColor", "#E2E8F0"]
    return argv


def main() -> None:
    host, port = _web_bind()
    theme = _web_theme()
    argv = build_argv(host, port, theme)
    cfg = resolve_config_path()
    cert, key = cfg.parent / "web.crt", cfg.parent / "web.key"
    try:
        https = json.loads(cfg.read_text(encoding="utf-8")).get("web_https", True)
    except Exception:
        https = True
    if https and cert.is_file() and key.is_file():
        if key.stat().st_mode & 0o077:
            print(f"AVISO: {key} legível por outros usuários (modo {oct(key.stat().st_mode & 0o777)}); "
                  f"use: chmod 600 {key}", file=sys.stderr)
        argv += ["--server.sslCertFile", str(cert), "--server.sslKeyFile", str(key)]
    elif https:
        print("AVISO: web_https ligado, mas web.crt/web.key não existem; a tela sobe em HTTP.",
              file=sys.stderr)
    # Mantem o diretorio de trabalho no projeto (imports relativos da webui).
    os.chdir(HERE)
    print(f"Email Relay web: escutando em {host}:{port} (config)", flush=True)
    os.execv(sys.executable, argv)


if __name__ == "__main__":
    main()
