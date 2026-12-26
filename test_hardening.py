#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Testes das correções de segurança e estabilidade da 1.5.0.

Uso: python3 test_hardening.py   (não precisa de rede externa nem root)
"""
import io
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
from config import (  # noqa: E402
    ConfigStore, OAuthError, SCRYPT_N_LEGACY, SCRYPT_N_NEW, SecretStore, _post_form,
    _read_limited, hash_password, normalize_web_theme, parse_password_hash, password_needs_rehash,
    validate_tenant, verify_password,
)
from login_guard import LoginGuard, human_wait  # noqa: E402
from relay import RelayTCPServer  # noqa: E402


class PasswordHashTests(unittest.TestCase):
    def test_new_hash_format_and_verify(self):
        stored = hash_password("senha-boa-123")
        self.assertTrue(stored.startswith(f"scrypt${SCRYPT_N_NEW}$"))
        n, _salt, digest = parse_password_hash(stored)
        self.assertEqual(n, SCRYPT_N_NEW)
        self.assertEqual(len(digest), 128)
        self.assertTrue(verify_password("senha-boa-123", stored))
        self.assertFalse(verify_password("senha-boa-124", stored))
        self.assertFalse(password_needs_rehash(stored))

    def test_legacy_hash_still_works_and_is_flagged_for_rehash(self):
        import hashlib
        salt = os.urandom(16)
        digest = hashlib.scrypt(b"antiga-123", salt=salt, n=SCRYPT_N_LEGACY, r=8, p=1).hex()
        legacy = f"scrypt${salt.hex()}${digest}"
        self.assertTrue(verify_password("antiga-123", legacy))
        self.assertTrue(password_needs_rehash(legacy))

    def test_malformed_hash_never_matches(self):
        for bad in ("", "x", "scrypt$$", "scrypt$zz$00", "md5$abc", None,
                    f"scrypt$2$00$00", f"scrypt$268435456$00$00", f"scrypt$1000$00$00"):
            self.assertFalse(verify_password("qualquer", bad), bad)
            self.assertTrue(password_needs_rehash(bad))

    def test_absurd_cost_rejected_before_running(self):
        with self.assertRaises(ValueError):
            parse_password_hash(f"scrypt${2 ** 30}$00$00")
        with self.assertRaises(ValueError):
            parse_password_hash(f"scrypt${2 ** 18}$00$00")

    def test_short_password_rejected(self):
        with self.assertRaises(ValueError):
            hash_password("1234567")


class TenantTests(unittest.TestCase):
    def test_valid(self):
        for ok in ("common", "contoso.onmicrosoft.com", "00000000-0000-0000-0000-000000000000", ""):
            self.assertTrue(validate_tenant(ok))

    def test_invalid(self):
        for bad in ("evil/../x", "a@b.com", "x?y", "x#y", "-x", "a" * 200, "a..b", "x y"):
            with self.assertRaises(ValueError, msg=bad):
                validate_tenant(bad)


class LoginGuardTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.guard = LoginGuard(clock=lambda: self.now)

    def test_free_attempts_then_exponential(self):
        g = self.guard
        self.assertEqual(g.delay_for("1.2.3.4"), 0)
        g.record_failure("1.2.3.4")
        g.record_failure("1.2.3.4")
        self.assertEqual(g.delay_for("1.2.3.4"), 0)
        g.record_failure("1.2.3.4")
        self.assertEqual(g.delay_for("1.2.3.4"), 0.5)
        g.record_failure("1.2.3.4")
        self.assertEqual(g.delay_for("1.2.3.4"), 1.0)
        for _ in range(10):
            g.record_failure("1.2.3.4")
        self.assertEqual(g.delay_for("1.2.3.4"), 30.0)  # teto

    def test_other_origins_not_affected(self):
        for _ in range(8):
            self.guard.record_failure("10.0.0.66")
        self.assertGreater(self.guard.delay_for("10.0.0.66"), 0)
        self.assertEqual(self.guard.delay_for("10.0.0.67"), 0)  # admin segue entrando

    def test_block_and_expire(self):
        for _ in range(20):
            self.guard.record_failure("atacante")
        self.assertGreater(self.guard.delay_for("atacante"), 500)
        self.now += 601
        self.assertEqual(self.guard.delay_for("atacante"), 0)

    def test_success_resets(self):
        for _ in range(5):
            self.guard.record_failure("1.1.1.1")
        self.guard.record_success("1.1.1.1")
        self.assertEqual(self.guard.delay_for("1.1.1.1"), 0)

    def test_global_freelance_cap(self):
        for i in range(100):
            self.guard.record_failure(f"10.0.{i // 250}.{i % 250}")
        self.assertTrue(self.guard.global_exceeded())
        self.assertGreater(self.guard.delay_for("novo"), 0)

    def test_human_wait(self):
        self.assertEqual(human_wait(0.2), "1 s")
        self.assertEqual(human_wait(125), "3 min")


class SecretKeyTests(unittest.TestCase):
    def test_concurrent_key_creation_uses_one_key(self):
        tmp = Path(tempfile.mkdtemp(prefix="er-key-"))
        stores = [SecretStore(tmp / "secret.key") for _ in range(6)]
        results, errors = [], []

        def run(store):
            try:
                results.append(store.encrypt("segredo"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(s,)) for s in stores]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors, errors)
        # Todas cifraram com a MESMA chave: qualquer store decifra qualquer valor
        for store in stores:
            for value in results:
                self.assertEqual(store.decrypt(value), "segredo")
        self.assertEqual((tmp / "secret.key").stat().st_mode & 0o777, 0o600)

    def test_race_lost_still_reads_winner_key(self):
        tmp = Path(tempfile.mkdtemp(prefix="er-key-"))
        winner = SecretStore(tmp / "secret.key")
        cipher = winner.encrypt("x")            # cria a chave
        original = (tmp / "secret.key").read_bytes()
        (tmp / "secret.key").unlink()           # "outro processo" ainda não tem a chave em disco
        def racing_link(src, dst, **kw):
            # Simula o outro processo ganhando a corrida entre exists() e link():
            # ele já criou o destino com a chave dele.
            with open(dst, "xb") as fh:
                fh.write(original)
            raise FileExistsError(dst)

        loser = SecretStore(tmp / "secret.key")
        with mock.patch("os.link", side_effect=racing_link):
            self.assertEqual(loser.decrypt(cipher), "x")
        self.assertEqual((tmp / "secret.key").read_bytes(), original)

    def test_reader_waits_for_half_written_key(self):
        # FS sem hard link: o arquivo existe vazio por um instante
        tmp = Path(tempfile.mkdtemp(prefix="er-key-"))
        winner = SecretStore(tmp / "secret.key")
        cipher = winner.encrypt("y")
        key_bytes = (tmp / "secret.key").read_bytes()
        (tmp / "secret.key").write_bytes(b"")

        def fill_later():
            time.sleep(0.2)
            (tmp / "secret.key").write_bytes(key_bytes)

        threading.Thread(target=fill_later, daemon=True).start()
        loser = SecretStore(tmp / "secret.key")
        self.assertEqual(loser.decrypt(cipher), "y")
        leftovers = [p for p in tmp.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class NetworkLimitTests(unittest.TestCase):
    def test_read_limited_caps_size(self):
        class Resp(io.BytesIO):
            pass
        big = Resp(b"a" * (config.OAUTH_MAX_RESPONSE * 2))
        self.assertEqual(len(_read_limited(big)), config.OAUTH_MAX_RESPONSE)

    def test_post_form_requires_https(self):
        with self.assertRaises(OAuthError):
            _post_form("http://login.microsoftonline.com/x", {})

    def test_connect_deadline_bounds_total_time(self):
        # 3 enderecos "pretos": sem prazo total seriam 3 x timeout
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 587)),
                 (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.2", 587)),
                 (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.3", 587))]

        class FakeSock:
            def __init__(self, *a, **kw):
                self.timeouts = []

            def settimeout(self, value):
                self.timeouts.append(value)

            def bind(self, *a):
                pass

            def connect(self, addr):
                time.sleep(0.25)
                raise ConnectionRefusedError("recusado")

            def close(self):
                pass

        with mock.patch("socket.getaddrinfo", return_value=infos), \
                mock.patch("socket.socket", FakeSock):
            start = time.monotonic()
            with self.assertRaises(OSError):
                config._ipv4_socket("smtp.exemplo.test", 587, timeout=0.5)
            self.assertLess(time.monotonic() - start, 1.2)


class RelayServerTests(unittest.TestCase):
    def test_sigterm_stops_gracefully(self):
        tmp = Path(tempfile.mkdtemp(prefix="er-term-"))
        cfg = tmp / "config.json"
        env = dict(os.environ, EMAIL_RELAY_CONFIG=str(cfg))
        store = ConfigStore(str(cfg))
        store.update_settings(listen_host="127.0.0.1", listen_port=12525, workers=1)
        proc = subprocess.Popen([sys.executable, "main.py", "run"], cwd=str(HERE), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", 12525), timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("Servidor encerrado", out)

    def test_request_queue_and_rate_pruning(self):
        self.assertGreaterEqual(RelayTCPServer.request_queue_size, 64)
        tmp = Path(tempfile.mkdtemp(prefix="er-rate-"))
        store = ConfigStore(str(tmp / "config.json"))
        server = RelayTCPServer.__new__(RelayTCPServer)
        server.store = store
        server._rate, server._rate_lock = {}, threading.Lock()
        server._rate_pruned = 0.0
        with mock.patch("time.time", return_value=1000.0):
            self.assertTrue(server.within_rate("10.1.1.1"))
        with mock.patch("time.time", return_value=1200.0):
            self.assertTrue(server.within_rate("10.1.1.2"))
        self.assertNotIn("10.1.1.1", server._rate)  # podado
        self.assertIn("10.1.1.2", server._rate)



class WebThemeTests(unittest.TestCase):
    """Tema da interface web (padrao escuro; claro sob demanda)."""

    def test_default_is_dark(self):
        self.assertEqual(config.DEFAULT_DATA.get("web_theme"), "dark")
        self.assertEqual(normalize_web_theme(None), "dark")
        self.assertEqual(normalize_web_theme(""), "dark")

    def test_aliases(self):
        for value in ("dark", "escuro", "Escuro", "auto", " automático "):
            self.assertEqual(normalize_web_theme(value), "dark")
        for value in ("light", "Claro", "LIGHT"):
            self.assertEqual(normalize_web_theme(value), "light")

    def test_unknown_falls_back_to_dark(self):
        self.assertEqual(normalize_web_theme("<script>"), "dark")

    def test_launcher_argv(self):
        import web_launcher
        dark = web_launcher.build_argv("127.0.0.1", 8501, "dark")
        self.assertEqual(dark[dark.index("--theme.base") + 1], "dark")
        self.assertIn("--theme.backgroundColor", dark)
        light = web_launcher.build_argv("127.0.0.1", 8501, "light")
        self.assertEqual(light[light.index("--theme.base") + 1], "light")
        self.assertNotIn("--theme.backgroundColor", light)


class ServiceUnitTests(unittest.TestCase):
    """Protecao contra a tela web ficar sem gravar o /etc (erro EROFS)."""

    def test_web_unit_allows_config_writes(self):
        # ProtectSystem=strict sem ReadWritePaths deixa /etc somente leitura:
        # trocar o idioma, salvar conta ou senha pela web quebrava (1.7.0).
        for unit in ("email-relay-web.service", "email-relay.service"):
            text = (HERE / unit).read_text(encoding="utf-8")
            self.assertIn("ProtectSystem=strict", text, unit)
            self.assertIn("ReadWritePaths=/etc/email-relay", text, unit)

    def test_install_sh_web_unit_allows_config_writes(self):
        text = (HERE / "install.sh").read_text(encoding="utf-8")
        start = text.index('cat > "${WEB_UNIT_PATH}"')
        heredoc = text[start:text.index("\nEOF\n", start)]
        self.assertIn("ProtectSystem=strict", heredoc)
        self.assertIn("ReadWritePaths=${CONFIG_DIR}", heredoc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
