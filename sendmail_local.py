#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
sendmail local mínimo: substituto de /usr/sbin/sendmail que entrega no
Email Relay local (127.0.0.1:25), sem Postfix.

Compatível com o uso clássico de `mail`, Checkmk/OMD e scripts:
  - lê a mensagem de stdin (com headers, modo -t, ou sem headers com -f/-F);
  - destinatários: -t (headers To/Cc/Bcc), argumentos posicionais, ou -i/-oi/-oem/-odb ignorados;
  - envelope: -f remetente (ou MAIL FROM via -F nome), padrão root@localhost;
  - entrega via SMTP para 127.0.0.1:25 (EMAIL_RELAY_HOST/EMAIL_RELAY_PORT).

Instalação (feita pelo install.sh quando --with-mailutils ou manualmente):
  sudo install -m0755 sendmail_local.py /usr/local/sbin/sendmail-relay
  sudo ln -sf /usr/local/sbin/sendmail-relay /usr/sbin/sendmail

Flags de fila do sendmail classico (-bp/-bq/-v com -bp etc.): como o
Postfix linka /usr/bin/mailq -> /usr/sbin/sendmail, o shim roteia essas
chamadas para o mailq_local.py instalado ao lado (mailq-relay), em vez de
ler o stdin como envio. Assim `mailq`, `sendmail -bp` e `postqueue -p`
listam a fila do relay.
"""
from __future__ import annotations

import os
import smtplib
import sys
from pathlib import Path
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses


def _queue_command() -> Path | None:
    """mailq-relay ao lado deste shim (mesmo diretorio instalado)."""
    here = Path(__file__).resolve().parent
    for cand in (here / "mailq-relay", here / "mailq_local.py",
                 Path("/usr/local/sbin/mailq-relay")):
        if cand.is_file():
            return cand
    return None


def _is_queue_listing(argv: list[str]) -> bool:
    """True para flags de listagem de fila: -bp, -bq, -bl, -bv, -v combinado."""
    for arg in argv:
        if arg in ("-bp", "-bq", "-bl", "-bv"):
            return True
        # Formas combinadas do Postfix/sendmail: -v -bp costuma vir junto.
        if arg.startswith("-b") and any(c in arg for c in "pq"):
            return True
    return False


def _host_port() -> tuple[str, int]:
    host = os.environ.get("EMAIL_RELAY_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("EMAIL_RELAY_PORT", "25"))
    except ValueError:
        port = 25
    return host, port


def _split_recipients(items) -> list[str]:
    """Separa destinatarios colados por virgula/ponto-e-virgula.

    `mail -s assunto "a@ex.com,b@ex.com"` (e variantes com espaco ou `;`)
    chega aqui como UM argumento posicional; sem separar, o relay grava
    `a@ex.com,b@ex.com` como um endereco so e o provedor responde
    `501 5.1.3 Invalid address`. Cortamos em ','/';' fora de <...>,
    extraimos o email de `Nome <email>` e deduplicamos preservando ordem.
    """
    import re

    out: list[str] = []
    seen: set[str] = set()
    for item in items or []:
        text = str(item or "")
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        for ch in text:
            if ch == "<":
                depth += 1
            elif ch == ">" and depth:
                depth -= 1
            if ch in ",;" and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        parts.append("".join(buf))
        for part in parts:
            m = re.search(r"<([^>]*)>", part)
            addr = m.group(1).strip() if m else part.strip().strip("<>").strip()
            if not addr:
                continue
            key = addr.lower()
            if key not in seen:
                seen.add(key)
                out.append(addr)
    return out


def _parse_args(argv: list[str]) -> tuple[str | None, list[str], bool]:
    """Retorna (envelope_from, destinatários posicionais, usar_headers)."""
    sender = None
    recipients: list[str] = []
    use_headers = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-t",):
            use_headers = True
        elif arg in ("-i", "-oi", "-oem", "-odb", "-o", "-F", "-N", "-R", "-V", "-q", "-v", "-v".upper()):
            # -F/-N/-R/-V/-q podem vir com valor no próximo arg ou junto.
            if arg in ("-F", "-N", "-R", "-V", "-q") and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1  # consome o valor (ignora, exceto -f tratado abaixo)
        elif arg == "-f":
            if i + 1 < len(argv):
                sender = argv[i + 1]
                i += 1
        elif arg.startswith("-f") and len(arg) > 2:
            sender = arg[2:]
        elif arg.startswith("-"):
            # flags compostas tipo -i -t já tratadas; demais ignoradas.
            if "t" in arg:
                use_headers = True
            if "-f" in arg:
                # ex.: -if remetente (raro) — não tenta adivinhar além disso.
                pass
        else:
            recipients.append(arg)
        i += 1
    return sender, recipients, use_headers


def _save_for_later(sender: str, recipients: list[str], raw: bytes) -> bool:
    """Daemon parado ou ocupado: guarda para ele recolher depois."""
    import json
    import uuid

    folder = Path(os.environ.get("EMAIL_RELAY_DROP", "/var/spool/email-relay-drop"))
    name = uuid.uuid4().hex
    tmp = folder / f".{name}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), 0o644)
            fh.write(json.dumps({"from": sender, "rcpts": recipients}).encode() + b"\n" + raw)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.rename(folder / f"{name}.msg")
    except OSError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Roteia listagem de fila para o mailq local: sem isto, o `mailq` do
    # Postfix (symlink para este shim) leria o stdin e travaria. Cobre
    # `sendmail -bp` e tambem a invocacao como `mailq`/`postqueue`
    # (argv[0]), inclusive `/usr/bin/mailq` chamado por caminho completo.
    argv0 = Path(sys.argv[0]).name if sys.argv else ""
    if argv0 in ("mailq", "postqueue") or _is_queue_listing(argv):
        mailq = _queue_command()
        if mailq is not None:
            # Sem EMAIL_RELAY_CONFIG no ambiente, aponta para o config do
            # servico se ele existir (o mailq como root olharia o spool dele).
            env = dict(os.environ)
            svc_cfg = Path("/etc/email-relay/config.json")
            if not env.get("EMAIL_RELAY_CONFIG"):
                try:
                    if svc_cfg.is_file():
                        env["EMAIL_RELAY_CONFIG"] = str(svc_cfg)
                except OSError:
                    pass
            import subprocess

            return subprocess.run([sys.executable, str(mailq)], env=env).returncode
        print("sendmail-relay: mailq local nao encontrado; fila indisponivel.", file=sys.stderr)
        return 1
    # -F "Nome <email>" pode definir o remetente em alguns chamadores.
    display_name = None
    cleaned: list[str] = []
    j = 0
    while j < len(argv):
        if argv[j] == "-F" and j + 1 < len(argv):
            display_name = argv[j + 1]
            j += 2
            continue
        cleaned.append(argv[j])
        j += 1
    envelope_from, positional, use_headers = _parse_args(cleaned)

    raw = sys.stdin.buffer.read()
    if not raw:
        print("sendmail-relay: mensagem vazia no stdin", file=sys.stderr)
        return 1

    msg = BytesParser(policy=policy.default).parsebytes(raw)
    header_recipients: list[str] = []
    if use_headers or not positional:
        for field in ("To", "Cc", "Bcc"):
            for _name, addr in getaddresses([str(v) for v in msg.get_all(field, [])]):
                if addr:
                    header_recipients.append(addr)
    # Posicional pode vir colado ("a@ex.com,b@ex.com" num argumento so,
    # comum em `mail`); separa e deduplica preservando a ordem.
    recipients = _split_recipients(positional) or _split_recipients(header_recipients)
    if not recipients:
        print("sendmail-relay: nenhum destinatário (use -t ou argumentos)", file=sys.stderr)
        return 1

    if not envelope_from:
        from_header = msg.get("From", "")
        _n, addr = getaddresses([str(from_header)])[0] if from_header else (None, "")
        envelope_from = addr or None
    if display_name:
        _n, addr = getaddresses([display_name])[0]
        if addr:
            envelope_from = addr
    if not envelope_from:
        envelope_from = "root@localhost"

    # Remove Bcc antes de entregar (não vaza destinatários ocultos).
    if "Bcc" in msg:
        del msg["Bcc"]
        raw = msg.as_bytes()

    host, port = _host_port()
    try:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.ehlo()
            smtp.sendmail(envelope_from, recipients, raw)
    except Exception as exc:  # noqa: BLE001 - CLI deve reportar e sair != 0
        temporary = isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException)
        temporary = temporary or isinstance(exc, smtplib.SMTPServerDisconnected)
        temporary = temporary or 400 <= int(getattr(exc, "smtp_code", 0) or 0) < 500
        if temporary and _save_for_later(envelope_from, recipients, raw):
            print("sendmail-relay: relay indisponível; mensagem guardada para envio.", file=sys.stderr)
            return 0
        print(f"sendmail-relay: falha ao entregar em {host}:{port}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
