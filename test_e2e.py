#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""Teste ponta a ponta: relay local -> 'provedor' falso (SMTP local com AUTH).

Sobe um SMTP falso na porta 3465 que exige usuário/senha e captura as
mensagens, cadastra uma conta apontando para ele, valida, sobe o relay na
2525 e envia e-mails através dele. Uso: .venv/bin/python test_e2e.py
"""
import base64
import json
import os
import smtplib
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from email.message import EmailMessage
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CAPTURED = []
UP_HOST, UP_PORT = "127.0.0.1", 3465
USER, PASS = "remetente@empresa.com", "segredo123"


class FakeHandler(socketserver.StreamRequestHandler):
    def handle(self):
        def send(line):
            self.wfile.write((line + "\r\n").encode())

        send("220 fake ESMTP")
        mail_from, rcpts, data = None, [], []
        authed = False
        while True:
            line = self.rfile.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            cmd = text.split(None, 1)[0].upper() if text else ""
            if cmd in ("EHLO", "HELO"):
                send("250-fake")
                send("250-AUTH LOGIN PLAIN")
                send("250 STARTTLS")
            elif cmd == "AUTH":
                parts = text.split()
                if len(parts) >= 2 and parts[1].upper() == "LOGIN":
                    send("334 VXNlcm5hbWU6")
                    u = base64.b64decode(self.rfile.readline().strip()).decode()
                    send("334 UGFzc3dvcmQ6")
                    p = base64.b64decode(self.rfile.readline().strip()).decode()
                    if u == USER and p == PASS:
                        authed = True
                        send("235 2.7.0 aceito")
                    else:
                        send("535 5.7.8 credenciais recusadas")
                elif len(parts) >= 3 and parts[1].upper() == "PLAIN":
                    raw = base64.b64decode(parts[2]).decode("utf-8", "replace")
                    bits = raw.split("\x00")
                    if len(bits) == 3 and bits[1] == USER and bits[2] == PASS:
                        authed = True
                        send("235 2.7.0 aceito")
                    else:
                        send("535 5.7.8 credenciais recusadas")
                else:
                    send("504 5.5.4 AUTH nao suportado")
            elif cmd == "MAIL":
                if not authed:
                    send("530 5.7.0 AUTH primeiro")
                    continue
                mail_from = text
                rcpts = []
                send("250 OK")
            elif cmd == "RCPT":
                rcpts.append(text)
                send("250 OK")
            elif cmd == "DATA":
                send("354 vai")
                buf = []
                while True:
                    dl = self.rfile.readline()
                    if not dl or dl in (b".\r\n", b".\n"):
                        break
                    buf.append(dl)
                CAPTURED.append({"mail_from": mail_from, "rcpts": list(rcpts),
                                 "data": b"".join(buf).decode("utf-8", "replace")})
                send("250 2.0.0 capturado")
                mail_from, rcpts = None, []
            elif cmd == "RSET":
                mail_from, rcpts = None, []
                send("250 OK")
            elif cmd == "QUIT":
                send("221 tchau")
                break
            else:
                send("250 OK")


class FakeServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def wait_port(port, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    from config import ConfigStore, new_account, validate_account

    tmp = Path(tempfile.mkdtemp(prefix="relay-test-"))
    cfg = tmp / "config.json"
    env = dict(os.environ, EMAIL_RELAY_CONFIG=str(cfg))

    fake = FakeServer((UP_HOST, UP_PORT), FakeHandler)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    store = ConfigStore(str(cfg))
    # Teste em porta alta; o padrão do produto é 0.0.0.0:25 (SMTP) / 0.0.0.0:8501 (web).
    store.data["listen_host"] = "0.0.0.0"
    store.data["listen_port"] = 2525
    store.data["web_listen_host"] = "0.0.0.0"
    store.data["web_listen_port"] = 8501
    acc = new_account()
    acc.update({
        "name": "Teste Local",
        "provider": "custom",
        "host": UP_HOST,
        "port": UP_PORT,
        "security": "none",
        "username": USER,
        "from_address": USER,
        "auth_method": "password",
        "password": PASS,
        "enabled": True,
        "is_default": True,
        "verify_tls": False,
    })
    store.persist_account(acc)

    raw_cfg = json.loads(cfg.read_text(encoding="utf-8"))
    stored_pass = raw_cfg["accounts"][0]["password"]
    assert stored_pass.startswith("enc:v1:"), f"senha não criptografada: {stored_pass!r}"
    assert (tmp / "secret.key").stat().st_mode & 0o777 == 0o600, "secret.key sem permissão 0600"
    print("[ok] senha gravada criptografada (enc:v1) e secret.key 0600")

    dec = store.decrypted(store.accounts[0])
    assert dec["password"] == PASS
    print("[ok] descriptografia round-trip da senha")

    ok, lines = validate_account(dec)
    for line in lines:
        print("   validate:", line)
    assert ok, "validação contra o provedor falso falhou"

    ok, lines = validate_account(dec, test_recipient=USER)
    assert ok, f"send-test falhou: {lines}"
    assert CAPTURED and "Email Relay" in CAPTURED[-1]["data"]
    print("[ok] validate + send-test contra o provedor falso")

    proc = subprocess.Popen(
        [sys.executable, "main.py", "run"],
        cwd=str(HERE), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        assert wait_port(2525), "relay não subiu na porta 2525"
        # Escuta em 0.0.0.0: deve aceitar tanto via loopback quanto via IP local.
        from config import DEFAULT_DATA
        from relay import client_allowed
        local_ips = []
        try:
            for fam, _t, _p, _c, sa in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                # Só IPs aceitos por padrão (redes privadas): em CI/containers o
                # IP costuma ser link-local (169.254/16), fora de allowed_networks,
                # e o "554" nesse caso é o comportamento correto.
                if sa[0] and not sa[0].startswith("127.") \
                        and client_allowed(sa[0], DEFAULT_DATA["allowed_networks"]):
                    local_ips.append(sa[0])
        except OSError:
            pass
        for ip in sorted(set(local_ips)):
            with socket.create_connection((ip, 2525), timeout=2) as probe:
                banner = probe.recv(200).decode("utf-8", "replace")
                assert banner.startswith("220"), f"banner inesperado via IP local {ip}: {banner!r}"
            print(f"[ok] relay escutando tambem no IP local {ip}:2525")
        if not local_ips:
            print("[ok] relay em 0.0.0.0:2525 (sem IP de rede nesta maquina para sondar)")
        msg = EmailMessage()
        msg["From"] = "Outro Nome <remetente@empresa.com>"
        msg["To"] = "destino@cliente.com"
        msg["Subject"] = "Teste via relay local"
        msg.set_content("corpo de teste ponta a ponta")
        with smtplib.SMTP("127.0.0.1", 2525, timeout=30) as smtp:
            smtp.send_message(msg)

        deadline = time.time() + 15
        delivered = None
        while time.time() < deadline:
            for item in CAPTURED:
                if "Teste via relay local" in item["data"]:
                    delivered = item
                    break
            if delivered:
                break
            time.sleep(0.5)
        assert delivered, "mensagem não foi entregue pelo relay ao provedor falso"
        assert "destino@cliente.com" in str(delivered["rcpts"])
        assert "remetente@empresa.com" in delivered["data"]
        print("[ok] relay aceitou, enfileirou e entregou a mensagem (From reescrito)")

        # Regressao: destinatarios colados por virgula NAO sao um endereco
        # so. `mail -s x "a@ex.com,b@ex.com"` / RCPT malformado gravava
        # "a@ex.com,b@ex.com" como um RCPT e o provedor devolvia
        # 501 5.1.3 Invalid address. O relay deve separar em dois RCPTs.
        from relay import split_recipients
        assert split_recipients(["a@ex.com,b@ex.com"]) == ["a@ex.com", "b@ex.com"]
        assert split_recipients(["a@ex.com; b@ex.com"]) == ["a@ex.com", "b@ex.com"]
        assert split_recipients(["Nome <a@ex.com>, b@ex.com"]) == ["a@ex.com", "b@ex.com"]
        assert split_recipients(["a@ex.com", "A@EX.COM"]) == ["a@ex.com"]
        msg_multi = EmailMessage()
        msg_multi["From"] = USER
        msg_multi["To"] = "um@cliente.com, dois@cliente.com"
        msg_multi["Subject"] = "Multi destinatarios"
        msg_multi.set_content("corpo multi")
        with smtplib.SMTP("127.0.0.1", 2525, timeout=30) as smtp:
            smtp.send_message(msg_multi)
        deadline = time.time() + 15
        delivered_multi = None
        while time.time() < deadline:
            for item in CAPTURED:
                if "Multi destinatarios" in item["data"]:
                    delivered_multi = item
                    break
            if delivered_multi:
                break
            time.sleep(0.5)
        assert delivered_multi, "mensagem multi-destinatario nao foi entregue"
        rcpt_text = " ".join(delivered_multi["rcpts"]).lower()
        assert "um@cliente.com" in rcpt_text and "dois@cliente.com" in rcpt_text, delivered_multi["rcpts"]
        assert "um@cliente.com,dois@cliente.com" not in rcpt_text.replace(" ", "")
        assert "um@cliente.com, dois@cliente.com" not in " ".join(delivered_multi["rcpts"])
        print("[ok] multi-destinatario: virgula separada em RCPTs distintos (sem 501 Invalid address)")

        # Caminho de falha: conta desativada -> mensagem deve ir para retry/dead, sem travar
        store2 = ConfigStore(str(cfg))
        acc2 = store2.decrypted(store2.accounts[0])
        acc2["enabled"] = False
        store2.persist_account(acc2)
        msg2 = EmailMessage()
        msg2["From"] = USER
        msg2["To"] = "alguem@x.com"
        msg2["Subject"] = "Sem conta ativa"
        msg2.set_content("vai falhar e ficar na fila")
        with smtplib.SMTP("127.0.0.1", 2525, timeout=30) as smtp:
            smtp.send_message(msg2)
        time.sleep(3)
        spool = tmp / "spool"
        queued = list((spool / "new").glob("*.eml")) if (spool / "new").exists() else []
        assert queued, "mensagem sem conta ativa deveria estar na fila (new/), não perdida"
        print("[ok] sem conta ativa a mensagem fica na fila para retry (não é perdida)")

        print("--- saída do relay ---")
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=5)
            print(out[-3000:])
        except Exception:
            proc.kill()
        fake.shutdown()

    print("TODOS OS TESTES PASSARAM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
