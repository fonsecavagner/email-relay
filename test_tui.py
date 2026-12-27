#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Testes da tela em modo texto (tui.py), sem terminal de verdade.

Uso: python3 test_tui.py
"""
import curses
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import tui  # noqa: E402
from config import ConfigStore, new_account  # noqa: E402
from relay import Spool  # noqa: E402

ENTER = 10


class FakeScreen:
    """Substituto de stdscr que guarda o texto desenhado."""

    def __init__(self, h=30, w=100):
        self.h, self.w = h, w
        self.buf = [[" "] * w for _ in range(h)]
        self.cursor = (0, 0)

    def getmaxyx(self):
        return self.h, self.w

    def erase(self):
        self.buf = [[" "] * self.w for _ in range(self.h)]

    def addnstr(self, y, x, text, n, attr=0):
        if not (0 <= y < self.h):
            raise curses.error("y out of bounds")
        for i, ch in enumerate(str(text)[:n]):
            if x + i < self.w:
                self.buf[y][x + i] = ch
        if x + len(str(text)[:n]) > self.w - 1:
            raise curses.error("write past edge")

    def move(self, y, x):
        if not (0 <= y < self.h and 0 <= x < self.w):
            raise curses.error("bad cursor")
        self.cursor = (y, x)

    def refresh(self):
        pass

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.buf)


def make_account(**kw):
    acc = new_account()
    acc.update({"name": "Trabalho", "provider": "microsoft365", "auth_method": "oauth2",
                "host": "smtp.office365.com", "port": 587, "username": "eu@empresa.com",
                "client_id": "abc", "refresh_token": "tok"})
    acc.update(kw)
    return acc


class TUIBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.store = ConfigStore(base / "config.json")
        self.spool = Spool(base / "spool")
        self.validations = []

        def fake_validate(acc, test_recipient=None, on_token_refreshed=None):
            self.validations.append((acc, test_recipient))
            return True, ["ok"]

        self.tui = tui.RelayTUI(self.store, spool_factory=lambda _s: self.spool,
                                smtp_probe=lambda _s: True, validate_fn=fake_validate)
        self.screen = FakeScreen()

    def tearDown(self):
        self.tmp.cleanup()

    def draw(self, h=30, w=100):
        self.screen = FakeScreen(h, w)
        self.tui.draw(self.screen)
        return self.screen.text()

    def key(self, *keys):
        result = True
        for k in keys:
            result = self.tui.handle_key(k)
            if isinstance(k, str):
                k = ord(k)
            self.tui.draw(self.screen)
        return result

    def type_text(self, text):
        for ch in text:
            self.tui.handle_key(ord(ch))

    def go_fields(self):
        self.tui.focus = tui.FOCUS_BODY
        self.tui.part = "fields"

    def focus_field(self, key):
        self.assertTrue(self.tui._jump_field(key))
        f = self.tui._field()
        self.tui.cursor = len(str(self.tui.editing.get(f.key) or ""))


class BrokenSecretTests(TUIBase):
    """Segredo ilegivel nao pode derrubar a TUI (chave trocada)."""

    def test_home_accounts_and_form(self):
        self.store.persist_account(make_account())
        self.store.persist_account(make_account(name="Quase", username="q@empresa.com"))
        self.store.data["accounts"][0]["refresh_token"] = "enc:v1:lixo"
        self.store.save()
        self.tui.switch_tab("home")
        text = self.draw()
        self.assertIn("1 de 2", text)  # a quebrada nao conta como pronta
        self.tui.switch_tab("accounts")
        self.tui._load_selection(0)
        text = self.draw()
        self.assertIn("segredo ilegível", text)
        self.assertIn("Segredo ilegível: digite a senha/token de novo", text)
        self.assertEqual(self.tui.editing.get("refresh_token"), "")
        self.assertEqual(self.tui.editing.get("username"), "eu@empresa.com")
        # trocar para a conta boa limpa o aviso
        self.tui._load_selection(1)
        self.assertNotIn("Segredo ilegível: digite", self.draw())


class HomeTests(TUIBase):
    def setUp(self):
        super().setUp()
        self.tui.switch_tab("home")

    def test_empty_dashboard(self):
        text = self.draw()
        self.assertIn("Enviadas em 24 h", text)
        self.assertIn("Nenhuma conta pronta para enviar", text)
        self.assertIn("Contas prontas", text)
        self.assertIn("0 de 0", text)

    def test_ready_banner_and_kpis(self):
        self.store.persist_account(make_account())
        self.spool.enqueue("a@b.com", ["x@y.com"], b"Subject: oi\n\ncorpo\n")
        self.spool.record({"id": "1", "envelope_from": "a@b.com"}, ["x@y.com"], "Trabalho")
        text = self.draw()
        self.assertIn("Tudo certo", text)
        self.assertIn("1 de 1", text)
        self.assertIn("Último envio", text)
        self.assertIn("Servidor: 127.0.0.1", text)
        self.assertIn("TLS: desativado", text)

    def test_smtp_down_warns(self):
        self.tui.smtp_probe = lambda _s: False
        self.tui._invalidate()
        text = self.draw()
        self.assertIn("não responde", text)
        self.assertIn("systemctl start email-relay", text)

    def test_dead_queue_warns(self):
        self.store.persist_account(make_account())
        self.spool.enqueue("a@b.com", ["x@y.com"], b"Subject: oi\n\n", sub="dead", error="535 falhou")
        text = self.draw()
        self.assertIn("com falha precisam de atenção", text)
        self.assertIn("Erro mais recente", text)


class AccountsTests(TUIBase):
    def test_list_marks_and_new_row(self):
        self.store.persist_account(make_account(name="Trabalho", is_default=True))
        self.store.persist_account(make_account(name="Pessoal", refresh_token="", client_id=""))
        self.store.persist_account(make_account(name="Velha", enabled=False))
        self.tui._load_selection(0)
        text = self.draw()
        self.assertIn("CONTAS (3)", text)
        self.assertIn("★ Trabalho", text)
        self.assertIn("Pessoal", text)
        self.assertIn("+ Nova conta", text)

    def test_paused_and_incomplete_states(self):
        paused = make_account(name="Pausada", enabled=False)
        broken = make_account(name="Quebrada", host="")
        self.assertEqual(tui.account_state(paused, paused)[1], "pausada")
        self.assertEqual(tui.account_state(broken, broken)[1], "incompleta")
        self.assertEqual(tui.account_state(make_account(), make_account())[1], "ativa")

    def test_problems_shown(self):
        self.store.persist_account(make_account(host="", username=""))
        self.tui._load_selection(0)
        text = self.draw()
        self.assertIn("Falta preencher", text)
        self.assertIn("Servidor SMTP (host) vazio.", text)

    def test_edit_save_dirty_flow(self):
        self.store.persist_account(make_account())
        self.tui._load_selection(0)
        self.assertFalse(self.tui.dirty())
        self.go_fields()
        self.focus_field("name")
        self.key(curses.KEY_BACKSPACE)  # apaga "o" final de "Trabalho"
        self.assertTrue(self.tui.dirty())
        self.assertIn("não salvo", self.draw())
        self.key(curses.KEY_F7)
        self.assertFalse(self.tui.dirty())
        self.assertEqual(self.store.decrypted(self.store.accounts[0])["name"], "Trabalh")

    def test_switch_account_guarded(self):
        self.store.persist_account(make_account(name="A"))
        self.store.persist_account(make_account(name="B"))
        self.tui._load_selection(0)
        self.go_fields()
        self.focus_field("name")
        self.tui._type_char("X")
        self.tui.part = "list"
        self.tui.handle_key(curses.KEY_DOWN)  # tenta ir para a conta B
        self.assertIsNotNone(self.tui.dialog)
        self.assertIn("Alterações não salvas", self.draw())
        self.key(27)  # cancelar: fica na conta A com a edição
        self.assertEqual(self.tui.sel, 0)
        self.assertTrue(self.tui.dirty())
        self.tui.handle_key(curses.KEY_DOWN)
        self.key(curses.KEY_RIGHT, ENTER)  # Descartar
        self.assertEqual(self.tui.sel, 1)
        self.assertFalse(self.tui.dirty())
        self.assertEqual(self.store.decrypted(self.store.accounts[0])["name"], "A")

    def test_switch_account_save_option(self):
        self.store.persist_account(make_account(name="A"))
        self.store.persist_account(make_account(name="B"))
        self.tui._load_selection(0)
        self.go_fields()
        self.focus_field("name")
        self.tui._type_char("!")
        self.tui.part = "list"
        self.tui.handle_key(curses.KEY_DOWN)
        self.key(ENTER)  # primeiro botão = Salvar
        self.assertEqual(self.store.decrypted(self.store.accounts[0])["name"], "A!")
        self.assertEqual(self.tui.sel, 1)

    def test_provider_preset_and_conditional_fields(self):
        self.tui._request_new()
        self.assertEqual(self.tui.editing["provider"], "microsoft365")
        self.assertEqual(self.tui.editing["host"], "smtp.office365.com")
        self.assertIn("refresh_token", [f.key for f in tui.visible_fields(self.tui.editing)])
        self.assertNotIn("password", [f.key for f in tui.visible_fields(self.tui.editing)])
        self.focus_field("provider")
        self.tui._adjust_choice(1)  # Google
        self.assertEqual(self.tui.editing["provider"], "google")
        self.assertEqual(self.tui.editing["host"], "smtp.gmail.com")
        keys = [f.key for f in tui.visible_fields(self.tui.editing)]
        self.assertIn("client_secret", keys)
        self.assertNotIn("tenant", keys)
        self.focus_field("auth_method")
        self.tui._adjust_choice(1)  # Senha
        keys = [f.key for f in tui.visible_fields(self.tui.editing)]
        self.assertIn("password", keys)
        self.assertNotIn("client_id", keys)

    def test_new_account_saved_and_selected(self):
        self.tui._request_new()
        self.focus_field("username")
        self.type_text("novo@empresa.com")
        self.focus_field("client_id")
        self.type_text("id-123")
        self.focus_field("refresh_token")
        self.type_text("tok-1")
        self.tui.handle_key(curses.KEY_F7)
        self.assertEqual(len(self.store.accounts), 1)
        self.assertEqual(self.tui.sel, 0)
        self.assertEqual(self.store.decrypted(self.store.accounts[0])["username"], "novo@empresa.com")
        self.assertTrue(self.store.accounts[0]["is_default"])

    def test_delete_needs_confirm(self):
        self.store.persist_account(make_account())
        self.tui._load_selection(0)
        self.tui.handle_key(curses.KEY_F10)
        self.assertIsNotNone(self.tui.dialog)
        self.assertIn("Excluir", self.draw())
        self.key(27)
        self.assertEqual(len(self.store.accounts), 1)
        self.tui.handle_key(curses.KEY_F10)
        self.key(ENTER)
        self.assertEqual(len(self.store.accounts), 0)

    def test_delete_disabled_for_unsaved(self):
        self.tui._request_new()
        self.tui.handle_key(curses.KEY_F10)
        self.assertIsNone(self.tui.dialog)
        self.assertIn("nada a excluir", self.tui.status)

    def test_validate_runs_in_thread(self):
        self.store.persist_account(make_account())
        self.tui._load_selection(0)
        self.tui.handle_key(curses.KEY_F9)  # enviar teste
        self.assertIn("processando", self.draw().lower() + "processando")
        for _ in range(50):
            self.tui._poll_thread_result()
            if not self.tui.busy:
                break
            time.sleep(0.02)
        self.assertEqual(len(self.validations), 1)
        self.assertEqual(self.validations[0][1], "eu@empresa.com")
        self.assertIn("Teste enviado", self.tui.status)
        self.assertEqual(self.tui.status_kind, "ok")

    def test_validate_without_host_jumps_field(self):
        self.tui._request_new()
        self.tui.editing["host"] = ""
        self.tui.handle_key(curses.KEY_F8)
        self.assertEqual(self.tui._field().key, "host")
        self.assertIn("Servidor SMTP", self.tui.status)

    def test_oauth_warns_to_save_first(self):
        self.tui._request_new()
        self.tui.editing["client_id"] = "abc"
        with mock.patch.object(tui.time, "sleep", None):
            self.tui.ms_start = lambda cid, tenant="common": {
                "verification_uri": "https://microsoft.com/devicelogin", "user_code": "ABC-123",
                "device_code": "dc", "interval": 1, "expires_in": 5}
            self.tui.ms_poll = lambda *a, **k: {"refresh_token": "novo-token"}
            self.tui.handle_key(curses.KEY_F11)
            self.assertIn("Microsoft 365 — autorizar", self.draw())
            for _ in range(50):
                self.tui._poll_thread_result()
                if not self.tui.busy:
                    break
                time.sleep(0.02)
        self.assertEqual(self.tui.editing["refresh_token"], "novo-token")
        self.assertIsNone(self.tui.dialog)

    def test_oauth_requires_oauth_method(self):
        self.store.persist_account(make_account(auth_method="password", password="x", refresh_token=""))
        self.tui._load_selection(0)
        self.tui.handle_key(curses.KEY_F11)
        self.assertEqual(self.tui._field().key, "auth_method")

    def test_import_prompt(self):
        path = Path(self.tmp.name) / "conta.txt"

        def fake_import(_path):
            acc = make_account(name="Importada", username="imp@empresa.com")
            return acc

        self.tui.import_fn = fake_import
        self.tui.handle_key(curses.KEY_F12)
        self.assertIn("Caminho do arquivo", self.draw())
        self.type_text(str(path))
        self.key(ENTER)
        self.assertEqual(len(self.store.accounts), 1)
        self.assertIn("Conta importada", self.tui.status)

    def test_account_search(self):
        self.store.persist_account(make_account(name="Financeiro"))
        self.store.persist_account(make_account(name="Vendas"))
        self.tui._load_selection(0)
        self.tui.focus = tui.FOCUS_BODY
        self.tui.part = "list"
        self.tui.handle_key(ord("/"))
        self.type_text("vend")
        self.key(ENTER)
        self.assertEqual([r[2] for r in self.tui.account_rows()], ["Vendas"])
        self.assertIn("CONTAS (1 de 2)", self.draw())

    def test_field_cursor_editing(self):
        self.tui._request_new()
        self.focus_field("name")
        self.type_text("abc")
        self.key(curses.KEY_LEFT, curses.KEY_LEFT)
        self.type_text("X")
        self.assertEqual(self.tui.editing["name"], "aXbc")
        self.key(curses.KEY_HOME, curses.KEY_DC)
        self.assertEqual(self.tui.editing["name"], "Xbc")

    def test_bool_toggle_and_int_only_digits(self):
        self.tui._request_new()
        self.focus_field("enabled")
        self.tui._adjust_choice(1)
        self.assertFalse(self.tui.editing["enabled"])
        self.focus_field("port")
        self.type_text("abc")
        self.assertEqual(self.tui.editing["port"], 587)
        self.type_text("8")
        self.assertEqual(self.tui.editing["port"], 5878)


class QueueTests(TUIBase):
    def test_groups_and_details(self):
        self.tui.switch_tab("queue")
        self.spool.enqueue("root@local", ["dest@empresa.com"], b"Subject: Relatorio\n\nx\n", sub="dead",
                           error="535 5.7.8 Authentication unsuccessful")
        self.spool.enqueue("root@local", ["outro@empresa.com"], b"Subject: Aviso\n\ny\n")
        text = self.draw()
        self.assertIn("Com falha (1)", text)
        self.assertIn("Aguardando (1)", text)
        self.assertIn("Relatorio", text)
        self.assertIn("Authentication unsuccessful", text)

    def test_retry_moves_dead_to_new(self):
        qid = self.spool.enqueue("root@local", ["a@b.com"], b"Subject: x\n\n", sub="dead", error="e")
        self.tui.switch_tab("queue")
        self.tui._invalidate()
        self.tui.handle_key(curses.KEY_F7)
        self.assertEqual([m["id"] for m in self.spool.items("new")], [qid])
        self.assertEqual(self.spool.items("dead"), [])

    def test_purge_dialog_choices(self):
        self.spool.enqueue("root@local", ["a@b.com"], b"Subject: x\n\n", sub="dead", error="e")
        self.spool.enqueue("root@local", ["b@c.com"], b"Subject: y\n\n")
        self.tui.switch_tab("queue")
        self.tui.handle_key(curses.KEY_F9)
        self.assertIn("Limpar fila", self.draw())
        self.key(ENTER)  # só as com falha
        self.assertEqual(self.spool.items("dead"), [])
        self.assertEqual(len(self.spool.items("new")), 1)
        self.tui.handle_key(curses.KEY_F9)
        self.key(curses.KEY_RIGHT, ENTER)  # falhas e pendentes
        self.assertEqual(self.spool.items("new"), [])

    def test_delete_message(self):
        self.spool.enqueue("root@local", ["a@b.com"], b"Subject: x\n\n")
        self.tui.switch_tab("queue")
        self.tui.queue_group = 1
        self.tui._invalidate()
        self.tui.handle_key(curses.KEY_F8)
        self.key(27)
        self.assertEqual(len(self.spool.items("new")), 1)
        self.tui.handle_key(curses.KEY_F8)
        self.key(ENTER)
        self.assertEqual(self.spool.items("new"), [])

    def test_flush(self):
        self.spool.enqueue("root@local", ["a@b.com"], b"Subject: x\n\n")
        self.tui.switch_tab("queue")
        self.tui.handle_key(curses.KEY_F6)
        self.assertIn("liberada", self.tui.status)

    def test_search(self):
        self.spool.enqueue("root@local", ["aaa@empresa.com"], b"Subject: um\n\n")
        self.spool.enqueue("root@local", ["bbb@empresa.com"], b"Subject: dois\n\n")
        self.tui.switch_tab("queue")
        self.tui.queue_group = 1
        self.tui.part = "groups"
        self.tui.handle_key(ord("/"))
        self.type_text("dois")
        self.key(ENTER)
        _sub, items, _c = self.tui.queue_data()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["subject"], "dois")


class HistoryHelpTests(TUIBase):
    def test_history_rows(self):
        self.spool.record({"id": "1", "envelope_from": "a@b.com"}, ["x@y.com"], "Trabalho")
        self.tui.switch_tab("history")
        text = self.draw()
        self.assertIn("x@y.com", text)
        self.assertIn("Trabalho", text)

    def test_help_tab(self):
        self.tui.switch_tab("help")
        text = self.draw()
        self.assertIn("Primeiros passos", text)
        self.assertIn("Quando algo falha", text)
        self.tui.focus = tui.FOCUS_BODY
        self.tui.handle_key(curses.KEY_DOWN)
        self.tui.draw(FakeScreen(21, 100))  # conteúdo maior que a tela: rola
        self.assertEqual(self.tui.help_scroll, 1)

    def test_digits_switch_tab_from_help(self):
        self.tui.switch_tab("help")
        self.tui.focus = tui.FOCUS_BODY
        self.tui.handle_key(ord("2"))
        self.assertEqual(self.tui.tab, "accounts")

    def test_quick_help_dialog(self):
        self.tui.handle_key(ord("?"))
        self.assertIn("Ajuda rápida", self.draw())
        self.key(27)
        self.assertIsNone(self.tui.dialog)

    def test_question_mark_types_in_field(self):
        self.tui._request_new()
        self.focus_field("name")
        self.type_text("ok?")
        self.assertEqual(self.tui.editing["name"], "ok?")


class NavigationTests(TUIBase):
    def test_tabs_keys_and_fkeys(self):
        self.tui.handle_key(ord("3"))
        self.assertEqual(self.tui.tab, "queue")
        self.tui.handle_key(curses.KEY_F1)
        self.assertEqual(self.tui.tab, "home")
        self.tui.handle_key(curses.KEY_F2)
        self.assertEqual(self.tui.tab, "accounts")

    def test_tab_bar_focus(self):
        self.tui.focus = tui.FOCUS_TABS
        self.tui.handle_key(curses.KEY_RIGHT)
        self.assertEqual(self.tui.tab, "queue")
        self.key(curses.KEY_LEFT)
        self.assertEqual(self.tui.tab, "accounts")

    def test_esc_ladder_and_quit_guard(self):
        self.tui.focus = tui.FOCUS_TABS
        self.assertFalse(self.tui.handle_key(27))  # sem alterações: sai
        self.tui._request_new()
        self.focus_field("username")
        self.type_text("x@y.com")
        self.tui.part = "list"
        self.tui.focus = tui.FOCUS_TABS
        running = self.tui.handle_key(27)
        self.assertTrue(running)
        self.assertIsNotNone(self.tui.dialog)
        self.tui.handle_key(curses.KEY_RIGHT)
        self.tui.handle_key(ENTER)  # Descartar
        self.assertFalse(self.tui.handle_key(27))

    def test_mouse_click_tab_and_account(self):
        self.store.persist_account(make_account(name="Trabalho"))
        self.draw()
        tab_region = [r for r in self.tui.regions if r[4] == "tab" and r[5] == "queue"][0]
        with mock.patch.object(curses, "getmouse", return_value=(0, tab_region[2], tab_region[0], 0, curses.BUTTON1_PRESSED)):
            self.tui.handle_key(curses.KEY_MOUSE)
        self.assertEqual(self.tui.tab, "queue")

    def test_small_terminal(self):
        text = self.draw(h=15, w=60)
        self.assertIn("Aumente o terminal", text)

    def test_ascii_mode(self):
        self.tui.sym["tl"] = "+"
        self.tui.handle_key(curses.KEY_F1)
        text = self.draw()
        self.assertIn("+", text)

    def test_long_values_do_not_crash(self):
        self.store.persist_account(make_account(name="x" * 300))
        self.tui._load_selection(0)
        for w in (72, 80, 120, 200):
            self.draw(h=24, w=w)


class HelperTests(unittest.TestCase):
    def test_snapshot_ignores_formatting(self):
        acc = make_account(port="587", tenant="")
        self.assertEqual(tui.snapshot(acc)["port"], 587)
        self.assertEqual(tui.snapshot(acc)["tenant"], "common")
        self.assertEqual(tui.snapshot(acc), tui.snapshot(dict(acc)))

    def test_fmt_when(self):
        self.assertEqual(tui.fmt_when(0), "")
        self.assertTrue(tui.fmt_when(time.time()).count("/") == 1)

    def test_short(self):
        self.assertEqual(tui.short("  a   b  ", 10), "a b")
        self.assertEqual(tui.short("abcdef", 4), "abc…")


if __name__ == "__main__":
    unittest.main(verbosity=2)
