#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
mailq local do Email Relay: lista a fila (spool) do relay, no formato
classico do Postfix, sem depender do Postfix.

Uso:
  mailq                 lista new/ (+ cur/ e dead/ sinalizadas)
  mailq --help | -h     ajuda
  mailq ID [ID ...]     mostra uma mensagem (headers + ultimo erro)
  mailq --dead          so as mortas (dead/)
  mailq -v              verboso (mostra o ultimo erro de cada uma)

Config/fila: $EMAIL_RELAY_CONFIG (padrao ~/.config/email-relay/config.json);
o spool fica ao lado do config. Como servico, /etc/email-relay/config.json
(spool em /etc/email-relay/spool/{new,cur,dead}); rode como o usuario do
servico ou com sudo se o spool nao for legivel pelo seu usuario.

Instalacao (feita pelo install.sh):
  sudo install -m0755 mailq_local.py /usr/local/sbin/mailq-relay
  sudo ln -sf /usr/local/sbin/mailq-relay /usr/local/sbin/mailq
(/usr/local/sbin vem antes de /usr/bin no PATH padrao, entao este mailq
prevalece sobre o /usr/bin/mailq do Postfix sem tocar no binario dele.)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

try:
    from config import resolve_config_path, spool_dir_for
except Exception:  # executando instalado fora do projeto, sem config.py ao lado
    def resolve_config_path() -> Path:  # type: ignore[no-redef]
        env = os.environ.get("EMAIL_RELAY_CONFIG")
        if env:
            return Path(env).expanduser()
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
        return base / "email-relay" / "config.json"

    def spool_dir_for(config_path: Path) -> Path:  # type: ignore[no-redef]
        return Path(config_path).parent / "spool"


SERVICE_CONFIG = Path("/etc/email-relay/config.json")


def _resolve_effective_config() -> Path:
    """Config a usar: $EMAIL_RELAY_CONFIG, senao o do servico se existir,
    senao o padrao do usuario.

    O mailq e usado sobretudo como root/administrador olhando a fila do
    servico; sem isto, como root ele procuraria /root/.config/... (vazio)
    em vez de /etc/email-relay/spool. Se o config do usuario ja tiver um
    spool com mensagens e o do servico nao, o do usuario prevalece.
    Como usuario comum, /etc/email-relay (0750, dono emailrelay) nem pode
    ser examinado: o stat do config do servico da PermissionError. Nesse
    caso tratamos como "servico instalado" e devolvemos o caminho dele,
    para o main() cair na mensagem amigavel de permissao (sem traceback).
    """
    env = os.environ.get("EMAIL_RELAY_CONFIG")
    if env:
        return Path(env).expanduser()
    user_cfg = resolve_config_path()
    try:
        user_spool = spool_dir_for(user_cfg)
        user_has = user_spool.is_dir() and any(user_spool.glob("*/*.json"))
    except OSError:
        user_has = False
    if user_has:
        return user_cfg
    try:
        if SERVICE_CONFIG.is_file():
            return SERVICE_CONFIG
    except PermissionError:
        return SERVICE_CONFIG
    except OSError:
        pass
    return user_cfg


STATE_LABEL = {
    "new": "pendente",
    "cur": "enviando",
    "dead": "MORTA (dead/)",
}


def _load_meta(jf: Path) -> dict | None:
    try:
        return json.loads(jf.read_text(encoding="utf-8"))
    except Exception:
        return None


def _fmt_when(meta: dict) -> str:
    ts = meta.get("created")
    if not ts:
        return "?"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%a %b %d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "?"


def _items(spool: Path, states: tuple[str, ...]) -> list[tuple[str, dict]]:
    found: list[tuple[str, dict]] = []
    for state in states:
        folder = spool / state
        try:
            is_dir = folder.is_dir()
        except PermissionError:
            raise
        if not is_dir:
            continue
        for jf in sorted(folder.glob("*.json")):
            meta = _load_meta(jf)
            if meta is not None:
                found.append((state, meta))
    return found


def _print_line(state: str, meta: dict, verbose: bool) -> None:
    qid = str(meta.get("id") or "?")
    when = _fmt_when(meta)
    size = meta.get("size_bytes") or meta.get("size") or "?"
    attempts = meta.get("attempts", 0)
    sender = meta.get("envelope_from") or "?"
    rcpts = ", ".join(meta.get("rcpts") or []) or "?"
    print(f"{qid}  {when}  {size}  {sender}")
    print(f"            {rcpts}")
    if meta.get("subject"):
        print(f"            assunto: {meta['subject']}")
    print(f"            ({STATE_LABEL.get(state, state)} · tentativas: {attempts})")
    err = str(meta.get("last_error") or "").strip()
    if verbose and err:
        print(f"            ultimo erro: {err[:300]}")
    elif state == "dead" and err:
        print(f"            ultimo erro: {err[:200]}")


def _print_one(spool: Path, ident: str) -> bool:
    """Mostra headers e ultimo erro de uma mensagem pelo id (ou prefixo)."""
    for state in ("new", "cur", "dead"):
        folder = spool / state
        if not folder.is_dir():
            continue
        for jf in sorted(folder.glob("*.json")):
            meta = _load_meta(jf)
            if meta is None:
                continue
            qid = str(meta.get("id") or "")
            if qid == ident or qid.startswith(ident):
                print(f"[{qid}] estado={state} ({STATE_LABEL.get(state, state)})")
                print(f"  de: {meta.get('envelope_from', '?')}")
                print(f"  para: {', '.join(meta.get('rcpts') or []) or '?'}")
                print(f"  tentativas: {meta.get('attempts', 0)}")
                err = str(meta.get("last_error") or "").strip()
                if err:
                    print(f"  ultimo erro: {err}")
                eml = folder / f"{qid}.eml"
                if eml.is_file():
                    try:
                        raw = eml.read_bytes()
                    except OSError as exc:
                        print(f"  (nao foi possivel ler a mensagem: {exc})")
                        return True
                    head = raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
                    text = head.decode("utf-8", "replace")
                    if text.strip():
                        print("  --- headers ---")
                        for line in text.splitlines():
                            print(f"  {line}")
                return True
    print(f"mailq: mensagem nao encontrada: {ident}", file=sys.stderr)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mailq",
        description="Lista a fila do Email Relay local (spool new/cur/dead).",
    )
    parser.add_argument("ids", nargs="*", help="id(s) de mensagem para detalhar")
    parser.add_argument("--dead", action="store_true", help="lista apenas as mensagens mortas (dead/)")
    parser.add_argument("-v", "--verbose", action="store_true", help="mostra o ultimo erro de cada mensagem")
    args = parser.parse_args(argv)

    cfg = _resolve_effective_config()
    spool = spool_dir_for(cfg)

    try:
        spool_exists = spool.is_dir()
    except PermissionError:
        print(
            f"mailq: sem permissao para ler a fila em {spool} (usuario {os.getuid()}). "
            "Como servico, rode com sudo ou como o usuario do servico, ex.: "
            "sudo mailq",
            file=sys.stderr,
        )
        return 1
    if not spool_exists:
        print(f"Mail queue is empty (spool nao encontrado em {spool})")
        return 0

    if args.ids:
        ok = True
        for ident in args.ids:
            try:
                if not _print_one(spool, ident):
                    ok = False
            except PermissionError:
                print(f"mailq: sem permissao para ler {spool}; rode com sudo.", file=sys.stderr)
                return 1
        return 0 if ok else 1

    states = ("dead",) if args.dead else ("new", "cur", "dead")
    try:
        items = _items(spool, states)
    except PermissionError:
        print(
            f"mailq: sem permissao para ler a fila em {spool}. "
            "Rode com sudo (a fila do servico pertence ao usuario emailrelay).",
            file=sys.stderr,
        )
        return 1
    if not items:
        alvo = "dead/" if args.dead else "new/, cur/ e dead/"
        print(f"Mail queue is empty (nada em {alvo}; spool: {spool})")
        return 0

    counts = {s: 0 for s in states}
    for state, meta in items:
        counts[state] += 1
        _print_line(state, meta, args.verbose)

    total = sum(counts.values())
    partes = " · ".join(f"{s}={counts[s]}" for s in states)
    print(f"-- {total} Request(s) -- ({partes}; spool: {spool})")
    if counts.get("dead"):
        print("Dica: corrija a conta e rode `main.py retry <ID>` (ou flush na web/CLI).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
