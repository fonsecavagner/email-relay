#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regressoes da fila: duplicacao, perda e mensagens paradas."""
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import relay
from config import ConfigStore, new_account

logging.disable(logging.CRITICAL)


class RelayBugs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.drop = base / "drop"
        self.drop.mkdir()
        self.store = ConfigStore(base / "config.json")
        self.store.data.update(drop_dir=str(self.drop), aliases_file=str(base / "aliases"))
        self.account("a@x.com", is_default=True)
        self.spool = relay.Spool(relay.spool_dir_for(self.store.path))
        self.worker = relay.Worker(self.store, self.spool)
        self.sent = []

    def account(self, user, **extra):
        acc = new_account()
        acc.update(host="smtp.invalid", username=user, password="p", **extra)
        self.store.persist_account(acc)

    def send(self, refused=None, error=None):
        def fake(acc, meta, raw, rcpts, conns, on_token_refreshed=None):
            if error:
                raise error
            self.sent.append(list(rcpts))
            return {r: v for r, v in (refused or {}).items() if r in rcpts}
        return mock.patch.object(relay, "send_via_account", fake)

    def enqueue(self, *rcpts):
        return self.spool.enqueue("a@x.com", list(rcpts or ["ok@e.com"]), b"Subject: t\r\n\r\nx")

    def count(self):
        return {k: len(self.spool.items(k)) for k in ("new", "cur", "dead")}

    def drop_file(self, name="a.msg"):
        path = self.drop / name
        path.write_bytes(b'{"from":"a@x.com","rcpts":["b@e.com"]}\nSubject: t\n\nx')
        return path

    def test_1_lista_velha_nao_duplica(self):
        self.enqueue("ok@e.com", "grey@e.com")
        stale = self.spool.due_items()
        with self.send(refused={"grey@e.com": (450, b"later")}):
            self.worker._cycle()
            with mock.patch.object(self.spool, "due_items", lambda: stale):
                self.worker._cycle()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.spool.items("new")[0]["rcpts"], ["grey@e.com"])

    def test_2_disco_cheio_nao_apaga_o_drop(self):
        path = self.drop_file()
        with mock.patch.object(relay, "atomic_write", side_effect=OSError(28, "cheio")):
            self.assertEqual(relay.ingest_drop(self.drop, self.spool, 10**6), 0)
        self.assertTrue(path.exists())
        self.assertEqual(relay.ingest_drop(self.drop, self.spool, 10**6), 1)
        self.assertFalse(path.exists())

    def test_3_entradas_estranhas_nao_travam(self):
        (self.drop / "0.msg").mkdir()
        (self.drop / "0.msg" / "f").write_text("x")
        os.mkfifo(self.drop / "1.msg")
        (self.drop / "2.msg").symlink_to("/etc/hostname")
        self.drop_file("z.msg")
        self.assertEqual(relay.ingest_drop(self.drop, self.spool, 10**6, limit=1), 1)
        self.assertEqual(sorted(p.name for p in self.drop.iterdir()), ["0.msg"])

    def test_4_segredo_ilegivel_usa_outra_conta(self):
        self.account("b@y.com")
        self.store.data["accounts"][0]["password"] = "enc:v1:lixo"
        self.enqueue()
        with self.send():
            self.worker._cycle()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.count(), {"new": 0, "cur": 0, "dead": 0})

    def test_4_erro_inesperado_nao_prende_em_cur(self):
        self.enqueue()
        with mock.patch.object(relay, "load_aliases", side_effect=ValueError("boom")):
            self.worker._cycle()
        self.assertEqual(self.count(), {"new": 1, "cur": 0, "dead": 0})

    def test_4_historico_com_falha_nao_reenvia(self):
        self.enqueue()
        with self.send(), mock.patch.object(self.spool, "record", side_effect=OSError(28, "cheio")):
            self.worker._cycle()
        self.assertEqual(self.count(), {"new": 0, "cur": 0, "dead": 0})

    def test_5_token_vencido_segura_a_mensagem(self):
        qid = self.enqueue()
        expired = relay.OAuthError("invalid_grant", "invalid_grant", 400)
        with self.send(error=expired):
            for _ in range(12):
                self.spool.flush_due()
                self.worker._cycle()
        self.assertEqual(self.count(), {"new": 1, "cur": 0, "dead": 0})
        meta = self.spool.items("new")[0]
        self.assertEqual(meta["attempts"], 0)
        self.assertLessEqual(meta["next_retry"] - time.time(), relay.ACCOUNT_RETRY_MAX)
        meta.update(next_retry=0, account_since=time.time() - relay.ACCOUNT_HOLD_SECONDS - 1)
        self.spool._write_meta("new", meta)
        with self.send(error=expired):
            self.worker._cycle()
        self.assertEqual(self.count(), {"new": 0, "cur": 0, "dead": 1})
        self.spool.retry_now(qid)
        with self.send():
            self.worker._cycle()
        self.assertEqual(self.count(), {"new": 0, "cur": 0, "dead": 0})


class SegredoIlegivelTelas(unittest.TestCase):
    """Chave trocada/backup sem secret.key: conta quebrada nao derruba nada."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.store = ConfigStore(self.base / "config.json")
        for user in ("a@x.com", "b@y.com"):
            acc = new_account()
            acc.update(name=user.split("@")[0], host="smtp.invalid", username=user, password="p")
            self.store.persist_account(acc)
        self.store.data["accounts"][0]["password"] = "enc:v1:lixo"
        self.store.save()

    def test_safe_decrypted_nao_levanta(self):
        plain, error = self.store.safe_decrypted(self.store.accounts[0])
        self.assertTrue(error)
        self.assertEqual(plain["password"], "")
        self.assertEqual(plain["username"], "a@x.com")  # nao-segredos intactos
        plain, error = self.store.safe_decrypted(self.store.accounts[1])
        self.assertEqual((error, plain["password"]), ("", "p"))

    def test_main_status_list_e_validate(self):
        env = dict(os.environ, EMAIL_RELAY_CONFIG=str(self.store.path))
        main = self.base / "main.py"
        import shutil
        shutil.copy(Path(relay.__file__).with_name("main.py"), main)
        for name in ("main.py", "config.py", "relay.py", "i18n.py", "login_guard.py", "tui.py",
                     "sendmail_local.py"):
            shutil.copy(Path(relay.__file__).with_name(name), self.base / name)
        (self.base / "locales").symlink_to(Path(relay.__file__).parent / "locales")
        import subprocess
        import sys
        for cmd in ("status", "list"):
            out = subprocess.run([sys.executable, str(main), cmd], env=env, capture_output=True,
                                 text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("SEGREDO ILEGÍVEL", out.stdout, cmd)
        out = subprocess.run([sys.executable, str(main), "validate", "a"], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 2)
        self.assertIn("Segredo ilegível na conta 'a'", out.stderr)
        self.assertNotIn("Traceback", out.stderr)


class AvisoUmaVez(unittest.TestCase):
    def test_pasta_nao_vazia_avisa_uma_vez(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        drop = Path(tmp.name) / "drop"
        drop.mkdir()
        (drop / "0.msg").mkdir()
        (drop / "0.msg" / "f").write_text("x")
        spool = relay.Spool(Path(tmp.name) / "spool")
        messages = []

        class Collect(logging.Handler):
            def emit(self, record):
                messages.append(record.getMessage())

        handler = Collect()
        logger = logging.getLogger("email-relay")
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        logging.disable(logging.NOTSET)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logging.disable, logging.CRITICAL)
        for _ in range(5):
            relay.ingest_drop(drop, spool, 10**6)
        self.assertEqual(len([m for m in messages if "Não foi possível remover" in m]), 1)
        (drop / "0.msg" / "f").unlink()
        relay.ingest_drop(drop, spool, 10**6)   # agora sai (rmdir)
        self.assertFalse((drop / "0.msg").exists())


if __name__ == "__main__":
    unittest.main()
