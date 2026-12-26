#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Tela em modo texto (curses) para configurar as contas do Email Relay.

Uso:  python3 main.py ui        (ou: python3 tui.py)

Teclas:
  Tab / Shift-Tab ........ alterna o foco (lista de contas, campos, botões)
  Seta cima/baixo ....... navega na lista / entre os campos
  Seta esquerda/direita . ajusta escolhas (provedor, segurança, autenticação)
                          e move o cursor em campos de texto
  Espaço / Enter ........ liga/desliga sim/não; Enter também confirma
  F2 Salvar | F3 Validar | F4 Enviar teste | F5 Nova conta
  F6 Excluir | F7 Obter token OAuth2 | F8 Importar .txt OAuth2
  F9 Flush da fila | F10 Limpar fila (2x confirma) | Esc Voltar/sair
O mouse também funciona: clique numa conta, num campo ou num botão.
"""
from __future__ import annotations

import copy
import curses
import threading

from config import (
    PRESETS,
    PROVIDER_ORDER,
    ConfigStore,
    account_from,
    google_auth_url,
    google_exchange_code,
    load_oauth2_txt,
    microsoft_device_poll,
    microsoft_device_start,
    new_account,
    validate_account,
)

SECURITY_ORDER = ["starttls", "ssl", "none"]
AUTH_ORDER = ["password", "oauth2"]

FIELDS = [
    ("name", "Nome da conta", "text"),
    ("provider", "Provedor", "choice"),
    ("host", "Servidor SMTP", "text"),
    ("port", "Porta", "int"),
    ("security", "Segurança", "choice"),
    ("username", "Usuário (e-mail)", "text"),
    ("from_address", "Remetente (From)", "text"),
    ("auth_method", "Autenticação", "choice"),
    ("password", "Senha / senha de app", "secret"),
    ("client_id", "Client ID (OAuth2)", "text"),
    ("client_secret", "Client Secret (OAuth2)", "secret"),
    ("tenant", "Tenant Microsoft", "text"),
    ("refresh_token", "Refresh Token (OAuth2)", "secret"),
    ("timeout", "Timeout (seg)", "int"),
    ("verify_tls", "Verificar certificado TLS", "bool"),
    ("enabled", "Conta ativa", "bool"),
    ("is_default", "Conta padrão", "bool"),
]

BUTTONS = ["Salvar", "Validar", "Enviar teste", "Nova", "Excluir", "Obter token", "Importar txt", "Flush fila", "Limpar fila", "Voltar"]
BUTTON_KEYS = {
    curses.KEY_F2: "Salvar",
    curses.KEY_F3: "Validar",
    curses.KEY_F4: "Enviar teste",
    curses.KEY_F5: "Nova",
    curses.KEY_F6: "Excluir",
    curses.KEY_F7: "Obter token",
    curses.KEY_F8: "Importar txt",
    curses.KEY_F9: "Flush fila",
    curses.KEY_F10: "Limpar fila",
}

GOOGLE_REDIRECT = "http://localhost:53682/"


def _cycle(order, current, step):
    if current not in order:
        return order[0]
    return order[(order.index(current) + step) % len(order)]


class RelayTUI:
    def __init__(self, store: ConfigStore):
        self.store = store
        self.focus = 1  # 0=lista, 1=campos, 2=botões
        self.field_idx = 0
        self.cursor = 0
        self.selected = 0 if store.accounts else -1
        self.editing = None
        self.regions = []  # (y1, y2, x1, x2, action, data)
        self.log_lines = []
        self.status = "Selecione uma conta ou pressione F5 para criar uma nova."
        self.status_kind = "info"  # info|ok|err
        self.busy = False
        self.thread_result = None
        self.confirm_delete = False
        self.confirm_purge = False
        self.input_prompt = None  # (label, buffer, kind)
        self._oauth_ctx = {}
        self._load_selected()

    # ------------------------------------------------------------------
    # estado
    # ------------------------------------------------------------------
    def _log(self, line):
        self.log_lines.append(str(line))
        self.log_lines = self.log_lines[-200:]

    def _set_status(self, text, kind="info"):
        self.status = text
        self.status_kind = kind
        self._log(text)

    def _load_selected(self):
        if 0 <= self.selected < len(self.store.accounts):
            stored = self.store.accounts[self.selected]
            self.editing = self.store.decrypted(stored)
        elif self.editing is None:
            self.editing = new_account()
            if not self.store.accounts:
                self.editing["is_default"] = True
        self.field_idx = 0
        self.cursor = 0
        self.confirm_delete = False

    def _apply_provider_preset(self, old_provider):
        new_provider = self.editing.get("provider")
        preset = PRESETS.get(new_provider)
        if not preset:
            return
        old_preset = PRESETS.get(old_provider, {})
        host_now = (self.editing.get("host") or "").strip()
        if not host_now or host_now == old_preset.get("host"):
            self.editing["host"] = preset["host"]
            self.editing["port"] = preset["port"]
            self.editing["security"] = preset["security"]

    # ------------------------------------------------------------------
    # ações dos botões
    # ------------------------------------------------------------------
    def _normalize_editing(self):
        acc = dict(self.editing)
        for key in ("port", "timeout"):
            try:
                acc[key] = int(acc.get(key) or (587 if key == "port" else 20))
            except (TypeError, ValueError):
                acc[key] = 587 if key == "port" else 20
        for key in ("name", "host", "username", "from_address", "client_id",
                    "client_secret", "tenant", "refresh_token"):
            acc[key] = (acc.get(key) or "").strip()
        acc["password"] = acc.get("password") or ""
        if not acc.get("tenant"):
            acc["tenant"] = "common"
        return acc

    def _do_save(self):
        acc = self._normalize_editing()
        self.editing = acc
        try:
            self.store.persist_account(acc)
        except Exception as exc:
            self._set_status(f"ERRO ao salvar: {exc}", "err")
            return
        # ressincroniza a seleção com a lista recarregada do store
        for idx, stored in enumerate(self.store.accounts):
            if stored.get("id") == acc.get("id"):
                self.selected = idx
                break
        self._load_selected()
        self._set_status("Conta salva com os segredos criptografados.", "ok")

    def _do_new(self):
        self.editing = new_account()
        self.editing["provider"] = "microsoft365"
        self._apply_provider_preset("custom")
        if not self.store.accounts:
            self.editing["is_default"] = True
        self.selected = -1
        self.field_idx = 0
        self.cursor = 0
        self.focus = 1
        self.confirm_delete = False
        self._set_status("Nova conta: preencha os campos e pressione Salvar (F2).")

    def _do_delete(self):
        acc_id = (self.editing or {}).get("id")
        if not acc_id or self.store.get(acc_id) is None:
            self._set_status("Esta conta ainda não foi salva; nada a excluir.", "err")
            return
        if not self.confirm_delete:
            self.confirm_delete = True
            self._set_status("Excluir esta conta? Pressione F6 de novo (ou clique em Excluir) para confirmar; Esc cancela.", "err")
            return
        self.confirm_delete = False
        self.store.delete_account(acc_id)
        self.selected = 0 if self.store.accounts else -1
        self.editing = None
        self._load_selected()
        self._set_status("Conta excluída.", "ok")

    def _start_thread(self, target, kind):
        if self.busy:
            self._set_status("Aguarde a operação em andamento terminar.", "err")
            return
        self.busy = True
        self.thread_result = None

        def runner():
            try:
                target()
            except Exception as exc:  # surpresas não devem derrubar a tela
                self.thread_result = {"kind": kind, "ok": False,
                                      "lines": [f"ERRO inesperado: {type(exc).__name__}: {exc}"]}
            finally:
                self.busy = False

        threading.Thread(target=runner, daemon=True).start()

    def _do_validate(self, send_test):
        acc = self._normalize_editing()
        if not (acc.get("host") or "").strip():
            self._set_status("Preencha o servidor SMTP antes de validar.", "err")
            return
        recipient = None
        if send_test:
            recipient = account_from(acc)
            if "@" not in recipient:
                self._set_status("Para 'Enviar teste', defina Usuário ou Remetente com um e-mail válido.", "err")
                return
        self._set_status("Validando ... (conectando no provedor)")
        acc_id = acc.get("id")

        def work():
            ok, lines = validate_account(
                acc,
                test_recipient=recipient,
                on_token_refreshed=lambda tok: self.store.update_refresh_token(acc_id, tok),
            )
            self.thread_result = {"kind": "validate", "ok": ok, "lines": lines}

        self._start_thread(work, "validate")

    def _do_oauth(self):
        acc = self._normalize_editing()
        provider = acc.get("provider")
        if (acc.get("auth_method") or "password") != "oauth2":
            self._set_status("Defina Autenticação = oauth2 antes de obter o token.", "err")
            return
        if provider == "microsoft365":
            client_id = acc.get("client_id") or ""
            if not client_id:
                self._set_status("Preencha o Client ID (registrado no Azure AD) antes de obter o token.", "err")
                return
            self._set_status("Solicitando código de ativação ao Microsoft 365 ...")
            try:
                info = microsoft_device_start(client_id, tenant=acc.get("tenant") or "common")
            except Exception as exc:
                self._set_status(f"ERRO ao iniciar o fluxo Microsoft: {exc}", "err")
                return
            url = info.get("verification_uri") or "https://microsoft.com/devicelogin"
            code = info.get("user_code") or "?"
            self._log(f"Abra {url} no navegador e informe o código: {code}")
            self._set_status(f"Código {code} — autorize em {url} (aguardando ...)", "info")
            device_code = info.get("device_code")
            interval = int(info.get("interval") or 5)
            expires = int(info.get("expires_in") or 900)

            def work():
                def on_wait(seconds):
                    self._log(f"Aguardando autorização ... (nova tentativa em {seconds}s)")

                resp = microsoft_device_poll(
                    client_id, device_code,
                    tenant=acc.get("tenant") or "common",
                    interval=interval, timeout_s=min(expires, 900), on_wait=on_wait,
                )
                self.thread_result = {"kind": "oauth", "ok": True,
                                      "lines": ["Autorização Microsoft concluída."],
                                      "refresh_token": resp.get("refresh_token", "")}
            self._start_thread(work, "oauth")
        elif provider == "google":
            client_id = acc.get("client_id") or ""
            if not client_id:
                self._set_status("Preencha o Client ID (Google Cloud Console) antes de obter o token.", "err")
                return
            url = google_auth_url(client_id, GOOGLE_REDIRECT)
            self._log("1) Abra a URL abaixo no navegador e autorize o acesso:")
            self._log(url)
            self._log("2) Após autorizar, o navegador tentará abrir localhost:53682 (página vazia é normal).")
            self._log("3) Copie o parâmetro 'code' da URL da barra de endereços e cole abaixo.")
            self.input_prompt = ("Código de autorização do Google: ", "", "google_code")
            self._set_status("Cole o código de autorização do Google e pressione Enter.")
        else:
            self._set_status("Obtenção automática de token disponível para Microsoft 365 e Google. "
                             "Para provedor personalizado, cole o refresh token manualmente.", "err")

    def _finish_google_code(self, code):
        acc = self._normalize_editing()
        client_id = acc.get("client_id") or ""
        client_secret = acc.get("client_secret") or ""
        if not client_secret:
            self._set_status("O Google exige o Client Secret para trocar o código por token.", "err")
            return
        self._set_status("Trocando o código por refresh token ...")

        def work():
            resp = google_exchange_code(client_id, client_secret, code, GOOGLE_REDIRECT)
            token = resp.get("refresh_token") or ""
            if not token:
                self.thread_result = {"kind": "oauth", "ok": False,
                                      "lines": ["O Google não devolveu refresh_token. "
                                                "Revogue o acesso em myaccount.google.com/permissions e tente de novo."]}
                return
            self.thread_result = {"kind": "oauth", "ok": True,
                                  "lines": ["Autorização Google concluída."],
                                  "refresh_token": token}
        self._start_thread(work, "oauth")

    def _poll_thread_result(self):
        result = self.thread_result
        if not result:
            return
        self.thread_result = None
        for line in result.get("lines", []):
            self._log(line)
        if result.get("refresh_token"):
            self.editing["refresh_token"] = result["refresh_token"]
            self._set_status("Refresh token obtido e preenchido no campo. Pressione Salvar (F2).", "ok")
        elif result["kind"] == "validate":
            if result.get("ok"):
                self._set_status("Validação concluída: configuração OK.", "ok")
            else:
                self._set_status("Validação falhou — veja o log abaixo.", "err")
        elif not result.get("ok"):
            self._set_status("Operação falhou — veja o log abaixo.", "err")

    def _spool(self):
        from config import spool_dir_for
        from relay import Spool

        return Spool(spool_dir_for(self.store.path))

    def _do_flush(self):
        try:
            n = self._spool().flush_due()
        except Exception as exc:
            self._set_status(f"ERRO no flush da fila: {exc}", "err")
            return
        self._set_status(f"Flush: {n} mensagem(ns) devidas agora. O worker entrega em instantes.", "ok")

    def _do_purge(self):
        if not self.confirm_purge:
            self.confirm_purge = True
            self._set_status("Limpar a fila? Isto apaga pendentes (new/) e mortas (dead/). Pressione F10 de novo (ou clique em Limpar fila) para confirmar; Esc cancela.", "err")
            return
        self.confirm_purge = False
        try:
            removed = self._spool().purge(("new", "dead"))
        except Exception as exc:
            self._set_status(f"ERRO ao limpar a fila: {exc}", "err")
            return
        self._set_status(f"Fila limpa: {removed} mensagem(ns) removida(s).", "ok")

    def _press_button(self, label):
        if label == "Salvar":
            self._do_save()
        elif label == "Validar":
            self._do_validate(send_test=False)
        elif label == "Enviar teste":
            self._do_validate(send_test=True)
        elif label == "Nova":
            self._do_new()
        elif label == "Excluir":
            self._do_delete()
        elif label == "Obter token":
            self._do_oauth()
        elif label == "Importar txt":
            self._do_import_prompt()
        elif label == "Flush fila":
            self._do_flush()
        elif label == "Limpar fila":
            self._do_purge()
        elif label == "Voltar":
            return False  # encerra a tela
        return True

    # ------------------------------------------------------------------
    # desenho
    # ------------------------------------------------------------------
    @staticmethod
    def _safe(stdscr, y, x, text, attr=0):
        h, w = stdscr.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        try:
            stdscr.addnstr(y, x, text, max(0, w - x - 1), attr)
        except curses.error:
            pass

    def _field_value(self, key, kind):
        val = self.editing.get(key)
        if kind == "bool":
            return "sim" if val else "não"
        if kind == "secret":
            text = val or ""
            return "•" * min(len(text), 40) + (f" ({len(text)} chars)" if len(text) > 40 else "")
        if val is None:
            return ""
        return str(val)

    def _hint(self):
        acc = self.editing
        if self.input_prompt:
            return ""
        provider = acc.get("provider")
        auth = acc.get("auth_method")
        if provider == "microsoft365" and auth == "oauth2":
            return "M365/OAuth2: Client ID do app Azure AD + Tenant. Use 'Obter token' ou 'Importar txt' (F8)."
        if provider == "microsoft365":
            return "M365/senha: a Microsoft bloqueia SMTP Basic Auth na maioria dos tenants — prefira OAuth2 ou SMTP AUTH habilitado."
        if provider == "google" and auth == "oauth2":
            return "Google/OAuth2: Client ID + Secret do Google Cloud Console. Use 'Obter token' ou 'Importar txt' (F8)."
        if provider == "google":
            return "Google/senha: use uma Senha de app (requer verificação em 2 etapas), não a senha da conta."
        if auth == "oauth2":
            return "OAuth2 em provedor personalizado: cole o refresh token manualmente."
        return "Tab alterna o foco · F2 Salvar · F3 Validar · F4 Enviar teste · F7 Obter token"

    def draw(self, stdscr):
        h, w = stdscr.getmaxyx()
        self.regions = []
        accent = curses.color_pair(1) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
        focus_attr = curses.color_pair(3) if curses.has_colors() else curses.A_REVERSE
        ok_attr = curses.color_pair(4) if curses.has_colors() else 0
        err_attr = curses.color_pair(5) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD

        self._safe(stdscr, 0, 0, " Email Relay — Configuração de contas ".ljust(w), accent)
        sub = (f" Relay local: {self.store.data.get('listen_host', '0.0.0.0')}:"
               f"{self.store.data.get('listen_port', 25)} (alterar no config.json e reiniciar) "
               f"· config: {self.store.path}")
        self._safe(stdscr, 1, 0, sub[:w - 1])

        list_w = max(24, min(34, w // 3))
        top, bottom = 3, h - 7
        if bottom <= top + 2:
            bottom = top + 3

        # --- lista de contas
        self._safe(stdscr, top, 1, "CONTAS (↑/↓)", accent if self.focus == 0 else 0)
        for idx, acc in enumerate(self.store.accounts):
            y = top + 1 + idx
            if y >= bottom:
                break
            label = acc.get("name") or acc.get("username") or "(sem nome)"
            marker = "*" if acc.get("is_default") else " "
            state = "" if acc.get("enabled", True) else " [off]"
            text = f"{marker} {label}{state}"
            attr = curses.A_REVERSE if idx == self.selected and self.selected >= 0 else 0
            self._safe(stdscr, y, 1, text[:list_w - 1], attr)
            self.regions.append((y, y, 1, list_w, "account", idx))
        if not self.store.accounts:
            self._safe(stdscr, top + 1, 1, "(nenhuma conta — F5 para criar)")
        if self.selected == -1 and self.editing is not None:
            self._safe(stdscr, bottom - 1, 1, "editando conta nova (não salva)", err_attr)

        # --- campos
        fx = list_w + 2
        self._safe(stdscr, top, fx, "DADOS DA CONTA", accent if self.focus == 1 else 0)
        self._safe(stdscr, top + 1, fx, self._hint()[: max(10, w - fx - 1)])
        field_top = top + 3
        visible = max(1, bottom - field_top)
        start = 0
        if self.field_idx >= visible:
            start = self.field_idx - visible + 1
        for row in range(visible):
            idx = start + row
            if idx >= len(FIELDS):
                break
            key, label, kind = FIELDS[idx]
            y = field_top + row
            is_focus = self.focus == 1 and idx == self.field_idx
            prefix = "» " if is_focus else "  "
            value = self._field_value(key, kind)
            if kind in ("choice", "bool"):
                value = f"< {value} >"
            text = f"{prefix}{label:<32} {value}"
            self._safe(stdscr, y, fx, text[: max(10, w - fx - 1)], focus_attr if is_focus else 0)
            self.regions.append((y, y, fx, w - 1, "field", idx))
            if is_focus and kind in ("text", "int", "secret"):
                cursor_x = fx + len(f"{prefix}{label:<32} ") + min(self.cursor, len(str(self.editing.get(key) or "")))
                if cursor_x < w - 1:
                    try:
                        stdscr.move(y, cursor_x)
                    except curses.error:
                        pass

        # --- status / log
        log_top = h - 6
        status_attr = ok_attr if self.status_kind == "ok" else err_attr if self.status_kind == "err" else 0
        self._safe(stdscr, log_top, 0, self.status[: w - 1], status_attr)
        if self.input_prompt:
            label, buf, _kind = self.input_prompt
            self._safe(stdscr, log_top + 1, 0, (label + buf)[: w - 1], curses.A_BOLD)
        else:
            tail = self.log_lines[-(len(self.log_lines) % 1000):]
            shown = tail[-3:] if tail else []
            for i, line in enumerate(shown):
                self._safe(stdscr, log_top + 1 + i, 0, ("  " + line)[: w - 1])
        if self.busy:
            self._safe(stdscr, log_top, w - 12, "processando…")

        # --- botões
        btn_y = h - 2
        x = 1
        for label in BUTTONS:
            text = f"[ {label} ]"
            attr = curses.A_REVERSE if self.focus == 2 else 0
            if label == "Excluir" and self.confirm_delete:
                attr |= err_attr
            if label == "Limpar fila" and self.confirm_purge:
                attr |= err_attr
            self._safe(stdscr, btn_y, x, text, attr)
            self.regions.append((btn_y, btn_y, x, x + len(text) - 1, "button", label))
            x += len(text) + 1
        keys_help = "F2 Salvar · F3 Validar · F4 Teste · F5 Nova · F6 Excluir · F7 Token · F8 Importar · F9 Flush · F10 Limpar · Esc Sair"
        self._safe(stdscr, h - 1, 0, keys_help[: w - 1])

    # ------------------------------------------------------------------
    # entrada
    # ------------------------------------------------------------------
    def _move_field(self, delta):
        self.field_idx = (self.field_idx + delta) % len(FIELDS)
        key, _label, kind = FIELDS[self.field_idx]
        self.cursor = len(str(self.editing.get(key) or "")) if kind in ("text", "int", "secret") else 0

    def _adjust_choice(self, step):
        key, _label, kind = FIELDS[self.field_idx]
        if kind == "choice":
            order = {"provider": PROVIDER_ORDER, "security": SECURITY_ORDER,
                     "auth_method": AUTH_ORDER}[key]
            old = self.editing.get(key)
            self.editing[key] = _cycle(order, old, step)
            if key == "provider":
                self._apply_provider_preset(old)
        elif kind == "bool":
            self.editing[key] = not bool(self.editing.get(key))

    def _type_char(self, ch):
        key, _label, kind = FIELDS[self.field_idx]
        if kind not in ("text", "int", "secret"):
            return
        if kind == "int" and not ch.isdigit():
            return
        text = str(self.editing.get(key) or "")
        text = text[: self.cursor] + ch + text[self.cursor:]
        self.editing[key] = int(text) if kind == "int" and text.isdigit() else text
        self.cursor += 1

    def _backspace(self):
        key, _label, kind = FIELDS[self.field_idx]
        if kind not in ("text", "int", "secret") or self.cursor <= 0:
            return
        text = str(self.editing.get(key) or "")
        text = text[: self.cursor - 1] + text[self.cursor:]
        self.cursor -= 1
        self.editing[key] = int(text) if kind == "int" and text.isdigit() else text

    def _do_import_prompt(self):
        self.input_prompt = ("Caminho do arquivo .txt OAuth2: ", "", "import_path")
        self._set_status("Informe o caminho do .txt (modelo: main.py oauth2-template) e pressione Enter.")

    def _finish_import_path(self, path_text):
        try:
            acc = load_oauth2_txt(path_text)
        except (ValueError, FileNotFoundError, OSError) as exc:
            self._set_status(f"ERRO ao ler o .txt: {exc}", "err")
            return
        # dedupe por provedor+usuario, preservando o id se ja existir
        for idx, stored in enumerate(self.store.accounts):
            if (stored.get("provider") == acc.get("provider")
                    and (stored.get("username") or "").strip().lower()
                    == (acc.get("username") or "").strip().lower()):
                acc["id"] = stored.get("id")
                if not (acc.get("name") or "").strip():
                    acc["name"] = stored.get("name") or ""
                self.selected = idx
                break
        else:
            self.selected = len(self.store.accounts)  # posicao da nova conta apos salvar
        try:
            self.store.persist_account(acc)
        except Exception as exc:
            self._set_status(f"ERRO ao salvar a conta importada: {exc}", "err")
            return
        self.editing = None
        self._load_selected()
        self._set_status(
            f"Conta importada do .txt: {acc.get('name') or acc.get('username')} "
            f"[{acc.get('provider')}/{acc.get('auth_method')}].",
            "ok",
        )

    def _handle_input_prompt(self, key):
        label, buf, kind = self.input_prompt
        if key in (10, 13, curses.KEY_ENTER):
            self.input_prompt = None
            if buf.strip():
                if kind == "import_path":
                    self._finish_import_path(buf.strip())
                else:
                    self._finish_google_code(buf.strip())
            return True
        if key == 27:
            self.input_prompt = None
            self._set_status("Entrada cancelada.")
            return True
        if key in (curses.KEY_BACKSPACE, 127, 8):
            buf = buf[:-1]
        elif 32 <= key < 0x110000:
            buf += chr(key)
        self.input_prompt = (label, buf, kind)
        return True

    def _handle_mouse(self, stdscr):
        try:
            _id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return True
        if not (bstate & curses.BUTTON1_PRESSED):
            return True
        for (y1, y2, x1, x2, action, data) in self.regions:
            if y1 <= y <= y2 and x1 <= x <= x2:
                if action == "account":
                    self.selected = data
                    self._load_selected()
                    self.focus = 0
                elif action == "field":
                    self.field_idx = data
                    self.focus = 1
                    key, _label, kind = FIELDS[data]
                    self.cursor = len(str(self.editing.get(key) or "")) if kind in ("text", "int", "secret") else 0
                elif action == "button":
                    self.focus = 2
                    return self._press_button(data)
                return True
        return True

    def run(self, stdscr):
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            curses.init_pair(3, curses.COLOR_YELLOW, -1)
            curses.init_pair(4, curses.COLOR_GREEN, -1)
            curses.init_pair(5, curses.COLOR_RED, -1)
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
        except curses.error:
            pass
        stdscr.keypad(True)
        stdscr.timeout(120)

        running = True
        while running:
            self._poll_thread_result()
            stdscr.erase()
            self.draw(stdscr)
            stdscr.refresh()
            try:
                key = stdscr.getch()
            except curses.error:
                continue
            if key == -1:
                continue

            if self.input_prompt:
                self._handle_input_prompt(key)
                continue
            if self.confirm_delete and key == 27:
                self.confirm_delete = False
                self._set_status("Exclusão cancelada.")
                continue
            if self.confirm_purge and key == 27:
                self.confirm_purge = False
                self._set_status("Limpeza da fila cancelada.")
                continue

            if key == curses.KEY_MOUSE:
                running = self._handle_mouse(stdscr)
                continue
            if key in BUTTON_KEYS:
                running = self._press_button(BUTTON_KEYS[key])
                continue
            if key == 27:  # Esc
                if self.focus == 1:
                    self.focus = 0
                elif self.focus == 2:
                    self.focus = 1
                else:
                    running = False
                continue
            if key == 9 or key == curses.KEY_BTAB:  # Tab / Shift-Tab
                step = 1 if key == 9 else -1
                self.focus = (self.focus + step) % 3
                continue

            if self.focus == 0:  # lista
                if key in (curses.KEY_UP, curses.KEY_DOWN) and self.store.accounts:
                    delta = -1 if key == curses.KEY_UP else 1
                    self.selected = max(0, min(len(self.store.accounts) - 1, self.selected + delta))
                    self._load_selected()
                elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT):
                    self.focus = 1
            elif self.focus == 1:  # campos
                if key == curses.KEY_UP:
                    self._move_field(-1)
                elif key == curses.KEY_DOWN:
                    self._move_field(1)
                elif key == curses.KEY_LEFT:
                    _k, _l, kind = FIELDS[self.field_idx]
                    if kind in ("text", "int", "secret"):
                        self.cursor = max(0, self.cursor - 1)
                    else:
                        self._adjust_choice(-1)
                elif key == curses.KEY_RIGHT:
                    _k, _l, kind = FIELDS[self.field_idx]
                    if kind in ("text", "int", "secret"):
                        self.cursor = min(len(str(self.editing.get(_k) or "")), self.cursor + 1)
                    else:
                        self._adjust_choice(1)
                elif key in (curses.KEY_BACKSPACE, 127, 8):
                    self._backspace()
                elif key == curses.KEY_DC:
                    k2, _l2, kind2 = FIELDS[self.field_idx]
                    if kind2 in ("text", "int", "secret"):
                        text = str(self.editing.get(k2) or "")
                        text = text[: self.cursor] + text[self.cursor + 1:]
                        self.editing[k2] = int(text) if kind2 == "int" and text.isdigit() else text
                elif key in (10, 13, curses.KEY_ENTER, ord(" ")):
                    _k, _l, kind = FIELDS[self.field_idx]
                    if kind in ("choice", "bool"):
                        self._adjust_choice(1)
                    elif key in (10, 13, curses.KEY_ENTER):
                        self._move_field(1)
                    elif kind in ("text", "int", "secret"):
                        self._type_char(" ")
                elif 32 <= key < 0x110000:
                    self._type_char(chr(key))
            elif self.focus == 2:  # botões (Enter/Espaço acionam o primeiro? use Tab+F2..F7 ou mouse)
                if key in (10, 13, curses.KEY_ENTER, ord(" ")):
                    running = self._press_button("Salvar")
                elif key == curses.KEY_LEFT:
                    self.focus = 1
                elif key == curses.KEY_RIGHT:
                    self.focus = 0
        return running


def main():
    store = ConfigStore()
    curses.wrapper(lambda s: RelayTUI(store).run(s))


if __name__ == "__main__":
    main()
