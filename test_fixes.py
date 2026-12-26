#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Testes de regressão: fila, erros, segurança e concorrência."""
import json
import smtplib
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import config
import relay
from config import ConfigStore, OAuthError, hash_password, merge_secrets, verify_password


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = ConfigStore(self.tmp / "config.json")
        self.spool = relay.Spool(self.tmp / "spool")
        self.original = relay.open_upstream

    def tearDown(self):
        relay.open_upstream = self.original

    def account(self, name="A"):
        self.store.persist_account(dict(config.new_account(), id=name, name=name, host="h",
                                        username=f"{name.lower()}@x.com", password="p"))

    def fake(self, send):
        tried = []

        class Fake:
            def __init__(self, acc):
                self.acc = acc

            def sendmail(self, frm, rcpts, payload):
                tried.append((self.acc["name"], list(rcpts)))
                return send(self.acc, rcpts)

            def noop(self):
                return (250, b"ok")

            def quit(self):
                pass

        relay.open_upstream = lambda acc, **kw: Fake(acc)
        return tried

    def process(self, rcpts):
        self.spool.enqueue("a@x.com", rcpts, b"Subject: t\r\n\r\nx\r\n")
        relay.Worker(self.store, self.spool)._cycle()


class Delivery(Base):
    def test_partial_refusal_never_resends_to_delivered(self):
        self.account()
        tried = self.fake(lambda acc, r: {"ruim@x.com": (450, b"later")} if "ruim@x.com" in r else {})
        self.process(["bom@x.com", "ruim@x.com"])
        self.spool.flush_due()
        relay.Worker(self.store, self.spool)._cycle()
        self.assertEqual(sum("bom@x.com" in r for _, r in tried), 1)
        self.assertEqual(self.spool.history()[-1]["to"], ["bom@x.com"])

    def test_account_error_fails_over(self):
        self.account("A")
        self.account("B")

        def send(acc, rcpts):
            if acc["name"] == "A":
                raise smtplib.SMTPAuthenticationError(535, b"bad")
            return {}

        tried = self.fake(send)
        self.process(["c@y.com"])
        self.assertEqual([n for n, _ in tried], ["A", "B"])
        self.assertEqual(self.spool.items("dead"), [])

    def test_temporary_errors_stay_temporary(self):
        for exc in (OAuthError("503", "temporarily_unavailable", 503),
                    smtplib.SMTPAuthenticationError(454, b"temp"), TimeoutError("Trace ID: 1a550f")):
            self.assertEqual(relay.classify_error(exc), "temporary")
        self.assertEqual(relay.classify_error(OAuthError("x", "invalid_grant", 400)), "account")

    def test_local_recipient_uses_aliases_then_admin(self):
        aliases = {"root": ["ops"]}
        self.assertEqual(relay.resolve_recipients(["root"], aliases, "adm@x.com"), (["adm@x.com"], []))
        self.assertEqual(relay.resolve_recipients(["root@localhost"], {}, ""), ([], ["root@localhost"]))

    def test_from_keeps_display_name(self):
        out = relay.rewrite_from(b"From: Monitor Local <root@localhost>\r\n\r\nx\r\n", "mon@x.com")
        self.assertIn(b"From: Monitor Local <mon@x.com>", out)

    def test_drop_folder_is_ingested(self):
        drop = self.tmp / "drop"
        drop.mkdir()
        (drop / "1.msg").write_bytes(b'{"from":"a@x.com","rcpts":["b@y.com"]}\nSubject: s\n\nx\n')
        (drop / "2.msg").symlink_to("/etc/passwd")
        self.assertEqual(relay.ingest_drop(drop, self.spool, 1 << 20), 1)
        self.assertEqual(list(drop.iterdir()), [])


class Concurrency(Base):
    def test_no_ghost_after_flush_and_claim(self):
        qid = self.spool.enqueue("a@x.com", ["b@y.com"], b"x")
        threads = [threading.Thread(target=self.spool.flush_due) for _ in range(5)]
        for t in threads:
            t.start()
        self.assertTrue(self.spool.claim(qid))
        for t in threads:
            t.join()
        self.spool.discard(qid)
        self.assertEqual(self.spool.items("new"), [])
        self.assertFalse(self.spool.claim(qid))

    def test_token_rotation_keeps_new_account(self):
        self.account("A")
        daemon = ConfigStore(self.store.path)
        self.account("B")
        daemon.update_refresh_token("A", "novo")
        self.assertEqual(len(ConfigStore(self.store.path).accounts), 2)


class Security(Base):
    def test_secret_cannot_move_to_another_host(self):
        stored = {"host": "a", "username": "u", "provider": "custom", "password": "s", "security": "starttls"}
        self.assertEqual(merge_secrets(stored, dict(stored, password=""))["password"], "s")
        with self.assertRaises(ValueError):
            merge_secrets(stored, dict(stored, password="", host="atacante"))

    def test_web_password(self):
        hashed = hash_password("uma-senha-boa")
        self.assertTrue(verify_password("uma-senha-boa", hashed))
        self.assertFalse(verify_password("errada", hashed))

    def test_idle_logout(self):
        self.assertEqual(config.idle_minutes({"web_idle_minutes": 2}), 2)
        self.assertEqual(config.idle_minutes({"web_idle_minutes": 999}), 10)
        self.assertFalse(config.session_expired(0, 120, 2))
        self.assertTrue(config.session_expired(0, 136, 2))

    def test_networks(self):
        nets = config.DEFAULT_DATA["allowed_networks"]
        self.assertTrue(relay.client_allowed("172.16.0.10", nets))
        self.assertFalse(relay.client_allowed("8.8.8.8", nets))

    def test_interrupted_data_is_discarded(self):
        server = relay.RelayTCPServer(("127.0.0.1", 0), self.store, self.spool)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            sock = socket.create_connection(server.server_address)
            reader = sock.makefile("rb")
            for cmd in (b"", b"MAIL FROM:<a@x.com>\r\n", b"RCPT TO:<b@y.com>\r\n", b"DATA\r\n"):
                sock.sendall(cmd)
                reader.readline()
            sock.sendall(b"Subject: t\r\n\r\nmetade\n.\nainda no corpo")
            sock.shutdown(socket.SHUT_WR)
            time.sleep(0.5)
            self.assertEqual(self.spool.items("new"), [])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
