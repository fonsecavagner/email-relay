#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Tela em modo texto (curses) do Email Relay, no mesmo modelo da interface web.

Uso:  python3 main.py ui        (ou: python3 tui.py)

Abas (as mesmas da web):  1 Início · 2 Contas · 3 Fila · 4 Histórico · 5 Ajuda

Navegação
  Tab / Shift-Tab ....... próxima área (abas → conteúdo → ações)
  Setas ................. navegam; ←/→ trocam de aba, ajustam escolhas e
                          movem o cursor; 1-5 vão direto para uma aba
  Enter ................. ativa (abre a conta, aciona o botão em foco)
  / ..................... buscar (Contas, Fila, Histórico)
  ? ..................... ajuda rápida com todas as teclas
  Esc ................... fecha a janela, volta um nível ou sai (avisa se
                          houver alteração não salva)
Ações da aba Contas:  F6 Nova · F7 Salvar · F8 Validar · F9 Enviar teste
                      F10 Excluir (pede confirmação) · F11 Obter token ·
                      F12 Importar .txt
Ações da aba Fila:    F6 Enviar pendentes agora · F7 Tentar de novo ·
                      F8 Apagar mensagem · F9 Limpar fila
O mouse funciona: clique nas abas, contas, campos, mensagens e botões.
Defina EMAIL_RELAY_TUI_ASCII=1 para terminais sem UTF-8.
"""
from __future__ import annotations

import copy
import curses
import locale
import os
import select
import socket
import sys
import textwrap
import threading
import time
from datetime import datetime

from i18n import translator_for

from config import (
    PRESETS,
    PROVIDER_ORDER,
    PROVIDER_SHORT,
    ConfigStore,
    account_from,
    account_problems,
    google_auth_url,
    google_exchange_code,
    load_oauth2_txt,
    local_ipv4_addresses,
    microsoft_device_poll,
    microsoft_device_start,
    new_account,
    normalize_listen_host,
    spool_dir_for,
    validate_account,
)

APP_VERSION = "1.7.2"
GOOGLE_REDIRECT = "http://localhost:53682/"
MIN_H, MIN_W = 20, 72
_translator = None


def t(text, **kw):
    """Traduz texto pt-BR; antes do RelayTUI inicializar, mantém o original."""
    return _translator.tr(text, **kw) if _translator is not None else str(text)


SECURITY_ORDER = ["starttls", "ssl", "none"]
SECURITY_LABEL = {"starttls": "STARTTLS", "ssl": "SSL/TLS", "none": "Sem criptografia"}
AUTH_ORDER = ["oauth2", "password"]
AUTH_LABEL = {"oauth2": "OAuth2 (token)", "password": "Senha"}

TABS = [("home", "Início"), ("accounts", "Contas"), ("queue", "Fila"),
        ("history", "Histórico"), ("help", "Ajuda")]
FOCUS_TABS, FOCUS_BODY, FOCUS_ACTIONS = 0, 1, 2

QUEUE_GROUPS = [("dead", "Com falha"), ("new", "Aguardando"), ("cur", "Enviando")]


class Field:
    """Campo do formulário de conta (com visibilidade condicional)."""

    __slots__ = ("key", "label", "kind", "section", "hint", "when")

    def __init__(self, key, label, kind, section, hint="", when=None):
        self.key, self.label, self.kind = key, label, kind
        self.section, self.hint = section, hint
        self.when = when or (lambda acc: True)


def _is_oauth(acc):
    return (acc.get("auth_method") or "password") == "oauth2"


ALL_FIELDS = [
    Field("provider", "Provedor", "choice", "Conexão",
          "Escolher o provedor preenche servidor, porta e segurança."),
    Field("host", "Servidor SMTP", "text", "Conexão", "Ex.: smtp.office365.com"),
    Field("port", "Porta", "int", "Conexão", "587 (STARTTLS) · 465 (SSL/TLS) · 25 (sem criptografia)"),
    Field("security", "Segurança", "choice", "Conexão",
          "STARTTLS: começa em claro e sobe para TLS. SSL/TLS: TLS desde o início."),
    Field("verify_tls", "Verificar certificado TLS", "bool", "Conexão",
          "Desligue só em servidor interno com certificado próprio."),
    Field("name", "Nome da conta", "text", "Identificação",
          "Como a conta aparece na lista. Ex.: Trabalho, Financeiro."),
    Field("username", "E-mail da caixa", "text", "Identificação", "A conta que autentica no provedor."),
    Field("from_address", "Remetente (From)", "text", "Identificação",
          "Deixe vazio para usar o e-mail da caixa."),
    Field("auth_method", "Autenticação", "choice", "Autenticação",
          "OAuth2 (recomendado para Microsoft 365 e Google) ou Senha."),
    Field("client_id", "Client ID", "text", "Autenticação",
          "ID do aplicativo registrado (Azure AD / Google Cloud Console).", _is_oauth),
    Field("tenant", "Tenant Microsoft", "text", "Autenticação",
          "'common', o domínio (contoso.onmicrosoft.com) ou o ID do tenant.",
          lambda acc: _is_oauth(acc) and acc.get("provider") == "microsoft365"),
    Field("client_secret", "Client Secret", "secret", "Autenticação",
          "O Google exige o Client Secret.", lambda acc: _is_oauth(acc) and acc.get("provider") == "google"),
    Field("refresh_token", "Refresh token", "secret", "Autenticação",
          "Use F11 Obter token (Microsoft/Google) ou F12 Importar .txt.", _is_oauth),
    Field("password", "Senha / senha de app", "secret", "Autenticação",
          "Google: Senha de app (com verificação em 2 etapas). M365: SMTP AUTH habilitado.", lambda acc: not _is_oauth(acc)),
    Field("timeout", "Timeout (seg)", "int", "Opções", "Tempo máximo para falar com o servidor SMTP."),
    Field("enabled", "Conta ativa", "bool", "Opções", "Contas pausadas não enviam."),
    Field("is_default", "Conta padrão", "bool", "Opções", "Usada quando o remetente não casa com nenhuma conta."),
]
_FIELD_ORIGINALS = copy.deepcopy(ALL_FIELDS)
EDIT_KEYS = [f.key for f in ALL_FIELDS]
SECTIONS = ["Conexão", "Identificação", "Autenticação", "Opções"]

FIELD_HINT_FALLBACK = "Tab muda de área · ↑↓ próximo campo · F7 Salvar · F8 Validar · F9 Enviar teste"


def visible_fields(acc):
    """Campos visíveis para a conta (OAuth2 esconde senha; senha esconde OAuth2)."""
    return [f for f in ALL_FIELDS if f.when(acc)]


def normalize_account(acc):
    """Mesmos ajustes do Salvar (tipos, espaços, tenant padrão)."""
    out = dict(acc)
    for key in ("port", "timeout"):
        try:
            out[key] = int(out.get(key) or (587 if key == "port" else 20))
        except (TypeError, ValueError):
            out[key] = 587 if key == "port" else 20
    for key in ("name", "host", "username", "from_address", "client_id",
                "client_secret", "tenant", "refresh_token"):
        out[key] = str(out.get(key) or "").strip()
    out["password"] = out.get("password") or ""
    if not out.get("tenant"):
        out["tenant"] = "common"
    for key in ("verify_tls", "enabled", "is_default"):
        out[key] = bool(out.get(key))
    return out


def snapshot(acc):
    norm = normalize_account(acc)
    return {k: norm.get(k) for k in EDIT_KEYS}


def fmt_when(ts, full=False):
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M:%S" if full else "%d/%m %H:%M")


def account_state(acc_stored, acc_plain):
    """(chave do símbolo, texto) para a lista de contas."""
    if account_problems(acc_plain):
        return "warn", "incompleta"
    if not acc_stored.get("enabled", True):
        return "paused", "pausada"
    return "ok", "ativa"


_PROVIDER_LABELS = {}
_ACCOUNT_STATE_LABELS = {}
_ACCOUNT_PROBLEM_LABELS = {}
_CONFIG_MESSAGE_LABELS = {}


def _provider_label(provider):
    return _PROVIDER_LABELS.get(provider, str(provider))


def _problem_text(problem):
    return _ACCOUNT_PROBLEM_LABELS.get(problem, str(problem))


def _config_message(text):
    """Traduz só frases fixas da camada de config, não exceções internas."""
    return _CONFIG_MESSAGE_LABELS.get(text, text)


def cycle(order, current, step):
    if current not in order:
        return order[0]
    return order[(order.index(current) + step) % len(order)]


def fit(text, width):
    """Trunca sem juntar espaços (mantém o alinhamento das colunas)."""
    text = str(text or "").replace("\n", " ")
    if width <= 1:
        return ""
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def short(text, width):
    text = " ".join(str(text or "").split())
    if width <= 1:
        return ""
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def default_smtp_probe(store):
    host = normalize_listen_host(store.data.get("listen_host", "0.0.0.0"))
    try:
        port = int(store.data.get("listen_port", 25) or 25)
    except (TypeError, ValueError):
        port = 25
    target = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((target, port), timeout=0.4):
            return True
    except OSError:
        return False


def default_spool(store):
    from relay import Spool

    return Spool(spool_dir_for(store.path))


class RelayTUI:
    def __init__(self, store: ConfigStore, *, spool_factory=None, smtp_probe=None,
                 validate_fn=None, ms_start=None, ms_poll=None, google_url=None,
                 google_exchange=None, import_fn=None, clock=time.time):
        global _translator
        _translator = self.t = translator_for(store.path, store.data)
        global _PROVIDER_LABELS, _ACCOUNT_STATE_LABELS
        global _ACCOUNT_PROBLEM_LABELS, _CONFIG_MESSAGE_LABELS
        _PROVIDER_LABELS = {
            "microsoft365": t("Microsoft 365"), "google": t("Google"), "custom": t("Personalizado"),
        }
        global _SECURITY_LABELS, _AUTH_LABELS, _SECTION_LABELS
        _SECURITY_LABELS = {
            "starttls": t("STARTTLS"), "ssl": t("SSL/TLS"), "none": t("Sem criptografia"),
        }
        _AUTH_LABELS = {"oauth2": t("OAuth2 (token)"), "password": t("Senha")}
        _SECTION_LABELS = {
            "Conexão": t("Conexão"), "Identificação": t("Identificação"),
            "Autenticação": t("Autenticação"), "Opções": t("Opções"),
        }
        _ACCOUNT_STATE_LABELS = {
            "ativa": t("ativa"), "incompleta": t("incompleta"), "pausada": t("pausada"),
            "não salva": t("não salva"), "segredo ilegível": t("segredo ilegível"),
        }
        _ACCOUNT_PROBLEM_LABELS = {
            "Servidor SMTP (host) vazio.": t("Servidor SMTP (host) vazio."),
            "Porta inválida (use 1-65535).": t("Porta inválida (use 1-65535)."),
            "Usuário vazio.": t("Usuário vazio."),
            "Client ID vazio (OAuth2).": t("Client ID vazio (OAuth2)."),
            "Refresh token vazio (OAuth2).": t("Refresh token vazio (OAuth2)."),
            "Client secret vazio (o Google exige).": t("Client secret vazio (o Google exige)."),
            "Senha vazia.": t("Senha vazia."),
        }
        _CONFIG_MESSAGE_LABELS = {
            "Configuração incompleta:": t("Configuração incompleta:"),
        }
        _CONFIG_MESSAGE_LABELS.update(_ACCOUNT_PROBLEM_LABELS)
        TABS[:] = [("home", t("Início")), ("accounts", t("Contas")), ("queue", t("Fila")),
                   ("history", t("Histórico")), ("help", t("Ajuda"))]
        QUEUE_GROUPS[:] = [("dead", t("Com falha")), ("new", t("Aguardando")), ("cur", t("Enviando"))]
        for key, label, section, hint in [
            ("provider", t("Provedor"), t("Conexão"), t("Escolher o provedor preenche servidor, porta e segurança.")),
            ("host", t("Servidor SMTP"), t("Conexão"), t("Ex.: smtp.office365.com")),
            ("port", t("Porta"), t("Conexão"), t("587 (STARTTLS) · 465 (SSL/TLS) · 25 (sem criptografia)")),
            ("security", t("Segurança"), t("Conexão"), t("STARTTLS: começa em claro e sobe para TLS. SSL/TLS: TLS desde o início.")),
            ("verify_tls", t("Verificar certificado TLS"), t("Conexão"), t("Desligue só em servidor interno com certificado próprio.")),
            ("name", t("Nome da conta"), t("Identificação"), t("Como a conta aparece na lista. Ex.: Trabalho, Financeiro.")),
            ("username", t("E-mail da caixa"), t("Identificação"), t("A conta que autentica no provedor.")),
            ("from_address", t("Remetente (From)"), t("Identificação"), t("Deixe vazio para usar o e-mail da caixa.")),
            ("auth_method", t("Autenticação"), t("Autenticação"), t("OAuth2 (recomendado para Microsoft 365 e Google) ou Senha.")),
            ("client_id", t("Client ID"), t("Autenticação"), t("ID do aplicativo registrado (Azure AD / Google Cloud Console).")),
            ("tenant", t("Tenant Microsoft"), t("Autenticação"), t("'common', o domínio (contoso.onmicrosoft.com) ou o ID do tenant.")),
            ("client_secret", t("Client Secret"), t("Autenticação"), t("O Google exige o Client Secret.")),
            ("refresh_token", t("Refresh token"), t("Autenticação"), t("Use F11 Obter token (Microsoft/Google) ou F12 Importar .txt.")),
            ("password", t("Senha / senha de app"), t("Autenticação"), t("Google: Senha de app (com verificação em 2 etapas). M365: SMTP AUTH habilitado.")),
            ("timeout", t("Timeout (seg)"), t("Opções"), t("Tempo máximo para falar com o servidor SMTP.")),
            ("enabled", t("Conta ativa"), t("Opções"), t("Contas pausadas não enviam.")),
            ("is_default", t("Conta padrão"), t("Opções"), t("Usada quando o remetente não casa com nenhuma conta.")),
        ]:
            field = next(f for f in ALL_FIELDS if f.key == key)
            field.label, field.section, field.hint = label, section, hint
        self.store = store
        self.field_hint_fallback = t("Tab muda de área · ↑↓ próximo campo · F7 Salvar · F8 Validar · F9 Enviar teste")
        self.spool_factory = spool_factory or default_spool
        self.smtp_probe = smtp_probe or default_smtp_probe
        self.validate_fn = validate_fn or validate_account
        self.ms_start = ms_start or microsoft_device_start
        self.ms_poll = ms_poll or microsoft_device_poll
        self.google_url = google_url or google_auth_url
        self.google_exchange = google_exchange or google_exchange_code
        self.import_fn = import_fn or load_oauth2_txt
        self.clock = clock

        ascii_only = os.environ.get("EMAIL_RELAY_TUI_ASCII") == "1" or "UTF" not in (
            locale.getpreferredencoding(False) or "").upper()
        self.sym = {
            "tl": "+" if ascii_only else "┌", "tr": "+" if ascii_only else "┐",
            "bl": "+" if ascii_only else "└", "br": "+" if ascii_only else "┘",
            "h": "-" if ascii_only else "─", "v": "|" if ascii_only else "│",
            "ok": "OK" if ascii_only else "✔", "err": "X" if ascii_only else "✖",
            "warn": "!" if ascii_only else "⚠", "dot": "o" if ascii_only else "●",
            "paused": "o" if ascii_only else "◐", "star": "*" if ascii_only else "★",
            "arrow": ">" if ascii_only else "▸", "bullet": "*" if ascii_only else "•",
            "spinner": "|/-\\" if ascii_only else "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",
        }

        self.tab = "accounts"
        self.focus = FOCUS_BODY
        self.part = "list"  # Contas: list|fields · Fila: groups|table
        self.field_idx = 0
        self.cursor = 0
        self.regions = []  # (y1, y2, x1, x2, kind, data) para o mouse
        self.log_lines = []
        self.status = t("Bem-vindo! F6 cria uma conta; 1 Início mostra a situação do relay.")
        self.status_kind = "info"  # info|ok|err|warn
        self.busy = False
        self.busy_label = ""
        self.busy_since = 0.0
        self.thread_result = None
        self.dialog = None
        self.prompt = None
        self.action_idx = 0
        self.queue_group = 0
        self.queue_search = ""
        self.history_search = ""
        self.accounts_search = ""
        self.table_idx = 0
        self.help_scroll = 0
        self.color = False
        self.screen = None
        self._smtp_cache = (0.0, None)
        self._data_cache = (0.0, None)

        self.sel = 0 if store.accounts else 0  # índice na lista (len(rows) = "+ Nova conta")
        self.editing = None
        self.editing_secret_error = ""
        self.editing_id = None
        self._snap = {}
        self._load_selection(self.sel)

    # ------------------------------------------------------------------
    # estado geral
    # ------------------------------------------------------------------
    def _log(self, line):
        line = _config_message(line)
        self.log_lines.append(f"{datetime.now().strftime('%H:%M:%S')}  {line}")
        self.log_lines = self.log_lines[-200:]

    def _set_status(self, text, kind="info"):
        self.status = str(text)
        self.status_kind = kind
        self._log(text)

    def _safe_call(self, fn, default=None):
        try:
            return fn()
        except Exception:  # permissão, arquivo sumiu, JSON quebrado ...
            return default

    def reload_store_if_needed(self):
        """Recarrega o config se mudou fora da tela (e nada está sendo editado)."""
        if self.dirty():
            return
        before = [a.get("id") for a in self.store.accounts]
        self._safe_call(self.store.reload_if_changed)
        after = [a.get("id") for a in self.store.accounts]
        if before != after:
            self.sel = min(self.sel, len(self.store.accounts))
            self._load_selection(self.sel, quiet=True)
            self._set_status(t("O config.json mudou fora desta tela; contas recarregadas."), "warn")

    # ------------------------------------------------------------------
    # contas
    # ------------------------------------------------------------------
    def account_rows(self):
        """[(kind, idx, label, sym_key, sym_text)] filtrado pela busca."""
        rows = []
        term = self.accounts_search.lower()
        for idx, stored in enumerate(self.store.accounts):
            plain, error = self.store.safe_decrypted(stored)
            label = stored.get("name") or stored.get("username") or t("(sem nome)")
            sym, state = ("warn", "segredo ilegível") if error else account_state(stored, plain)
            hay = " ".join([label, stored.get("username") or "", stored.get("provider") or "", state]).lower()
            if term and term not in hay:
                continue
            rows.append(("account", idx, label, sym, _ACCOUNT_STATE_LABELS.get(state, state)))
        return rows

    def _load_selection(self, sel, quiet=False):
        n = len(self.store.accounts)
        self.sel = max(0, min(sel, n))
        if self.sel < n:
            stored = self.store.accounts[self.sel]
            self.editing, self.editing_secret_error = self.store.safe_decrypted(stored)
            self.editing_id = stored.get("id")
        else:
            self.editing = new_account()
            self.editing_secret_error = ""
            self.editing["provider"] = "microsoft365"
            self.editing["auth_method"] = "oauth2"
            self._apply_provider_preset("custom")
            self.editing["is_default"] = not n
            self.editing_id = None
            if not quiet and n:
                self._set_status(t("Nova conta: preencha os campos e use F7 Salvar."))
        self._snap = snapshot(self.editing)
        self.field_idx = 0
        self.cursor = 0

    def dirty(self):
        return self.editing is not None and snapshot(self.editing) != self._snap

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

    def _reload_editing(self):
        self.editing = None
        self._load_selection(self.sel, quiet=True)

    def _guard(self, fn, what=None):
        """Executa fn; se houver alteração não salva, pergunta antes."""
        if not self.dirty():
            fn()
            return
        what = t("esta conta") if what is None else what

        def decide(result):
            if result == "save":
                self._do_save()
                if not self.dirty():
                    fn()
            elif result == "discard":
                self._reload_editing()
                fn()

        self._open_dialog(
            t("Alterações não salvas"),
            [t("Há mudanças em {what} que ainda não foram salvas.", what=what)],
            [(t("Salvar"), "save", "ok"), (t("Descartar"), "discard", "danger"), (t("Cancelar"), "cancel", "plain")],
            decide,
        )

    def _select_row(self, sel):
        def go():
            self.sel = sel
            self._load_selection(sel)

        self._guard(go)

    def _request_new(self):
        self.tab = "accounts"
        self._select_row(len(self.store.accounts))
        self.focus = FOCUS_BODY
        self.part = "fields"
        self._set_status(t("Nova conta: preencha os campos e use F7 Salvar."))

    def _do_save(self):
        acc = normalize_account(copy.deepcopy(self.editing))
        try:
            self.store.persist_account(acc)
        except Exception as exc:  # noqa: BLE001
            self._set_status(t('ERRO ao salvar: {error}', error=exc), "err")
            return
        ids = [a.get("id") for a in self.store.accounts]
        self.sel = ids.index(acc.get("id")) if acc.get("id") in ids else max(0, len(ids) - 1)
        self.editing = None
        self._load_selection(self.sel, quiet=True)
        problems = account_problems(acc)
        if problems:
            self._set_status(t("Conta salva, mas falta preencher: {problems}",
                               problems=" ".join(_problem_text(p) for p in problems)), "warn")
        else:
            self._set_status(t("Conta salva com os segredos criptografados."), "ok")

    def _request_delete(self):
        acc_id = self.editing_id
        if not acc_id or self.store.get(acc_id) is None:
            self._set_status(t("Esta conta ainda não foi salva; nada a excluir."), "err")
            return
        label = self.editing.get("name") or self.editing.get("username") or t("esta conta")

        def really(result):
            if result != "yes":
                return
            self.store.delete_account(acc_id)
            self.editing = None
            self._load_selection(max(0, self.sel - 1), quiet=True)
            self._set_status(t('Conta excluída: {label}.', label=label), "ok")

        self._open_dialog(t("Excluir conta"),
                          [t('Excluir "{label}"?', label=label), t("Mensagens já na fila continuam sendo entregues.")],
                          [(t("Excluir"), "yes", "danger"), (t("Cancelar"), "cancel", "plain")], really)

    def _start_thread(self, target, kind, label):
        if self.busy:
            self._set_status(t("Aguarde a operação em andamento terminar."), "err")
            return False
        self.busy = True
        self.busy_label = label
        self.busy_since = self.clock()
        self.thread_result = None

        def runner():
            try:
                target()
            except Exception as exc:  # noqa: BLE001 - surpresa não derruba a tela
                self.thread_result = {"kind": kind, "ok": False,
                                      "lines": [t("ERRO: {error_type}: {error}",
                                                  error_type=type(exc).__name__, error=exc)]}
            finally:
                self.busy = False

        threading.Thread(target=runner, daemon=True).start()
        return True

    def _do_validate(self, send_test):
        acc = normalize_account(copy.deepcopy(self.editing))
        if not acc.get("host"):
            self._set_status(t("Preencha o Servidor SMTP antes de validar."), "err")
            self._jump_field("host")
            return
        recipient = None
        if send_test:
            recipient = account_from(acc)
            if "@" not in recipient:
                self._set_status(t("Para 'Enviar teste', defina o E-mail da caixa ou o Remetente."), "err")
                self._jump_field("username")
                return
        acc_id = acc.get("id")
        label = t("Enviando teste…") if send_test else t("Validando (conectando no provedor)…")

        def work():
            ok, lines = self.validate_fn(
                acc, test_recipient=recipient,
                on_token_refreshed=lambda tok: self.store.update_refresh_token(acc_id, tok) if acc_id else None,
            )
            self.thread_result = {"kind": "validate", "ok": ok, "lines": lines, "test": send_test}

        self._start_thread(work, "validate", label)

    def _do_oauth(self):
        acc = normalize_account(copy.deepcopy(self.editing))
        provider = acc.get("provider")
        if not _is_oauth(acc):
            self._set_status(t("Defina Autenticação = OAuth2 antes de obter o token."), "err")
            self._jump_field("auth_method")
            return
        if acc.get("id"):
            self._set_status(t("Salve a conta (F7) antes de obter o token, para o token ficar guardado."), "warn")
        client_id = acc.get("client_id")
        if not client_id:
            self._set_status(t("Preencha o Client ID antes de obter o token."), "err")
            self._jump_field("client_id")
            return
        tenant = acc.get("tenant") or "common"
        if provider == "microsoft365":
            try:
                info = self.ms_start(client_id, tenant=tenant)
            except Exception as exc:  # noqa: BLE001
                self._set_status(t('ERRO ao iniciar o fluxo Microsoft: {error}', error=exc), "err")
                return
            url = info.get("verification_uri") or "https://microsoft.com/devicelogin"
            code = info.get("user_code") or "?"
            device_code = info.get("device_code")
            interval = int(info.get("interval") or 5)
            expires = int(info.get("expires_in") or 900)

            def work():
                def on_wait(seconds):
                    self._log(t('Aguardando autorização no navegador… (nova tentativa em {seconds}s)', seconds=seconds))

                resp = self.ms_poll(client_id, device_code, tenant=tenant, interval=interval,
                                    timeout_s=min(expires, 900), on_wait=on_wait)
                self.thread_result = {"kind": "oauth", "ok": True,
                                      "lines": [t("Autorização Microsoft concluída.")],
                                      "refresh_token": resp.get("refresh_token", "")}

            if self._start_thread(work, "oauth", t('Aguardando autorização na web… código {code}', code=code)):
                self._open_dialog(
                    t("Microsoft 365 — autorizar"),
                    [t("1. Abra no navegador:"), t('   {url}', url=url),
                     t("2. Digite o código:"), t('   {code}', code=code),
                     "", t("A tela conclui sozinha quando você autorizar.")],
                    [(t("Continuar esperando"), "ok", "ok")],
                    lambda _r: None, allow_escape=False,
                )
        elif provider == "google":
            url = self.google_url(client_id, GOOGLE_REDIRECT)

            def got(text):
                from urllib.parse import parse_qs, urlparse

                code = parse_qs(urlparse(text).query).get("code", [text])[0]
                self._finish_google_code(acc, code)

            self._open_prompt(t("Cole a URL completa de redirecionamento (ou só o código)"),
                              "", got, pre_lines=[t("Google — autorizar"),
                                                  t("1. Abra no navegador:"), url,
                                                  t("2. Autorize; o navegador abre localhost (página vazia é normal)."),
                                                  t("3. Copie o endereço inteiro da barra e cole aqui (Enter).")])
        else:
            self._set_status(t("Obtenção automática de token vale para Microsoft 365 e Google. "
                               "Para provedor personalizado, cole o Refresh token no campo."), "err")

    def _finish_google_code(self, acc, code):
        client_id = acc.get("client_id") or ""
        client_secret = acc.get("client_secret") or ""
        if not client_secret:
            self._set_status(t("O Google exige o Client Secret para trocar o código por token."), "err")
            self._jump_field("client_secret")
            return

        def work():
            resp = self.google_exchange(client_id, client_secret, code, GOOGLE_REDIRECT)
            token = resp.get("refresh_token") or ""
            if not token:
                self.thread_result = {"kind": "oauth", "ok": False,
                                      "lines": [t("O Google não devolveu refresh_token. Revogue o acesso em "
                                                  "myaccount.google.com/permissions e tente de novo.")]}
                return
            self.thread_result = {"kind": "oauth", "ok": True,
                                  "lines": [t("Autorização Google concluída.")], "refresh_token": token}

        self._start_thread(work, "oauth", t("Trocando o código pelo refresh token…"))

    def _do_import_prompt(self):
        self._open_prompt(t("Caminho do arquivo .txt OAuth2"),
                          "", self._finish_import_path,
                          pre_lines=[t("Importar conta OAuth2 de um arquivo .txt"),
                                     t("Modelo: python3 main.py oauth2-template")])

    def _finish_import_path(self, path_text):
        try:
            acc = self.import_fn(path_text)
        except (ValueError, FileNotFoundError, OSError) as exc:
            self._set_status(t('ERRO ao ler o .txt: {error}', error=exc), "err")
            return
        for idx, stored in enumerate(self.store.accounts):
            if (stored.get("provider") == acc.get("provider")
                    and (stored.get("username") or "").strip().lower() == (acc.get("username") or "").strip().lower()):
                acc["id"] = stored.get("id")
                if not (acc.get("name") or "").strip():
                    acc["name"] = stored.get("name") or ""
                self.sel = idx
                break
        else:
            self.sel = len(self.store.accounts)
        try:
            self.store.persist_account(acc)
        except Exception as exc:  # noqa: BLE001
            self._set_status(t('ERRO ao salvar a conta importada: {error}', error=exc), "err")
            return
        self.editing = None
        self._load_selection(self.sel, quiet=True)
        self._set_status(t("Conta importada: {account} [{provider}]. "
                           "Apague o .txt depois de validar.",
                           account=acc.get('name') or acc.get('username'),
                           provider=_provider_label(acc.get('provider'))), "ok")

    def _poll_thread_result(self):
        result = self.thread_result
        if not result:
            return
        self.thread_result = None
        for line in result.get("lines", []):
            self._log(line)
        if self.dialog and self.dialog.get("title", "").startswith("Microsoft 365"):
            self.dialog = None
        if result.get("refresh_token"):
            self.editing["refresh_token"] = result["refresh_token"]
            self._set_status(t("Refresh token obtido e preenchido. Use F7 Salvar para gravar."), "ok")
        elif result.get("kind") == "validate":
            if result.get("ok"):
                self._set_status(t("Validação OK: conexão e login funcionaram.") if not result.get("test")
                                 else t("Teste enviado! Confira a caixa de destino."), "ok")
            else:
                self._set_status(t("Validação falhou. Veja o motivo na aba Fila/Atividade ou na lista acima."), "err")
        elif not result.get("ok"):
            self._set_status(t("Operação falhou."), "err")

    # ------------------------------------------------------------------
    # fila / histórico
    # ------------------------------------------------------------------
    def _spool(self):
        return self._safe_call(lambda: self.spool_factory(self.store))

    def queue_data(self):
        """(grupo_sub, [(meta)]) filtrados pela busca; cache curto para o desenho."""
        ts, cached = self._data_cache
        now = self.clock()
        if cached and now - ts < 1.0:
            return cached
        sub = QUEUE_GROUPS[self.queue_group][0]
        sp = self._spool()
        items = self._safe_call(lambda: sp.items(sub), []) if sp is not None else []
        if self.queue_group == 1:  # Aguardando: mais novos primeiro
            items = items[::-1]
        term = self.queue_search.lower()
        if term:
            items = [m for m in items
                     if term in f"{' '.join(m.get('rcpts', []))} {m.get('subject', '')} {m.get('last_error', '')}".lower()]
        counts = {}
        for sub_key, _label in QUEUE_GROUPS:
            counts[sub_key] = len(self._safe_call(lambda s=sub_key: sp.items(s), []) or []) if sp is not None else 0
        self._data_cache = (now, (sub, items, counts))
        return self._data_cache[1]

    def history_items(self):
        sp = self._spool()
        items = self._safe_call(lambda: sp.history(), []) if sp is not None else []
        term = self.history_search.lower()
        if term:
            items = [h for h in items if term in f"{' '.join(h.get('to', []))} {h.get('subject', '')} {h.get('account', '')}".lower()]
        return items

    def _selected_message(self):
        _sub, items, _counts = self.queue_data()
        if items:
            self.table_idx = max(0, min(self.table_idx, len(items) - 1))
            return items[self.table_idx]
        return None

    def _do_flush(self):
        sp = self._spool()
        if sp is None:
            self._set_status(t("Sem acesso à fila (permissão do spool)."), "err")
            return
        n = self._safe_call(sp.flush_due)
        self._invalidate()
        self._set_status(t('{n} mensagem(ns) liberada(s). O worker entrega em instantes.', n=n or 0), "ok")

    def _do_retry(self):
        meta = self._selected_message()
        sp = self._spool()
        if not meta or sp is None:
            self._set_status(t("Selecione uma mensagem com falha ou aguardando."), "err")
            return
        ok = self._safe_call(lambda: sp.retry_now(meta["id"]))
        self._invalidate()
        if ok:
            self._set_status(t("Mensagem reenfileirada: o envio tenta de novo agora."), "ok")
        else:
            self._set_status(t("A mensagem já saiu desta pasta."), "warn")

    def _request_delete_msg(self):
        meta = self._selected_message()
        sp = self._spool()
        if not meta or sp is None:
            self._set_status(t("Selecione uma mensagem para apagar."), "err")
            return
        sub = QUEUE_GROUPS[self.queue_group][0]
        to = ", ".join(meta.get("rcpts", []))

        def really(result):
            if result != "yes":
                return
            self._safe_call(lambda: sp.discard(meta["id"], sub))
            self._invalidate()
            self._set_status(t('Mensagem para {to} apagada (não será entregue).', to=to), "ok")

        self._open_dialog(t("Apagar mensagem"), [t('Para: {to}', to=to), t("Assunto: {subject}", subject=meta.get("subject") or t("(sem assunto)")),
                                              t("Ela não será entregue.")],
                          [(t("Apagar"), "yes", "danger"), (t("Cancelar"), "cancel", "plain")], really)

    def _request_purge(self):
        def decide(result):
            sp = self._spool()
            if sp is None or result not in ("dead", "all"):
                return
            which = ("dead",) if result == "dead" else ("new", "dead")
            removed = self._safe_call(lambda: sp.purge(which)) or 0
            self._invalidate()
            self._set_status(t('Fila limpa: {removed} mensagem(ns) apagada(s).', removed=removed), "ok")

        self._open_dialog(t("Limpar fila"), [t("Escolha o que apagar. As mensagens não serão entregues.")],
                          [(t("Só as com falha"), "dead", "danger"),
                           (t("Falhas e pendentes"), "all", "danger"),
                           (t("Cancelar"), "cancel", "plain")], decide)

    def _invalidate(self):
        self._data_cache = (0.0, None)
        self._smtp_cache = (0.0, None)

    # ------------------------------------------------------------------
    # dados do painel
    # ------------------------------------------------------------------
    def smtp_status(self):
        ts, val = self._smtp_cache
        now = self.clock()
        if val is None or now - ts > 3.0:
            val = bool(self._safe_call(lambda: self.smtp_probe(self.store), False))
            self._smtp_cache = (now, val)
        return val

    def dashboard(self):
        _sub, _items, counts = self.queue_data()
        history = self._safe_call(lambda: self._spool().history(), []) or []
        accounts = self.store.accounts
        active = []
        for a in accounts:
            plain, error = self.store.safe_decrypted(a)
            if not error and a.get("enabled", True) and not account_problems(plain):
                active.append(a)
        now = self.clock()
        day = [h for h in history if now - float(h.get("when", 0) or 0) < 86400]
        return {
            "waiting": counts.get("new", 0), "cur": counts.get("cur", 0), "dead": counts.get("dead", 0),
            "sent24": len(day), "ready": len(active), "total": len(accounts),
            "smtp": self.smtp_status(), "last": history[0] if history else None,
            "error": next((m.get("last_error") for m in self.queue_data()[1] if m.get("last_error")), ""),
        }

    # ------------------------------------------------------------------
    # ações por aba
    # ------------------------------------------------------------------
    def actions(self):
        """[(tecla, rótulo, fn, habilitada, perigo)] da aba atual."""
        busy = self.busy
        if self.tab == "accounts":
            return [
                ("F7", t("Salvar"), self._do_save, not busy, False),
                ("F8", t("Validar"), lambda: self._do_validate(False), not busy, False),
                ("F9", t("Enviar teste"), lambda: self._do_validate(True), not busy, False),
                ("F6", t("Nova conta"), self._request_new, not busy, False),
                ("F11", t("Obter token"), self._do_oauth, not busy, False),
                ("F12", t("Importar .txt"), self._do_import_prompt, not busy, False),
                ("F10", t("Excluir"), self._request_delete, not busy, True),
            ]
        if self.tab == "queue":
            return [
                ("F6", t("Enviar pendentes agora"), self._do_flush, True, False),
                ("F7", t("Tentar de novo"), self._do_retry, True, False),
                ("F8", t("Apagar mensagem"), self._request_delete_msg, True, True),
                ("F9", t("Limpar fila"), self._request_purge, True, True),
            ]
        if self.tab == "home":
            return [
                ("F6", t("Nova conta"), self._request_new, True, False),
                ("F9", t("Enviar pendentes agora"), self._do_flush, True, False),
                ("2", t("Ir para Contas"), lambda: self.switch_tab("accounts"), True, False),
            ]
        return [("F7", t("Atualizar"), self._invalidate, True, False)]

    ACTION_KEYS = {
        curses.KEY_F6: "F6", curses.KEY_F7: "F7", curses.KEY_F8: "F8",
        curses.KEY_F9: "F9", curses.KEY_F10: "F10", curses.KEY_F11: "F11", curses.KEY_F12: "F12",
    }

    def _run_action(self, idx):
        acts = self.actions()
        if not acts:
            return
        idx = max(0, min(idx, len(acts) - 1))
        _k, _label, fn, enabled, _danger = acts[idx]
        if not enabled:
            self._set_status(t("Aguarde a operação em andamento terminar."), "warn")
            return
        fn()

    def _run_action_key(self, key_name):
        for idx, (k, _l, _fn, _e, _d) in enumerate(self.actions()):
            if k == key_name:
                self.action_idx = idx
                self._run_action(idx)
                return True
        return False

    def switch_tab(self, tab):
        if tab == self.tab:
            return
        old = self.tab
        self.tab = tab
        self.action_idx = 0
        self.table_idx = 0
        if self.focus == FOCUS_ACTIONS:
            self.focus = FOCUS_BODY
        if tab == "accounts":
            self.part = "list"
        elif tab == "queue":
            self.part = "groups"
        else:
            self.part = "table"
        self._invalidate()
        if old == "accounts" and tab != "accounts" and self.dirty():
            pass  # o aviso aparece ao voltar; nada é perdido

    def switch_tab_guarded(self, tab):
        if tab == self.tab:
            return
        self._guard(lambda: self.switch_tab(tab))

    # ------------------------------------------------------------------
    # diálogos e entrada
    # ------------------------------------------------------------------
    def _open_dialog(self, title, lines, buttons, on_result, allow_escape=True):
        self.dialog = {"title": title, "lines": list(lines), "buttons": buttons,
                       "idx": 0, "on_result": on_result, "allow_escape": allow_escape}

    def _open_prompt(self, label, buffer, on_submit, secret=False, pre_lines=None):
        self.prompt = {"label": label, "buf": buffer, "on_submit": on_submit,
                       "secret": secret, "pre": list(pre_lines or [])}

    def _handle_dialog(self, key):
        d = self.dialog
        btns = d["buttons"]
        if key in (curses.KEY_LEFT, curses.KEY_UP, 9, curses.KEY_BTAB):
            d["idx"] = (d["idx"] - 1) % len(btns)
            return
        if key in (curses.KEY_RIGHT, curses.KEY_DOWN):
            d["idx"] = (d["idx"] + 1) % len(btns)
            return
        result = None
        if key in (10, 13, curses.KEY_ENTER, ord(" ")):
            result = btns[d["idx"]][1]
        elif key in (ord("s"), ord("S")) and any(b[1] == "save" for b in btns):
            result = "save"
        elif key in (ord("y"), ord("Y")) and any(b[1] == "yes" for b in btns):
            result = "yes"
        elif key == 27 or key in (ord("n"), ord("N")):
            if key == 27 and not d["allow_escape"]:
                return
            result = "cancel"
        elif key == curses.KEY_MOUSE:
            self._handle_mouse()
            return
        if result is None:
            return
        callback = d["on_result"]
        self.dialog = None
        callback(result)

    def _handle_prompt(self, key):
        p = self.prompt
        if key in (10, 13, curses.KEY_ENTER):
            self.prompt = None
            text = p["buf"].strip()
            if text:
                p["on_submit"](text)
            return
        if key == 27:
            self.prompt = None
            self._set_status(t("Entrada cancelada."))
            return
        if key in (curses.KEY_BACKSPACE, 127, 8):
            p["buf"] = p["buf"][:-1]
        elif 32 <= key < 0x110000:
            p["buf"] += chr(key)
        return

    def _jump_field(self, key):
        fields = visible_fields(self.editing)
        for idx, f in enumerate(fields):
            if f.key == key:
                self.field_idx = idx
                self.cursor = 0
                self.part = "fields"
                self.focus = FOCUS_BODY
                return True
        return False

    # --- edição de campo
    def _field(self):
        fields = visible_fields(self.editing)
        if not fields:
            return None
        self.field_idx = min(self.field_idx, len(fields) - 1)
        return fields[self.field_idx]

    def _move_field(self, delta):
        fields = visible_fields(self.editing)
        self.field_idx = (self.field_idx + delta) % len(fields)
        f = fields[self.field_idx]
        self.cursor = len(str(self.editing.get(f.key) or "")) if f.kind in ("text", "int", "secret") else 0

    def _adjust_choice(self, step):
        f = self._field()
        if f is None:
            return
        if f.kind == "choice":
            order = {"provider": PROVIDER_ORDER, "security": SECURITY_ORDER, "auth_method": AUTH_ORDER}[f.key]
            old = self.editing.get(f.key)
            self.editing[f.key] = cycle(order, old, step)
            if f.key == "provider":
                self._apply_provider_preset(old)
                self._set_status(t("Provedor: {provider} — servidor, porta e segurança ajustados (se não foram editados).",
                                 provider=_provider_label(self.editing[f.key])))
            elif f.key == "auth_method":
                self.field_idx = min(self.field_idx, len(visible_fields(self.editing)) - 1)
        elif f.kind == "bool":
            self.editing[f.key] = not bool(self.editing.get(f.key))

    def _type_char(self, ch):
        f = self._field()
        if f is None or f.kind not in ("text", "int", "secret"):
            return
        if f.kind == "int" and not ch.isdigit():
            return
        text = str(self.editing.get(f.key) or "")
        text = text[: self.cursor] + ch + text[self.cursor:]
        self.editing[f.key] = int(text) if f.kind == "int" and text.isdigit() else text
        self.cursor += 1

    def _backspace(self):
        f = self._field()
        if f is None or f.kind not in ("text", "int", "secret") or self.cursor <= 0:
            return
        text = str(self.editing.get(f.key) or "")
        text = text[: self.cursor - 1] + text[self.cursor:]
        self.cursor -= 1
        self.editing[f.key] = int(text) if f.kind == "int" and text.isdigit() else text

    def _delete_char(self):
        f = self._field()
        if f is None or f.kind not in ("text", "int", "secret"):
            return
        text = str(self.editing.get(f.key) or "")
        if self.cursor >= len(text):
            return
        text = text[: self.cursor] + text[self.cursor + 1:]
        self.editing[f.key] = int(text) if f.kind == "int" and text.isdigit() else text

    # ------------------------------------------------------------------
    # desenho
    # ------------------------------------------------------------------
    def attr(self, name):
        """Atributos por papel: header, accent, border, ok, err, warn, muted, focus, button."""
        bold = curses.A_BOLD
        if not self.color:
            return {"header": curses.A_REVERSE | bold, "accent": bold, "border": 0, "ok": 0,
                    "err": bold, "warn": bold, "muted": curses.A_DIM if hasattr(curses, "A_DIM") else 0,
                    "focus": curses.A_REVERSE, "tab_on": curses.A_REVERSE | bold,
                    "button": 0, "button_focus": curses.A_REVERSE, "danger": bold}[name]
        pair = {"header": 8, "accent": 1, "border": 2, "ok": 4, "err": 5, "warn": 6,
                "muted": 7, "focus": 3, "tab_on": 1, "button": 0, "button_focus": 3, "danger": 5}[name]
        extra = bold if name in ("header", "accent", "err", "danger", "tab_on") else 0
        if name == "tab_on":
            extra |= curses.A_UNDERLINE
        return curses.color_pair(pair) | extra

    def _put(self, y, x, text, attr=0, maxw=None):
        if self.screen is None:
            return
        h, w = self.screen.getmaxyx()
        if y < 0 or y >= h or x < 0 or x >= w:
            return
        limit = (w - x - 1) if maxw is None else min(maxw, w - x - 1)
        if limit <= 0:
            return
        text = str(text).replace("\t", " ")
        try:
            self.screen.addnstr(y, x, text, limit, attr)
        except curses.error:
            pass

    def _fill(self, y, x, width, attr=0):
        self._put(y, x, " " * max(0, width), attr)

    def _box(self, y, x, h, w, title="", attr=None):
        """Moldura simples; title é desenhado no topo."""
        if h < 2 or w < 4:
            return
        s = self.sym
        attr = self.attr("border") if attr is None else attr
        self._put(y, x, s["tl"] + s["h"] * (w - 2) + s["tr"], attr)
        for row in range(y + 1, y + h - 1):
            self._put(row, x, s["v"], attr)
            self._put(row, x + w - 1, s["v"], attr)
        self._put(y + h - 1, x, s["bl"] + s["h"] * (w - 2) + s["br"], attr)
        if title:
            self._put(y, x + 2, f" {title} ", self.attr("accent"))

    def _button(self, y, x, label, focused, enabled=True, danger=False, kind="button"):
        text = f" {label} "
        if not enabled:
            attr = self.attr("muted")
        elif focused:
            attr = self.attr("button_focus")
        elif danger:
            attr = self.attr("danger")
        else:
            attr = self.attr("button")
        self._put(y, x, text, attr)
        self.regions.append((y, y, x, x + len(text) - 1, kind, label))
        return x + len(text)

    def draw(self, screen):
        self.screen = screen
        self.regions = []
        h, w = screen.getmaxyx()
        try:
            # erase() marca linhas em branco; o ncurses envia só a diferença
            # (clear() mandaria um "limpar tela" a cada quadro: pisca e pesa).
            screen.erase()
        except (curses.error, AttributeError):
            pass
        if h < MIN_H or w < MIN_W:
            self._put(max(0, h // 2), max(0, (w - 44) // 2),
                      t('Aumente o terminal (mínimo {MIN_W}x{MIN_H}).', MIN_W=MIN_W, MIN_H=MIN_H), self.attr("err"))
            self._refresh()
            return
        self._draw_header(h, w)
        self._draw_tabs(h, w)
        body_top, body_bottom = 2, h - 4  # linhas 2..h-4
        if self.tab == "home":
            self._draw_home(body_top, body_bottom, w)
        elif self.tab == "accounts":
            self._draw_accounts(body_top, body_bottom, w)
        elif self.tab == "queue":
            self._draw_queue(body_top, body_bottom, w)
        elif self.tab == "history":
            self._draw_history(body_top, body_bottom, w)
        else:
            self._draw_help(body_top, body_bottom, w)
        self._draw_status(h, w)
        self._draw_actions(h, w)
        self._draw_keys(h, w)
        if self.prompt:
            self._draw_prompt(h, w)
        if self.dialog:
            self._draw_dialog(h, w)
        self._place_cursor(h, w)
        self._refresh()

    def _refresh(self):
        try:
            self.screen.refresh()
        except curses.error:
            pass

    def _draw_header(self, h, w):
        title = t(' ✉ Email Relay {APP_VERSION} · Tela de configuração ', APP_VERSION=APP_VERSION)
        self._fill(0, 0, w, self.attr("header"))
        self._put(0, 0, title, self.attr("header"))
        d = self.store.data
        host = d.get("listen_host", "0.0.0.0")
        port = d.get("listen_port", 25)
        smtp = t("ativo") if self.smtp_status() else t("parado")
        right = t(' SMTP {smtp} em {host}:{port} ', smtp=smtp, host=host, port=port)
        self._put(0, max(len(title), w - len(right) - 1), right, self.attr("header"))

    def _draw_tabs(self, h, w):
        x = 0
        self._fill(1, 0, w)
        for idx, (key, label) in enumerate(TABS, start=1):
            text = f" {idx} {label} "
            active = key == self.tab
            if active and self.focus == FOCUS_TABS:
                attr = self.attr("button_focus")
            elif active:
                attr = self.attr("tab_on")
            else:
                attr = self.attr("muted")
            self._put(1, x, text, attr)
            self.regions.append((1, 1, x, x + len(text) - 1, "tab", key))
            x += len(text) + 1
        if self.tab == "accounts" and self.dirty():
            self._put(1, x + 1, t("{symbol} não salvo", symbol=self.sym["bullet"]), self.attr("warn"))

    # --- Início
    def _draw_home(self, y0, y1, w):
        s = self.sym
        dash = self.dashboard()
        y = y0
        if not dash["smtp"]:
            host = self.store.data.get("listen_host", "0.0.0.0")
            port = self.store.data.get("listen_port", 25)
            msg = t(" {symbol} O serviço SMTP não responde em {host}:{port}. No servidor: sudo systemctl start email-relay", symbol=s["warn"], host=host, port=port)
            attr = self.attr("warn")
        elif not dash["ready"]:
            msg = t(" {symbol} Nenhuma conta pronta para enviar. Pressione F6 para criar uma.", symbol=s["warn"])
            attr = self.attr("warn")
        elif dash["dead"]:
            msg = t(" {symbol} {n} mensagem(ns) com falha precisam de atenção (aba 3 Fila).", symbol=s["warn"], n=dash["dead"])
            attr = self.attr("warn")
        else:
            msg = t(" {symbol} Tudo certo: o relay está pronto para enviar.", symbol=s["ok"])
            attr = self.attr("ok")
        self._fill(y, 0, w, attr)
        self._put(y, 0, msg[: w - 1], attr)
        y += 2

        kpis = [(t("Enviadas em 24 h"), str(dash["sent24"]), None),
                (t("Aguardando"), str(dash["waiting"]), None),
                (t("Com falha"), str(dash["dead"]), "err" if dash["dead"] else None),
                (t("Contas prontas"), t("{ready} de {total}", ready=dash["ready"], total=dash["total"]),
                 "warn" if dash["total"] and not dash["ready"] else None)]
        gap = 2
        bw = max(14, (w - 1 - gap * 3) // 4)
        for i, (label, value, tone) in enumerate(kpis):
            x = 1 + i * (bw + gap)
            self._box(y, x, 3, bw)
            self._put(y + 1, x + 1, str(value).center(bw - 2), self.attr(tone or "accent"))
            self._put(y + 3, x + 1, short(label, bw), self.attr("muted"))
        y += 5

        if dash["last"]:
            last = dash["last"]
            self._put(y, 1, t("Último envio: {when} · para {to} · via {account}",
                              when=fmt_when(last.get("when")), to=short(", ".join(last.get("to", [])), 40),
                              account=short(last.get("account"), 30)))
            y += 1
        else:
            self._put(y, 1, t("Nenhum envio registrado ainda."), self.attr("muted"))
            y += 1
        if dash["error"]:
            self._put(y, 1, t("Erro mais recente: {error}", error=short(dash["error"], w - 20)), self.attr("err"))
            y += 1
        y += 1

        ips = self._safe_call(local_ipv4_addresses, []) or []
        port = self.store.data.get("listen_port", 25)
        cfg = [t("Servidor: {server}", server=f"127.0.0.1{t(' ou {ip}', ip=ips[0]) if ips else ''}"),
               t("Porta: {port}", port=port),
               t("Usuário e senha: deixe em branco"),
               t("TLS: desativado")]
        box_h = 2 + len(cfg)
        if y + box_h + 4 <= y1:
            self._box(y, 1, box_h, min(w - 2, 60), t("Configure suas aplicações assim"))
            for i, line in enumerate(cfg):
                self._put(y + 1 + i, 3, line)
            y += box_h + 1

        log_h = y1 - y + 1
        if log_h >= 4:
            self._box(y, 1, log_h, w - 2, t("Atividade"))
            lines = self.log_lines[-(log_h - 2):] if self.log_lines else [t("(nada ainda)")]
            for i, line in enumerate(lines):
                self._put(y + 1 + i, 3, short(line, w - 5), self.attr("muted") if i < len(lines) - 1 else 0)

    # --- Contas
    def _draw_accounts(self, y0, y1, w):
        s = self.sym
        rows = self.account_rows()
        total = len(self.store.accounts)
        list_w = max(24, min(34, w // 3))
        on_list = self.focus == FOCUS_BODY and self.part == "list"
        title = t("CONTAS ({found} de {total})", found=len(rows), total=total) if self.accounts_search else t("CONTAS ({total})", total=total)
        self._put(y0, 1, title, self.attr("accent") if on_list else self.attr("muted"))
        y = y0 + 1
        if self.accounts_search:
            self._put(y, 1, short(t("/ {search}", search=self.accounts_search), list_w - 2), self.attr("warn"))
            y += 1
        entries = [(r[0], r[1], f"{s['dot']} {(s['star'] + ' ') if self.store.accounts[r[1]].get('is_default') else '  '}{r[2]}", r[3])
                   for r in rows]
        entries.append(("new", None, t(" + Nova conta"), None))
        max_rows = max(1, (y1 - y) + 1)
        start = 0
        if self.sel >= max_rows:
            start = self.sel - max_rows + 1
        for pos, (kind, acc_idx, text, sym) in enumerate(entries[start:start + max_rows]):
            ridx = start + pos
            selected = ridx == self.sel
            if kind == "new":
                attr = self.attr("focus") if selected and on_list else self.attr("accent")
            else:
                attr = self.attr("focus") if selected and on_list else 0
            line = short(text, list_w - 1).ljust(list_w - 1)
            self._put(y + pos, 1, line, attr)
            if kind != "new" and not attr:
                self._put(y + pos, 1, s["dot"], {"ok": self.attr("ok"), "paused": self.attr("warn"),
                                                 "warn": self.attr("err")}[sym])
            self.regions.append((y + pos, y + pos, 1, list_w, "account", "new" if kind == "new" else ridx))
        self._draw_form(y0, y1, list_w + 2, w)

    def _draw_form(self, y0, y1, fx, w):
        s = self.sym
        acc = self.editing
        if acc is None:
            return
        label = acc.get("name") or acc.get("username") or t("(conta nova)")
        stored = self.store.get(self.editing_id) if self.editing_id else None
        state = "segredo ilegível" if self.editing_secret_error else (
            account_state(stored, acc)[1] if stored is not None else "não salva")
        head = t("Conta: {account}", account=short(label, 28))
        on_fields = self.focus == FOCUS_BODY and self.part == "fields"
        self._put(y0, fx, head, self.attr("accent") if on_fields else 0)
        if self.dirty():
            self._put(y0, fx + len(head) + 1, t("{symbol} não salvo", symbol=s["bullet"]), self.attr("warn"))
        provider = _provider_label(acc.get("provider")) if acc.get("provider") in _PROVIDER_LABELS else "?"
        auth = _AUTH_LABELS.get(acc.get("auth_method"), "?")
        info = t("{provider} · {auth} · {state}", provider=provider, auth=auth,
                 state=_ACCOUNT_STATE_LABELS.get(state, state))
        self._put(y0 + 1, fx, short(info, w - fx - 2), self.attr("muted"))

        problems = account_problems(normalize_account(acc))
        if self.editing_secret_error:
            self._put(y0 + 2, fx, short(t("{symbol} Segredo ilegível: digite a senha/token de novo e salve (F7).",
                                         symbol=s["warn"]), w - fx - 2), self.attr("err"))
        elif problems:
            self._put(y0 + 2, fx, short(t("{symbol} Falta preencher: {problems}", symbol=s["warn"],
                                         problems=" ".join(_problem_text(p) for p in problems)), w - fx - 2),
                      self.attr("warn"))
        else:
            self._put(y0 + 2, fx, t("{symbol} Configuração completa.", symbol=s["ok"]), self.attr("ok"))

        fields = visible_fields(acc)
        self.field_idx = min(self.field_idx, len(fields) - 1)
        lines = []
        current = None
        for idx, f in enumerate(fields):
            if f.section != current:
                current = f.section
                lines.append(("section", f.section))
            lines.append(("field", idx))
        y = y0 + 4
        area = max(1, (y1 - 1) - y + 1)  # última linha fica para a dica do campo
        focus_line = next(i for i, (k, v) in enumerate(lines) if k == "field" and v == self.field_idx)
        start = max(0, focus_line - area + 1) if focus_line >= area else 0
        label_w = 26
        value_x = fx + 4 + label_w
        for row, (kind, val) in enumerate(lines[start:start + area]):
            yy = y + row
            if kind == "section":
                self._put(yy, fx, t("{arrow} {section}", arrow=s["arrow"], section=_SECTION_LABELS.get(val, val).upper()), self.attr("accent"))
                continue
            f = fields[val]
            is_focus = on_fields and val == self.field_idx
            value = self._field_value(f)
            if f.kind == "bool":
                bool_state = t("sim") if value else t("não")
                value = f"[{'x' if value else ' '}] {bool_state}"
            elif f.kind == "choice":
                value = f"< {value} >"
            attr = self.attr("focus") if is_focus else 0
            if is_focus:
                self._fill(yy, fx, w - fx - 1, attr)
            marker = s["arrow"] if is_focus else " "
            self._put(yy, fx + 1, f"{marker} {f.label:<{label_w}}", attr)
            self._put(yy, value_x, short(value, w - value_x - 2), attr)
            self.regions.append((yy, yy, fx, w - 1, "field", val))
        f = fields[self.field_idx]
        hint = (f.hint or self.field_hint_fallback) if on_fields else self.field_hint_fallback
        self._put(y1, fx, short(t("i {hint}", hint=hint), w - fx - 1), self.attr("muted"))
        if f.kind in ("text", "int", "secret"):
            self._form_cursor_x = value_x + min(self.cursor, len(str(acc.get(f.key) or "")))
            self._form_cursor_y = y + focus_line - start
        else:
            self._form_cursor_x = None

    def _field_value(self, f):
        val = self.editing.get(f.key)
        if f.kind == "bool":
            return bool(val)
        if f.kind == "secret":
            text = str(val or "")
            return t("(vazio)") if not text else t("•••••• ({n} caracteres)", n=len(text))
        if f.kind == "choice":
            if f.key == "provider":
                return _provider_label(val)
            labels = _SECURITY_LABELS if f.key == "security" else _AUTH_LABELS
            return labels.get(val, str(val))
        if f.key == "from_address" and not val:
            return t("(vazio = e-mail da caixa)")
        if val is None:
            return ""
        return str(val)

    # --- Fila
    def _draw_queue(self, y0, y1, w):
        s = self.sym
        sub, items, counts = self.queue_data()
        x = 1
        for i, (key, label) in enumerate(QUEUE_GROUPS):
            text = f" {label} ({counts.get(key, 0)}) "
            focused = i == self.queue_group and self.part == "groups" and self.focus == FOCUS_BODY
            attr = self.attr("button_focus") if focused else (
                self.attr("tab_on") if i == self.queue_group else self.attr("muted"))
            if key == "dead" and counts.get("dead") and i != self.queue_group:
                attr = self.attr("danger")
            self._put(y0, x, text, attr)
            self.regions.append((y0, y0, x, x + len(text) - 1, "queue-group", i))
            x += len(text) + 1
        self._put(y0, x + 1, t("/ buscar") if not self.queue_search else t("busca: {search}", search=short(self.queue_search, 30)),
                  self.attr("muted"))
        y = y0 + 2
        det_h = 6
        table_bottom = y1 - det_h - 1
        header = f"{t('Quando'):<13} {t('Para'):<26} {t('Assunto'):<24} {t('Tent.'):>5}  {'KB':>6}"
        if table_bottom - y >= 2:
            self._put(y, 1, fit(header, w - 3), self.attr("accent"))
            y += 1
            max_rows = table_bottom - y + 1
            self.table_idx = max(0, min(self.table_idx, max(0, len(items) - 1)))
            start = max(0, self.table_idx - max_rows + 1) if self.table_idx >= max_rows else 0
            for pos in range(max_rows):
                ridx = start + pos
                if ridx >= len(items):
                    break
                m = items[ridx]
                subject = m.get("subject") or t("(sem assunto)")
                line = (f"{fmt_when(m.get('created')):<13} {short(', '.join(m.get('rcpts', [])), 26):<26} "
                        f"{short(subject, 24):<24} {int(m.get('attempts', 0)):>5}  "
                        f"{m.get('size', 0) / 1024:>6.1f}")
                selected = ridx == self.table_idx
                attr = self.attr("focus") if selected and self.focus == FOCUS_BODY and self.part == "table" else 0
                self._put(y + pos, 1, fit(line, w - 3), attr)
                if not selected and m.get("last_error"):
                    self._put(y + pos, w - 2, "", self.attr("err"))
                self.regions.append((y + pos, y + pos, 1, w - 2, "queue-row", ridx))
            if not items:
                msg = t("Nenhuma mensagem aqui.") if not self.queue_search else t("Nada encontrado com essa busca.")
                self._put(y, 3, msg, self.attr("ok") if sub == "dead" else self.attr("muted"))
        dy = y1 - det_h
        self._box(dy, 1, det_h, w - 2, t("Detalhes"))
        meta = self._selected_message()
        if meta:
            self._put(dy + 1, 3, short(t("De: {sender} · ID {id} · criada em {when}", sender=meta.get("envelope_from"),
                                        id=meta.get("id"), when=fmt_when(meta.get("created"), full=True)), w - 5),
                      self.attr("muted"))
            if meta.get("last_error"):
                self._put(dy + 2, 3, short(f"{s['err']} {meta['last_error']}", w - 5), self.attr("err"))
            else:
                self._put(dy + 2, 3, t("{symbol} Sem erro registrado.", symbol=s["ok"]), self.attr("ok"))
            next_try = float(meta.get("next_retry", 0) or 0)
            if next_try and next_try > self.clock():
                self._put(dy + 3, 3, t("Próxima tentativa: {when}", when=fmt_when(next_try)), self.attr("muted"))
            self._put(dy + det_h - 2, 3, t("F7 tenta de novo · F8 apaga · F6 envia pendentes agora · F9 limpa a fila"),
                      self.attr("muted"))
        else:
            self._put(dy + 1, 3, t("Selecione uma mensagem com ↑↓ para ver o detalhe."), self.attr("muted"))

    # --- Histórico
    def _draw_history(self, y0, y1, w):
        items = self.history_items()
        head = t("Histórico de envios ({n})", n=len(items))
        self._put(y0, 1, head, self.attr("accent"))
        self._put(y0, 1 + len(head) + 1,
                  t("/ buscar") if not self.history_search else t("busca: {search}", search=short(self.history_search, 30)),
                  self.attr("muted"))
        y = y0 + 2
        header = f"{t('Quando'):<18} {t('Para'):<28} {t('Assunto'):<26} {t('Conta')}"
        if y1 - y < 1:
            return
        self._put(y, 1, fit(header, w - 3), self.attr("accent"))
        y += 1
        max_rows = y1 - y + 1
        items = items[:500]
        start = max(0, self.table_idx - max_rows + 1) if self.table_idx >= max_rows else 0
        for pos in range(max_rows):
            ridx = start + pos
            if ridx >= len(items):
                break
            h = items[ridx]
            subject = h.get("subject") or t("(sem assunto)")
            line = (f"{fmt_when(h.get('when')):<18} {short(', '.join(h.get('to', [])), 28):<28} "
                    f"{short(subject, 26):<26} {short(h.get('account'), 20)}")
            selected = ridx == self.table_idx and self.focus == FOCUS_BODY
            self._put(y + pos, 1, fit(line, w - 3), self.attr("focus") if selected else 0)
            self.regions.append((y + pos, y + pos, 1, w - 2, "hist-row", ridx))
        if not items:
            self._put(y, 3, t("Nenhum envio registrado.") if not self.history_search else t("Nada encontrado."), self.attr("muted"))

    # --- Ajuda
    def help_lines(self):
        return [
            (t("Como funciona"), "accent"),
            (t("As aplicações desta máquina entregam na porta 25; o relay grava na fila e envia pelo provedor (Microsoft 365, Google ou SMTP) com retry automático."), 0),
            ("", 0),
            (t("Primeiros passos"), "accent"),
            (t("1. Aba Contas (2): F6 Nova conta, escolha o provedor, preencha e F7 Salvar."), 0),
            (t("2. OAuth2 (Microsoft 365/Google): F11 Obter token ou F12 Importar .txt."), 0),
            (t("3. Selecione a conta e use F9 Enviar teste para conferir na caixa."), 0),
            ("", 0),
            (t("Quando algo falha"), "accent"),
            (t("Aba Fila (3) → grupo 'Com falha': leia o erro, corrija a conta e F7 Tentar de novo."), 0),
            ("", 0),
            (t("Teclas"), "accent"),
            (t("1-5 .................... ir para a aba          Tab / Shift-Tab ... trocar de área"), 0),
            (t("↑↓ ..................... navegar               ←→ ................ aba, escolha, cursor"), 0),
            (t("Enter .................. abrir / ativar        / .................. buscar"), 0),
            (t("F6 ..................... Nova conta (Contas)   F7 ................. Salvar / Tentar de novo"), 0),
            (t("F8 ..................... Validar / Apagar mensagem  F9 ......... Enviar teste / Liberar pendentes / Limpar"), 0),
            (t("F10 .................... Excluir conta         F11 ................ Obter token"), 0),
            (t("F12 .................... Importar .txt         ? .................. esta ajuda"), 0),
            (t("Esc .................... fechar janela, voltar ou sair (avisa se não salvou)"), 0),
            ("", 0),
            (t("No servidor"), "accent"),
            ("sudo email-relay status · sudo mailq · sudo tail -f /var/log/mail.log", 0),
            (t("Tela web: https://<servidor>:8501 (mais completa, com rede e tema)."), 0),
        ]

    def _draw_help(self, y0, y1, w):
        lines = [(line, tone) for text, tone in self.help_lines()
                 for line in (textwrap.wrap(text, max(1, w - 2), replace_whitespace=False,
                                            drop_whitespace=True) or [""])]
        area = y1 - y0 + 1
        self.help_scroll = max(0, min(self.help_scroll, max(0, len(lines) - area)))
        for i, (text, tone) in enumerate(lines[self.help_scroll: self.help_scroll + area]):
            self._put(y0 + i, 1, text, self.attr(tone) if tone else 0)
        if len(lines) > area:
            self._put(y1, w - 6, t("↑↓ rola"), self.attr("muted"))

    # --- barra de status, ações e teclas
    def _draw_status(self, h, w):
        y = h - 3
        s = self.sym
        if self.busy:
            frames = s["spinner"]
            frame = frames[int((self.clock() - self.busy_since) * 8) % len(frames)]
            spin = t("{frame} {label} ({seconds}s)", frame=frame, label=self.busy_label,
                     seconds=int(self.clock() - self.busy_since))
        else:
            spin = ""
        icon = {"ok": s["ok"], "err": s["err"], "warn": s["warn"]}.get(self.status_kind, s["bullet"])
        attr = self.attr(self.status_kind) if self.status_kind in ("ok", "err", "warn") else 0
        self._fill(y, 0, w)
        self._put(y, 0, f" {icon} {short(self.status, w - len(spin) - 6)}", attr)
        if spin:
            self._put(y, max(0, w - len(spin) - 2), spin, self.attr("accent"))

    def _draw_actions(self, h, w):
        y = h - 2
        self._fill(y, 0, w)
        acts = self.actions()
        self.action_idx = max(0, min(self.action_idx, max(0, len(acts) - 1)))
        x = 1
        for idx, (key, label, _fn, enabled, danger) in enumerate(acts):
            focused = self.focus == FOCUS_ACTIONS and idx == self.action_idx
            text_len = len(f" {key} {label} ") + 3
            if x + text_len > w:
                break
            x = self._button(y, x, f"{key} {label}", focused, enabled, danger, kind="button")
            x += 3
        for ridx, (y1, y2, x1, x2, kind, data) in enumerate(self.regions):
            if kind == "button":
                for idx, (key, label, *_rest) in enumerate(acts):
                    if data == f"{key} {label}":
                        self.regions[ridx] = (y1, y2, x1, x2, "button", idx)
                        break

    def _keys_help(self):
        if self.tab == "accounts":
            if self.part == "fields" and self.focus == FOCUS_BODY:
                return t("digite para editar · ←→ escolha/cursor · ↑↓ campo · Tab área · Esc lista · ? ajuda")
            return t("↑↓ conta · Enter abrir · F6 nova · / busca · Tab área · 1-5 aba · Esc sair · ? ajuda")
        if self.tab == "queue":
            return t("←→ grupo · ↑↓ mensagem · / busca · F6-F9 ações · Tab botões · 1-5 aba · Esc sair")
        return t("1-5 aba · Tab troca de área · Enter aciona o botão · ? ajuda · Esc sair")

    def _draw_keys(self, h, w):
        self._fill(h - 1, 0, w, self.attr("muted"))
        self._put(h - 1, 1, short(self._keys_help(), w - 2), self.attr("muted"))

    def _draw_prompt(self, h, w):
        p = self.prompt
        lines = list(p.get("pre", []))
        box_h = 2 + len(lines) + 1
        bw = min(w - 4, max(40, max(len(x) for x in lines + [p["label"]]) + 6))
        bw = min(bw, w - 2)
        by = max(1, (h - box_h) // 2)
        for row in range(by, by + box_h):
            self._fill(row, 1, bw, 0)
        self._box(by, 1, box_h, bw, lines[0] if lines else t("Entrada"))
        body = lines[1:] if lines else []
        for i, line in enumerate(body[: box_h - 3]):
            self._put(by + 1 + i, 3, short(line, bw - 4), self.attr("muted") if not line else 0)
        ly = by + box_h - 2
        self._put(ly, 3, f"{p['label']}: ", self.attr("accent"))
        shown = "*" * len(p["buf"]) if p["secret"] else p["buf"]
        self._put(ly, 3 + len(p["label"]) + 2, shown)
        self._prompt_cursor = (ly, 3 + len(p["label"]) + 2 + len(shown))

    def _dialog_box(self, h, w):
        d = self.dialog
        lines = d["lines"]
        btn_text = sum(len(f" {b[0]} ") + 3 for b in d["buttons"]) + 2
        width = max([len(d["title"]) + 6, btn_text] + [len(x) + 8 for x in lines])
        bw = min(w - 2, max(40, width))
        bh = len(lines) + 6  # borda, texto, vazio, botões, dica, borda
        by = max(1, (h - bh) // 2)
        bx = max(1, (w - bw) // 2)
        return d, lines, bw, bh, by, bx

    def _draw_dialog(self, h, w):
        d, lines, bw, bh, by, bx = self._dialog_box(h, w)
        for row in range(by, by + bh):
            self._fill(row, bx, bw, 0)
        self._box(by, bx, bh, bw, d["title"])
        for i, line in enumerate(lines):
            self._put(by + 1 + i, bx + 3, short(line, bw - 6),
                      self.attr("muted") if line.startswith("   ") else 0)
        x = bx + 2
        by_btn = by + bh - 3
        for idx, (label, _val, tone) in enumerate(d["buttons"]):
            focused = idx == d["idx"]
            x = self._button(by_btn, x, label, focused, True, tone == "danger", kind="dialog-button") + 2
        hint = "←→ escolher · Enter confirmar · Esc cancelar" if d.get("allow_escape", True) else "Enter para fechar"
        self._put(by_btn + 1, bx + 3, short(hint, bw - 4), self.attr("muted"))

    def _place_cursor(self, h, w):
        pos = None
        if self.prompt:
            pos = getattr(self, "_prompt_cursor", None)
        elif (self.tab == "accounts" and self.focus == FOCUS_BODY and self.part == "fields" and not self.dialog):
            f = self._field()
            if f is not None and f.kind in ("text", "int", "secret"):
                cx = getattr(self, "_form_cursor_x", None)
                cy = getattr(self, "_form_cursor_y", None)
                if cx is not None and cy is not None:
                    pos = (cy, cx)
        try:
            if pos:
                self.screen.move(pos[0], min(pos[1], w - 2))
            else:
                self.screen.move(h - 1, 0)
        except curses.error:
            pass

    # ------------------------------------------------------------------
    # mouse
    # ------------------------------------------------------------------
    def _handle_mouse(self):
        try:
            _id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return True
        if not (bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)):
            return True
        if self.dialog:
            for (y1, y2, x1, x2, kind, data) in self.regions:
                if kind == "dialog-button" and y1 <= y <= y2 and x1 <= x <= x2:
                    idx = [i for i, b in enumerate(self.dialog["buttons"]) if b[0] == data][0]
                    self.dialog["idx"] = idx
                    self._handle_dialog(10)
                    return True
            return True
        if self.prompt:
            return True
        for (y1, y2, x1, x2, kind, data) in self.regions:
            if not (y1 <= y <= y2 and x1 <= x <= x2):
                continue
            if kind == "tab":
                self.focus = FOCUS_TABS
                self.switch_tab_guarded(data)
            elif kind == "account":
                self.focus = FOCUS_BODY
                self.part = "list"
                self._select_row(len(self.store.accounts) if data == "new" else data)
            elif kind == "account-list":
                self.focus = FOCUS_BODY
                self.part = "list"
            elif kind == "field":
                self.focus = FOCUS_BODY
                self.part = "fields"
                self.field_idx = data
                f = self._field()
                self.cursor = len(str(self.editing.get(f.key) or "")) if f and f.kind in ("text", "int", "secret") else 0
            elif kind == "queue-group":
                self.focus = FOCUS_BODY
                self.part = "groups"
                self.queue_group = data
                self.table_idx = 0
                self._invalidate()
            elif kind == "queue-row":
                self.focus = FOCUS_BODY
                self.part = "table"
                self.table_idx = data
            elif kind == "hist-row":
                self.table_idx = data
            elif kind == "button":
                self.focus = FOCUS_ACTIONS
                self.action_idx = data
                self._run_action(data)
            return True
        return True

    # ------------------------------------------------------------------
    # teclado
    # ------------------------------------------------------------------
    def handle_key(self, key):
        """Processa uma tecla. Retorna False quando a tela deve fechar."""
        if self.dialog:
            self._handle_dialog(key)
            return True
        if self.prompt:
            self._handle_prompt(key)
            return True
        if key == curses.KEY_MOUSE:
            return self._handle_mouse()

        # teclas globais
        fkeys = {curses.KEY_F1: "home", curses.KEY_F2: "accounts", curses.KEY_F3: "queue",
                 curses.KEY_F4: "history", curses.KEY_F5: "help"}
        if key in fkeys:
            self.switch_tab_guarded(fkeys[key])
            return True
        if key in self.ACTION_KEYS:
            self._run_action_key(self.ACTION_KEYS[key])
            return True
        if ord("1") <= key <= ord("5") and not self._typing() and self.focus != FOCUS_TABS:
            self.switch_tab_guarded(TABS[key - ord("1")][0])
            return True
        if key == ord("?") and not self._typing():
            self._open_dialog(t("Ajuda rápida"), [
                t("Tab/Shift-Tab .... troca de área (abas → conteúdo → ações)"),
                t("1-5 .............. vai direto para a aba"),
                t("←→ ................ aba, escolha ou cursor do texto"),
                t("↑↓ ................ navega na lista e nos campos"),
                t("Enter ............. abrir a conta, acionar o botão"),
                t("/ ................. buscar (Contas, Fila, Histórico)"),
                t("Aba 5 Ajuda ....... primeiros passos completos"),
                t("Esc ............... fechar, voltar ou sair"),
            ], [(t("Fechar"), "cancel", "plain")], lambda _r: None)
            return True
        if key == 27:  # Esc
            if self.focus == FOCUS_ACTIONS:
                self.focus = FOCUS_BODY
                return True
            if self.tab == "accounts" and self.focus == FOCUS_BODY and self.part == "fields":
                self.part = "list"
                return True
            if self.accounts_search or self.queue_search or self.history_search:
                self.accounts_search = self.queue_search = self.history_search = ""
                self._set_status(t("Busca limpa."))
                return True
            if self.focus == FOCUS_BODY:
                self.focus = FOCUS_TABS
                return True
            running = [True]

            def quit_now():
                running[0] = False

            self._guard(quit_now, "a conta em edição")
            return running[0]
        if key in (9, curses.KEY_BTAB):
            step = 1 if key == 9 else -1
            self.focus = (self.focus + step) % 3
            if self.focus == FOCUS_BODY and self.tab == "accounts" and self.part != "fields":
                self.part = "list"
            if self.focus == FOCUS_TABS and step < 0 and self.tab == "accounts" and self.dirty():
                pass
            return True

        if self.focus == FOCUS_TABS:
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT, ord("h"), ord("l")):
                keys = [t[0] for t in TABS]
                i = (keys.index(self.tab) + (-1 if key in (curses.KEY_LEFT, ord("h")) else 1)) % len(keys)
                self.switch_tab_guarded(keys[i])
                return True
            if key in (curses.KEY_DOWN, 10, 13, curses.KEY_ENTER):
                self.focus = FOCUS_BODY
                return True
            if key == ord("q"):
                running = [True]

                def quit_now():
                    running[0] = False

                self._guard(quit_now, "a conta em edição")
                return running[0]
            if ord("1") <= key <= ord("5"):
                self.switch_tab_guarded(TABS[key - ord("1")][0])
            return True
        if self.focus == FOCUS_ACTIONS:
            acts = self.actions()
            if key in (curses.KEY_LEFT, curses.KEY_UP):
                self.action_idx = (self.action_idx - 1) % max(1, len(acts))
            elif key in (curses.KEY_RIGHT, curses.KEY_DOWN):
                self.action_idx = (self.action_idx + 1) % max(1, len(acts))
            elif key in (10, 13, curses.KEY_ENTER, ord(" ")):
                self._run_action(self.action_idx)
            return True

        if self.tab == "accounts":
            return self._key_accounts(key)
        if self.tab == "queue":
            return self._key_queue(key)
        if self.tab == "history":
            return self._key_history(key)
        if self.tab == "help":
            if key in (curses.KEY_DOWN, ord("j")):
                self.help_scroll += 1
            elif key in (curses.KEY_UP, ord("k")):
                self.help_scroll = max(0, self.help_scroll - 1)
            return True
        # home
        if key == ord("n"):
            self._request_new()
        elif key in (10, 13, curses.KEY_ENTER):
            self.switch_tab_guarded("accounts")
        elif ord("1") <= key <= ord("5"):
            self.switch_tab_guarded(TABS[key - ord("1")][0])
        return True

    def _typing(self):
        return (self.tab == "accounts" and self.focus == FOCUS_BODY and self.part == "fields"
                and not self.prompt and not self.dialog)

    def _key_accounts(self, key):
        if self.part == "list":
            rows = self.account_rows()
            last = len(rows)
            if key in (curses.KEY_UP, ord("k")):
                self._select_row(max(0, self.sel - 1))
            elif key in (curses.KEY_DOWN, ord("j")):
                self._select_row(min(last, self.sel + 1))
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("e")):
                if self.sel >= len(rows):
                    self._request_new()
                self.part = "fields"
                self.field_idx = 0
                f = self._field()
                self.cursor = len(str(self.editing.get(f.key) or "")) if f and f.kind in ("text", "int", "secret") else 0
            elif key in (ord("/"),):
                self._open_prompt(t("Buscar conta (nome, e-mail, provedor)"), self.accounts_search, self._set_account_search)
            elif ord("1") <= key <= ord("5"):
                self.switch_tab_guarded(TABS[key - ord("1")][0])
            return True
        # campos
        f = self._field()
        if f is None:
            return True
        if key == curses.KEY_UP:
            self._move_field(-1)
        elif key == curses.KEY_DOWN:
            self._move_field(1)
        elif key == curses.KEY_LEFT:
            if f.kind in ("text", "int", "secret"):
                if self.cursor == 0:
                    self.part = "list"
                else:
                    self.cursor -= 1
            else:
                self._adjust_choice(-1)
        elif key == curses.KEY_RIGHT:
            if f.kind in ("text", "int", "secret"):
                self.cursor = min(len(str(self.editing.get(f.key) or "")), self.cursor + 1)
            else:
                self._adjust_choice(1)
        elif key in (curses.KEY_HOME, 1):
            self.cursor = 0
        elif key in (curses.KEY_END, 5):
            self.cursor = len(str(self.editing.get(f.key) or "")) if f.kind in ("text", "int", "secret") else 0
        elif key in (curses.KEY_BACKSPACE, 127, 8):
            self._backspace()
        elif key == curses.KEY_DC:
            self._delete_char()
        elif key in (10, 13, curses.KEY_ENTER):
            if f.kind in ("choice", "bool"):
                self._adjust_choice(1)
            else:
                if self.field_idx == len(visible_fields(self.editing)) - 1:
                    self.focus = FOCUS_ACTIONS
                    self.action_idx = 0
                else:
                    self._move_field(1)
        elif key == ord(" "):
            if f.kind in ("choice", "bool"):
                self._adjust_choice(1)
            else:
                self._type_char(" ")
        elif key in (ord("/"), ord("?")):
            self._type_char(chr(key))
        elif 32 <= key < 0x110000:
            self._type_char(chr(key))
        return True

    def _set_account_search(self, text):
        self.accounts_search = "" if text == "-" else text
        rows = self.account_rows()
        if self.sel > len(rows):
            self._select_row(len(rows))
        self._set_status(f"{len(rows)} conta(s) encontradas." if self.accounts_search else "Busca limpa.")

    def _key_queue(self, key):
        sub, items, _counts = self.queue_data()
        if self.part == "groups":
            if key in (curses.KEY_LEFT, ord("h")):
                self.queue_group = (self.queue_group - 1) % len(QUEUE_GROUPS)
                self.table_idx = 0
                self._invalidate()
            elif key in (curses.KEY_RIGHT, ord("l")):
                self.queue_group = (self.queue_group + 1) % len(QUEUE_GROUPS)
                self.table_idx = 0
                self._invalidate()
            elif key in (curses.KEY_DOWN, 10, 13, curses.KEY_ENTER):
                if items:
                    self.part = "table"
            elif key == ord("/"):
                self._open_prompt(t("Buscar na fila (destinatário, assunto, erro)"), self.queue_search, self._set_queue_search)
            elif ord("1") <= key <= ord("5"):
                self.switch_tab_guarded(TABS[key - ord("1")][0])
            return True
        if key in (curses.KEY_UP, ord("k")):
            self.table_idx = max(0, self.table_idx - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.table_idx = min(max(0, len(items) - 1), self.table_idx + 1)
        elif key == curses.KEY_LEFT:
            self.part = "groups"
        elif key == ord("/"):
            self._open_prompt(t("Buscar na fila (destinatário, assunto, erro)"), self.queue_search, self._set_queue_search)
        elif ord("1") <= key <= ord("5"):
            self.switch_tab_guarded(TABS[key - ord("1")][0])
        return True

    def _set_queue_search(self, text):
        self.queue_search = "" if text == "-" else text
        self.table_idx = 0
        self._invalidate()
        _sub, items, _c = self.queue_data()
        self._set_status(f"{len(items)} mensagem(ns) encontradas." if self.queue_search else "Busca limpa.")

    def _key_history(self, key):
        items = self.history_items()
        if key in (curses.KEY_UP, ord("k")):
            self.table_idx = max(0, self.table_idx - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            self.table_idx = min(max(0, len(items) - 1), self.table_idx + 1)
        elif key == ord("/"):
            self._open_prompt(t("Buscar no histórico (destinatário, assunto, conta)"), self.history_search,
                              self._set_history_search)
        elif key in (curses.KEY_F7, ord("r")):
            self._invalidate()
            self._set_status(t("Histórico atualizado."))
        elif ord("1") <= key <= ord("5"):
            self.switch_tab_guarded(TABS[key - ord("1")][0])
        return True

    def _set_history_search(self, text):
        self.history_search = "" if text == "-" else text
        self.table_idx = 0
        self._set_status(f"{len(self.history_items())} envio(s) encontrados." if self.history_search else "Busca limpa.")

    # ------------------------------------------------------------------
    # laço principal
    # ------------------------------------------------------------------
    def _init_curses(self, stdscr):
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        self.color = False
        if curses.has_colors():
            try:
                curses.start_color()
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_CYAN, -1)
                curses.init_pair(2, curses.COLOR_BLUE, -1)
                curses.init_pair(3, curses.COLOR_BLACK, curses.COLOR_CYAN)
                curses.init_pair(4, curses.COLOR_GREEN, -1)
                curses.init_pair(5, curses.COLOR_RED, -1)
                curses.init_pair(6, curses.COLOR_YELLOW, -1)
                curses.init_pair(7, curses.COLOR_BLUE, -1)
                curses.init_pair(8, curses.COLOR_WHITE, curses.COLOR_BLUE)
                self.color = True
            except curses.error:
                self.color = False
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
        except curses.error:
            pass
        stdscr.keypad(True)
        # getch bloqueante: no modo timeout() o ncurses devolve o ESC das setas
        # sozinho (ESC, "[", "B"). A espera é feita com select() no laço.
        stdscr.timeout(-1)
        try:
            curses.set_escdelay(25)  # Esc sozinho responde rápido
        except (AttributeError, curses.error):
            pass

    def run(self, stdscr):
        self._init_curses(stdscr)
        running = True
        tick = 0
        while running:
            self._poll_thread_result()
            if tick % 8 == 0:  # ~1,2 s
                self.reload_store_if_needed()
            self.draw(stdscr)
            try:
                ready, _, _ = select.select([sys.stdin], [], [], 0.15)
            except (OSError, ValueError):
                ready = [sys.stdin]
            if not ready:
                tick += 1
                continue
            try:
                key = stdscr.getch()
            except curses.error:
                continue
            tick += 1
            if key == -1:
                continue
            if key == curses.KEY_RESIZE:
                continue
            running = self.handle_key(key)
        return running


def main():
    store = ConfigStore()
    curses.wrapper(lambda s: RelayTUI(store).run(s))


if __name__ == "__main__":
    main()
