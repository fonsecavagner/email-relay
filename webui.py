#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Interface web (Streamlit) do Email Relay, porta 8501. Exige senha
(`main.py web password`). Lê e grava o mesmo config.json e a mesma fila do
daemon; segredos salvos nunca são enviados de volta ao navegador.

Idiomas: os textos passam por `_()` (i18n.py). O idioma fica no config
(`language`) e pode ser trocado no seletor do topo; a aba **Idiomas** edita
as traduções (padrão do programa + ajustes em <config>/locales/).
"""
from __future__ import annotations

import ipaddress
import errno
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402

from config import (  # noqa: E402
    IDLE_CHOICES, OAUTH_TXT_TEMPLATE, PRESETS, idle_minutes, session_expired, PROVIDER_ORDER, PROVIDER_SHORT, ConfigStore,
    account_from, account_problems, google_auth_url, google_exchange_code,
    hash_password, local_ipv4_addresses, merge_secrets, microsoft_device_check,
    microsoft_device_start, new_account, normalize_listen_host, normalize_web_theme, parse_oauth2_txt,
    WEB_THEMES,
    MIN_PASSWORD_LENGTH, password_needs_rehash, spool_dir_for, validate_account, verify_password,
)
from i18n import LANGUAGES, SOURCE_LOCALE, normalize_locale, placeholders, translator_for  # noqa: E402
from login_guard import LoginGuard, human_wait  # noqa: E402
from relay import Spool  # noqa: E402

GOOGLE_REDIRECT = "http://localhost:53682/"
SMTP_UNIT, WEB_UNIT = "email-relay.service", "email-relay-web.service"

st.set_page_config(page_title="Email Relay", page_icon="✉️", layout="wide")
activity = components.declare_component("idle", path=str(Path(__file__).resolve().parent / "idle"))


@st.cache_resource
def get_store() -> ConfigStore:
    return ConfigStore()


@st.cache_resource
def login_guard() -> LoginGuard:
    return LoginGuard()


store = get_store()
store.reload_if_changed()

T = translator_for(store.path, store.data)
# Sem permissão de gravar o config (ex.: serviço com ProtectSystem=strict sem
# ReadWritePaths), o idioma escolhido vale só para esta tela, sem derrubar nada.
_session_lang = st.session_state.get("lang-session")
if _session_lang and _session_lang != normalize_locale(store.data.get("language")):
    T = translator_for(store.path, {**store.data, "language": _session_lang})
_ = T.tr  # tradutor do idioma atual

# EROFS (sistema de arquivos somente leitura), EACCES/EPERM (sem permissão)
READONLY_ERRNOS = {errno.EROFS, errno.EACCES, errno.EPERM}


def is_readonly(exc: OSError) -> bool:
    return exc.errno in READONLY_ERRNOS


def readonly_text() -> str:
    """Explicação para gravação bloqueada pelo sistema de arquivos."""
    return _("O servidor não deixa a tela gravar em {path} (somente leitura). "
             "Se a tela roda como serviço, atualize a unit: cd /opt/email-relay && sudo git pull && sudo ./install.sh",
             path=str(Path(store.path).resolve().parent))


def persist(write) -> bool:
    """Executa uma gravação no config; sem permissão, avisa e recarrega a tela."""
    try:
        write()
        return True
    except OSError as exc:
        if not is_readonly(exc):
            raise
        st.session_state["notice"] = (readonly_text(), "⚠️")
        st.rerun()
        return False


def save_settings(**kwargs) -> bool:
    """store.update_settings sem traceback quando o config está somente leitura."""
    return persist(lambda: store.update_settings(**kwargs))


def language_picker(container, key: str = "ui-language") -> None:
    """Seletor de idioma (troca na hora, sem reiniciar o serviço)."""
    if st.session_state.pop("lang-not-saved", None):
        st.warning(_("Idioma trocado só nesta tela: {why} Para valer de vez: sudo email-relay language {code}",
                     why=readonly_text(), code=T.locale))
    current = T.locale
    choice = container.selectbox(_("Idioma"), list(LANGUAGES), list(LANGUAGES).index(current),
                                 format_func=lambda code: LANGUAGES[code], key=key,
                                 label_visibility="collapsed",
                                 help=_("Idioma da tela web e da tela em modo texto (relay ui)"))
    if choice != current:
        try:
            store.update_settings(language=choice)
            st.session_state.pop("lang-session", None)
        except OSError as exc:
            if not is_readonly(exc):
                raise
            st.session_state["lang-session"] = choice
            st.session_state["lang-not-saved"] = True
        st.rerun()


def sec_labels() -> dict:
    return {"starttls": "STARTTLS", "ssl": "SSL/TLS", "none": _("Nenhuma (sem criptografia)")}


def spool() -> Spool:
    return Spool(spool_dir_for(store.path))


def when(ts) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%d/%m %H:%M:%S") if ts else ""


def done(message: str, icon: str = "✅") -> None:
    st.session_state["notice"] = (message, icon)
    st.rerun()


def systemctl(*args: str) -> tuple[bool, str]:
    last = _("sem resposta")
    for prefix in ([], ["sudo", "-n"]):
        try:
            flags = [] if prefix else ["--no-ask-password"]
            proc = subprocess.run(prefix + ["systemctl", *flags, *args],
                                  capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        last = (proc.stdout + proc.stderr).strip() or _("código {code}", code=proc.returncode)
        if proc.returncode == 0:
            return True, last
    return False, last


def service_state(unit: str) -> str:
    try:
        return subprocess.run(["systemctl", "is-active", unit], capture_output=True,
                              text=True, timeout=10).stdout.strip() or _("desconhecido")
    except Exception:  # noqa: BLE001
        return _("desconhecido")


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------
def client_key() -> str:
    """Origem do navegador (IP), para a proteção contra força bruta."""
    ctx = getattr(st, "context", None)
    ip = str(getattr(ctx, "ip_address", "") or "")
    if not ip and ctx is not None:
        headers = getattr(ctx, "headers", None) or {}
        try:
            forwarded = headers.get("X-Forwarded-For") or ""
        except Exception:  # noqa: BLE001
            forwarded = ""
        ip = str(forwarded).split(",")[0].strip()
    return ip or _("desconhecido")


stored_hash = store.data.get("web_password", "")
if not stored_hash:
    st.title("✉️ Email Relay")
    st.error(_("A tela está bloqueada porque ainda não há senha. No servidor, rode:"))
    st.code("sudo email-relay web password", language="bash")
    st.stop()


def check_idle() -> None:
    """Encerra a sessão parada. Só o uso real da tela renova o prazo."""
    now = time.time()
    last = st.session_state.setdefault("last_seen", now)
    if session_expired(last, now, idle_minutes(store.data)):
        st.session_state.clear()
        st.session_state["expired"] = True
        st.rerun()
    beat = st.session_state.get("activity")
    if beat and beat != st.session_state.get("beat"):
        st.session_state.update(beat=beat, last_seen=now)


if st.session_state.get("auth") == stored_hash:
    check_idle()


# trocar a senha encerra as outras sessões
if st.session_state.get("auth") != stored_hash:
    _l, middle, _r = st.columns([1, 1, 1])
    with middle:
        st.title("✉️ Email Relay")
        language_picker(st, key="login-language")
        if st.session_state.get("expired"):
            st.info(_("Sessão encerrada por inatividade. Entre de novo."))
        with st.form("login"):
            typed = st.text_input(_("Senha de administração"), type="password")
            entered = st.form_submit_button(_("Entrar"), type="primary", width="stretch")
        if entered:
            guard, origin = login_guard(), client_key()
            wait = guard.delay_for(origin)
            if wait > 0:
                # Espera exponencial por origem (o resto da rede não é afetado).
                time.sleep(min(wait, 5.0))
                st.error(_("Muitas tentativas desta origem. Aguarde {wait}.", wait=human_wait(wait)))
            else:
                # verify_password sempre roda o scrypt completo (tempo uniforme)
                if verify_password(typed, stored_hash):
                    guard.record_success(origin)
                    if password_needs_rehash(stored_hash):
                        # hash legado (1.4) é regravado mais forte no 1º login
                        stored_hash = hash_password(typed)
                        save_settings(web_password=stored_hash)
                    st.session_state.pop("expired", None)
                    st.session_state.update(auth=stored_hash, last_seen=time.time())
                    st.rerun()
                else:
                    guard.record_failure(origin)
                    time.sleep(0.5)
                    st.error(_("Senha incorreta."))
        st.caption(_("Esqueceu? No servidor: `sudo email-relay web password`"))
    st.stop()

if "notice" in st.session_state:
    message, icon = st.session_state.pop("notice")
    st.toast(message, icon=icon)


@st.dialog("Confirmar")
def confirm(question: str, action: str, label: str) -> None:
    """Confirmação em janela: fechar cancela, nada fica 'armado'."""
    st.write(question)
    if st.button(label, type="primary", width="stretch"):
        if action == "delete-account":
            if persist(lambda: store.delete_account(st.session_state.pop("selected"))):
                done(_("Conta excluída"))
        elif action == "purge-dead":
            done(_("{count} mensagem(ns) apagada(s)", count=spool().purge(("dead",))))
        elif action == "purge-all":
            done(_("{count} mensagem(ns) apagada(s)", count=spool().purge(("dead", "new"))))
        elif action.startswith("delete-msg:"):
            _kind, sub, qid = action.split(":")
            spool().delete(qid, sub)
            done(_("Mensagem apagada"))
        elif action == "stop-smtp":
            ok, out = systemctl("stop", SMTP_UNIT)
            done(_("SMTP desligado") if ok else _("Falhou: {error}", error=out), "✅" if ok else "⚠️")
        elif action == "stop-web":
            ok, out = systemctl("stop", "--no-block", WEB_UNIT)
            done(_("Desligando a tela") if ok else _("Falhou: {error}", error=out), "✅" if ok else "⚠️")


def ask(question: str, action: str, label: str) -> None:
    """Pede a janela no nível da página: a atualização automática não a fecha."""
    st.session_state["ask"] = (question, action, label)
    st.rerun()


if "ask" in st.session_state:
    confirm(*st.session_state.pop("ask"))

title, lang, leave = st.columns([6, 1.4, 1], vertical_alignment="bottom")
title.title("✉️ Email Relay")
language_picker(lang)
if leave.button(_("Sair"), width="stretch"):
    st.session_state.clear()
    st.rerun()


@st.fragment(run_every=5)
def idle_watch() -> None:
    store.reload_if_changed()
    check_idle()
    activity(key="activity", default=0)


idle_watch()


# ---------------------------------------------------------------------------
# Início e fila se atualizam sozinhos
# ---------------------------------------------------------------------------
@st.fragment(run_every=5)
def overview() -> None:
    store.reload_if_changed()
    queue = spool()
    waiting, dead, history = queue.items("new"), queue.items("dead"), queue.history()
    active, broken = [], 0
    for acc in store.enabled_accounts():
        plain, error = store.safe_decrypted(acc)
        if error:
            broken += 1
        elif not account_problems(plain):
            active.append(acc)
    smtp = service_state(SMTP_UNIT)

    if smtp not in ("active", _("desconhecido")):
        st.error(_("O serviço SMTP está parado. Ligue em Configurações."))
    elif not active:
        st.warning(_("Nenhuma conta pronta para enviar. Comece em **Adicionar conta**."))
    elif dead:
        st.warning(_("{count} mensagem(ns) precisam de atenção. Veja o erro na aba **Fila**.",
                     count=len(dead)))
    if broken:
        st.error(_("{count} conta(s) com segredo ilegível: regrave a senha/token na aba **Contas**.",
                   count=broken))
    else:
        st.success(_("Tudo certo: o relay está pronto para enviar."))

    day = [h for h in history if time.time() - h.get("when", 0) < 86400]
    cols = st.columns(4)
    cols[0].metric(_("Enviadas em 24 h"), len(day))
    cols[1].metric(_("Aguardando"), len(waiting))
    cols[2].metric(_("Com falha"), len(dead))
    cols[3].metric(_("Contas prontas"), _("{ready} de {total}", ready=len(active), total=len(store.accounts)))
    if history:
        last = history[0]
        st.caption(_("Último envio: {when} para {to} via {account}",
                     when=when(last["when"]), to=", ".join(last["to"]), account=last["account"]))
    errors = [m for m in waiting + dead if m.get("last_error")]
    if errors:
        latest = max(errors, key=lambda m: m.get("created", 0))
        st.caption(_("Erro mais recente:"))
        st.code(latest["last_error"][:500], language=None)

    st.markdown(_("**Configure suas aplicações assim**"))
    ips = local_ipv4_addresses()
    st.code(f"{_('Servidor')}: 127.0.0.1{_(' ou ') + ips[0] if ips else ''}\n"
            f"{_('Porta')}: {store.data.get('listen_port', 25)}\n"
            f"{_('Usuário e senha: deixe em branco')}\n{_('TLS: desativado')}", language=None)


@st.fragment(run_every=5)
def queue_view() -> None:
    queue = spool()
    groups = {"dead": _("Com falha"), "new": _("Aguardando"), "cur": _("Enviando")}
    left, right = st.columns([2, 3])
    chosen = left.radio(_("Mostrar"), list(groups.values()), horizontal=True, key="queue-group")
    search = right.text_input(_("Buscar"), placeholder=_("destinatário, assunto ou erro"),
                              key="queue-search").lower()
    sub = [code for code, label in groups.items() if label == chosen][0]
    items = [m for m in queue.items(sub)
             if search in f"{m.get('rcpts')} {m.get('subject')} {m.get('last_error')}".lower()]

    a, b, c = st.columns(3)
    if a.button(_("Enviar pendentes agora"), width="stretch"):
        st.toast(_("{count} mensagem(ns) liberada(s)", count=queue.flush_due()))
    if b.button(_("Tentar de novo todas com falha"), width="stretch"):
        count = sum(queue.retry_now(m["id"]) for m in queue.items("dead"))
        st.toast(_("{count} mensagem(ns) reenfileirada(s)", count=count))
    with c.popover(_("Limpar fila"), width="stretch"):
        if st.button(_("Apagar as com falha"), width="stretch"):
            ask(_("Apagar todas as mensagens com falha? Elas não serão entregues."),
                "purge-dead", _("Apagar"))
        if st.button(_("Apagar falhas e pendentes"), width="stretch"):
            ask(_("Apagar falhas e pendentes? Elas não serão entregues."),
                "purge-all", _("Apagar tudo"))

    if not items:
        st.info(_("Nenhuma mensagem aqui."))
        return
    table = [{_("Quando"): when(m.get("created")), _("Para"): ", ".join(m.get("rcpts", [])),
              _("Assunto"): m.get("subject", ""), _("Tentativas"): m.get("attempts", 0),
              "KB": round(m.get("size", 0) / 1024, 1)} for m in items[:500]]
    st.caption(_("Clique no quadrado à esquerda de uma linha para ver detalhes."))
    event = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun",
                         selection_mode="single-row", key=f"table-{sub}")
    rows = event.selection.rows if event else []
    if not rows or rows[0] >= len(items):
        return
    meta = items[rows[0]]
    st.write(f"{_('De')} `{meta.get('envelope_from')}`  ·  ID `{meta['id']}`")
    if meta.get("last_error"):
        st.error(meta["last_error"])
    try:
        raw = queue.read_raw(meta["id"], sub)
    except OSError:
        st.info(_("A mensagem já saiu desta pasta."))
        return
    st.code(raw[:4000].decode("utf-8", "replace"), language=None)
    x, y, z = st.columns(3)
    x.download_button(_("Baixar .eml"), raw, f"{meta['id']}.eml", "message/rfc822", width="stretch")
    if sub != "cur":
        if y.button(_("Tentar de novo"), type="primary", width="stretch"):
            queue.retry_now(meta["id"])
            st.toast(_("Mensagem reenfileirada"))
        if z.button(_("Apagar mensagem"), width="stretch"):
            ask(_("Apagar esta mensagem? Ela não será entregue."),
                f"delete-msg:{sub}:{meta['id']}", _("Apagar"))


# ---------------------------------------------------------------------------
# Contas
# ---------------------------------------------------------------------------
def account_label(acc: dict) -> str:
    stored, error = store.safe_decrypted(acc)
    status = _("segredo ilegível") if error else _("incompleta") if account_problems(stored) else (
        _("ativa") if acc.get("enabled", True) else _("pausada"))
    star = "⭐ " if acc.get("is_default") else ""
    return f"{star}{acc.get('name') or acc.get('username') or _('Sem nome')} ({status})"


def accounts_tab() -> None:
    ids = [a["id"] for a in store.accounts] + ["new"]
    if st.session_state.get("selected") not in ids:
        st.session_state["selected"] = ids[0]
    left, right = st.columns([1, 3], gap="large")
    selected = left.radio(_("Contas"), ids, key="selected",
                          format_func=lambda i: _("➕ Nova conta") if i == "new" else account_label(store.get(i)))
    stored, secret_error = (None, "")
    if selected != "new":
        stored, secret_error = store.safe_decrypted(store.get(selected))
    base = stored or dict(new_account(), provider="microsoft365", auth_method="oauth2",
                          enabled=True, is_default=not store.accounts)
    # a chave muda após salvar, para os campos de segredo voltarem vazios
    k = f"{selected}-{st.session_state.get('form-version', 0)}"

    with right:
        if secret_error:
            st.error(_("Segredo desta conta ilegível ({error}). Digite a senha/token de novo para regravar.",
                       error=secret_error))
        if stored and account_problems(stored):
            st.warning(_("Falta preencher: {fields}", fields=" ".join(account_problems(stored))))
        provider = st.selectbox(_("Provedor"), PROVIDER_ORDER, PROVIDER_ORDER.index(base.get("provider", "custom")),
                                format_func=lambda p: _(PROVIDER_SHORT.get(p, p)), key=f"provider-{k}")
        preset = PRESETS[provider]
        same = provider == base.get("provider") and stored
        edited = dict(base, provider=provider)
        a, b = st.columns(2)
        edited["name"] = a.text_input(_("Nome da conta"), base.get("name", ""), key=f"name-{k}")
        edited["username"] = b.text_input(_("E-mail da caixa"), base.get("username", ""), key=f"user-{k}").strip()
        edited["from_address"] = a.text_input(_("Remetente (From)"), base.get("from_address", ""),
                                              placeholder=_("vazio = o e-mail da caixa"), key=f"from-{k}").strip()
        edited["auth_method"] = b.selectbox(
            _("Autenticação"), ["oauth2", "password"], 0 if base.get("auth_method") == "oauth2" else 1,
            format_func=lambda m: {"oauth2": _("OAuth2 (token)"), "password": _("Senha")}.get(m, m),
            key=f"auth-{k}-{provider}")

        def secret(column, field, label):
            saved = bool(stored and stored.get(field))
            return column.text_input(label, "", type="password", key=f"{field}-{k}",
                                     placeholder=_("salvo (vazio mantém)") if saved else "")

        if edited["auth_method"] == "oauth2":
            edited["client_id"] = a.text_input("Client ID", base.get("client_id", ""), key=f"cid-{k}").strip()
            edited["client_secret"] = secret(b, "client_secret", "Client Secret")
            if provider == "microsoft365":
                edited["tenant"] = a.text_input(_("Tenant"), base.get("tenant") or "common", key=f"tenant-{k}",
                                                help=_("Use o domínio ou o ID do seu tenant.")).strip()
            edited["refresh_token"] = secret(b, "refresh_token", "Refresh token")
            st.caption(_("Sem refresh token? Salve a conta e use **Adicionar conta** para autorizar no navegador."))
        else:
            edited["password"] = secret(a, "password", _("Senha ou senha de app"))
            if provider == "microsoft365":
                st.warning(_("A Microsoft desativa por padrão o envio com senha a partir do fim de 2026. "
                             "Prefira OAuth2."))

        with st.expander(_("Servidor e opções avançadas"), expanded=provider == "custom"):
            c, d = st.columns(2)
            edited["host"] = c.text_input(_("Servidor SMTP"), (base.get("host") if same else "") or preset["host"],
                                          key=f"host-{k}-{provider}").strip()
            edited["port"] = int(d.number_input(_("Porta"), 1, 65535, int((base.get("port") if same else 0)
                                                or preset["port"]), key=f"port-{k}-{provider}"))
            security = sec_labels()
            edited["security"] = c.selectbox(_("Segurança"), list(security), list(security).index(
                base.get("security", "starttls")), format_func=security.get, key=f"sec-{k}")
            edited["timeout"] = int(d.number_input(_("Tempo limite (s)"), 5, 120, int(base.get("timeout") or 20),
                                                   key=f"timeout-{k}"))
            edited["verify_tls"] = st.checkbox(_("Verificar certificado TLS"), base.get("verify_tls", True),
                                               key=f"tls-{k}")
            if not edited["verify_tls"] and edited["security"] != "none":
                st.warning(_("Sem verificar o certificado, um intermediário pode se passar pelo servidor "
                             "e ler a senha. Use só para teste."))
        if edited["security"] == "none" and edited["host"] and not edited["host"].lower().startswith(
                ("127.", "localhost", "::1", "[::1]")):
            st.warning(_("Envio sem criptografia para um servidor externo expõe a senha na rede. "
                         "Prefira STARTTLS."))
        edited["enabled"] = a.checkbox(_("Conta ativa"), base.get("enabled", True), key=f"on-{k}")
        edited["is_default"] = b.checkbox(_("Conta padrão"), base.get("is_default", False), key=f"def-{k}")

        to = st.text_input(_("Enviar teste para"), account_from(edited), key=f"to-{k}",
                           placeholder="destino@exemplo.com").strip()
        b1, b2, b3, b4 = st.columns(4)
        save = b1.button(_("Salvar"), type="primary", width="stretch")
        check = b2.button(_("Validar"), width="stretch")
        test = b3.button(_("Enviar teste"), width="stretch")
        if b4.button(_("Excluir"), width="stretch", disabled=stored is None):
            ask(_("Excluir esta conta e seus segredos?"), "delete-account", _("Excluir conta"))
        if not (save or check or test):
            return
        try:
            final = merge_secrets(stored, edited) if stored else edited
        except ValueError as exc:
            st.error(str(exc))
            return
        if save:
            if not final["username"]:
                st.error(_("Informe o e-mail da caixa."))
                return
            def keep_selection():
                store.persist_account(final)
                st.session_state.pop("selected")
                st.session_state["pending-select"] = final["id"]
                st.session_state["form-version"] = st.session_state.get("form-version", 0) + 1
            if persist(keep_selection):
                done(_("Conta salva"))
        if test and "@" not in to:
            st.error(_("Informe um e-mail de destino válido."))
            return
        with st.spinner(_("Conectando ao provedor...")):
            ok, lines = validate_account(final, test_recipient=to if test else None,
                                         on_token_refreshed=lambda t: store.update_refresh_token(final["id"], t))
        (st.success if ok else st.error)("\n\n".join(lines))


def save_token(account_id: str, token: str) -> None:
    with store.transaction():
        acc, error = store.safe_decrypted(store.get(account_id))
        if error:
            raise ValueError(_("Segredo desta conta ilegível ({error}): regrave na aba Contas.", error=error))
        acc.update(refresh_token=token, auth_method="oauth2")
        store.persist_account(acc)


def connect_tab() -> None:
    st.subheader(_("Autorizar no navegador"))
    st.caption(_("Obtém o refresh token sem copiar arquivos. Antes, salve a conta com o Client ID."))
    options = [a["id"] for a in store.accounts if a.get("provider") in ("microsoft365", "google") and a.get("client_id")]
    if not options:
        st.info(_("Crie em **Contas** uma conta Microsoft 365 ou Google com Client ID e salve."))
    else:
        account_id = st.selectbox(_("Conta"), options, format_func=lambda i: account_label(store.get(i)))
        acc, error = store.safe_decrypted(store.get(account_id))
        if error:
            st.error(_("Segredo desta conta ilegível ({error}): regrave a senha/token na aba **Contas**.",
                       error=error))
            return
        try:
            if acc["provider"] == "microsoft365":
                if st.button(_("Gerar código"), type="primary"):
                    st.session_state["device"] = (account_id, microsoft_device_start(acc["client_id"], acc.get("tenant")))
                pending = st.session_state.get("device")
                if pending and pending[0] == account_id:
                    info = pending[1]
                    st.write(_("1. Abra {url}", url=info.get("verification_uri", "https://microsoft.com/devicelogin")))
                    st.write(_("2. Digite o código abaixo e entre com a caixa que vai enviar."))
                    st.code(info.get("user_code", ""), language=None)
                    if st.button(_("Já autorizei")):
                        answer = microsoft_device_check(acc["client_id"], info["device_code"], acc.get("tenant"))
                        if not answer or not answer.get("refresh_token"):
                            st.warning(_("Ainda sem autorização. Conclua no navegador e clique de novo."))
                        else:
                            if persist(lambda: save_token(account_id, answer["refresh_token"])):
                                st.session_state.pop("device")
                                done(_("Conta Microsoft 365 autorizada"))
            else:
                st.link_button(_("1. Autorizar no Google"), google_auth_url(acc["client_id"], GOOGLE_REDIRECT))
                st.caption(_("O navegador abrirá um endereço localhost que não carrega. Copie o endereço inteiro."))
                pasted = st.text_input(_("2. Cole o endereço aqui")).strip()
                if st.button(_("3. Concluir autorização"), type="primary", disabled=not pasted):
                    from urllib.parse import parse_qs, urlparse

                    code = parse_qs(urlparse(pasted).query).get("code", [pasted])[0]
                    answer = google_exchange_code(acc["client_id"], acc.get("client_secret"), code, GOOGLE_REDIRECT)
                    if answer.get("refresh_token"):
                        if persist(lambda: save_token(account_id, answer["refresh_token"])):
                            done(_("Conta Google autorizada"))
                    st.error(_("O Google não devolveu refresh token. Revogue o acesso do app e tente de novo."))
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))

    st.divider()
    st.subheader(_("Importar de um arquivo .txt"))
    st.download_button(_("Baixar modelo"), OAUTH_TXT_TEMPLATE, "modelo-conta-oauth2.txt")
    uploaded = st.file_uploader(_("Arquivo preenchido"), type=["txt"], key=f"up-{st.session_state.get('imports', 0)}")
    if st.button(_("Importar conta"), disabled=uploaded is None):
        try:
            acc = parse_oauth2_txt(uploaded.getvalue().decode("utf-8-sig", "replace"))
        except ValueError as exc:
            st.error(_("Arquivo inválido: {error}", error=exc))
            return
        def import_account():
            with store.transaction():
                for old in store.accounts:
                    if (old.get("provider"), (old.get("username") or "").lower()) == (acc["provider"], acc["username"].lower()):
                        acc["id"] = old["id"]
                store.persist_account(acc)
        if persist(import_account):
            st.session_state["imports"] = st.session_state.get("imports", 0) + 1
            done(_("Conta importada. Valide em Contas e apague o arquivo .txt."))


def history_tab() -> None:
    entries = spool().history()
    search = st.text_input(_("Buscar no histórico"), placeholder=_("destinatário, assunto ou conta")).lower()
    table = [{_("Quando"): when(h["when"]), _("Para"): ", ".join(h["to"]), _("Assunto"): h.get("subject", ""),
              _("Conta"): h.get("account", "")} for h in entries]
    table = [row for row in table if search in " ".join(row.values()).lower()]
    if table:
        st.dataframe(table, hide_index=True, width="stretch")
    else:
        st.info(_("Nenhum envio registrado."))


def settings_tab() -> None:
    data = store.data
    scopes = {"0.0.0.0": _("Esta máquina e a rede"), "127.0.0.1": _("Somente esta máquina")}

    def scope(column, label, field):
        current = normalize_listen_host(data.get(field, "0.0.0.0"))
        options = list(scopes) + ([current] if current not in scopes else [])
        return column.selectbox(label, options, options.index(current),
                                format_func=lambda h: scopes.get(h, h), key=field)

    st.subheader(_("Sessão"))
    current = idle_minutes(data)
    minutes = st.selectbox(_("Sair após ficar sem usar a tela por"), IDLE_CHOICES, IDLE_CHOICES.index(current),
                           format_func=lambda m: _("{minutes} minutos", minutes=m), key="idle-minutes")
    if minutes != current:
        save_settings(web_idle_minutes=minutes)
        done(_("Logout após {minutes} minutos sem uso", minutes=minutes))

    with st.form("settings"):
        st.subheader(_("Aparência"))
        current_theme = normalize_web_theme(data.get("web_theme", "dark"))
        themes = [normalize_web_theme(code) for code in WEB_THEMES]
        themes = list(dict.fromkeys(themes))
        theme = st.selectbox(_("Tema desta tela"), themes, themes.index(current_theme),
                             format_func=lambda code: _(WEB_THEMES.get(code, code)), key="web-theme",
                             help=_("A mudança vale ao salvar (reinício rápido do serviço web)."))
        st.subheader(_("Rede"))
        a, b = st.columns(2)
        smtp_host = scope(a, _("Quem acessa o SMTP (porta 25)"), "listen_host")
        web_host = scope(b, _("Quem acessa esta tela (porta 8501)"), "web_listen_host")
        networks = st.text_area(_("Redes que podem enviar (uma por linha)"), "\n".join(data.get("allowed_networks", [])))
        a, b = st.columns(2)
        rate = a.number_input(_("Mensagens por minuto por IP (0 = sem limite)"), 0, 10000,
                              int(data.get("rate_limit_per_minute", 60)))
        workers = b.number_input(_("Envios simultâneos"), 1, 8, int(data.get("workers", 2)))
        st.subheader(_("Entrega"))
        admin = st.text_input(_("E-mail do administrador (recebe mensagens para root e cron)"),
                              data.get("admin_address", ""))
        failover = st.checkbox(_("Se uma conta falhar, tentar as outras"), data.get("failover", True))
        submitted = st.form_submit_button(_("Salvar e aplicar"), type="primary")
    if submitted:
        nets = [n.strip() for n in networks.splitlines() if n.strip()]
        try:
            for net in nets:
                ipaddress.ip_network(net, strict=False)
        except ValueError as exc:
            st.error(_("Rede inválida: {error}", error=exc))
        else:
            restart_web = (web_host != normalize_listen_host(data.get("web_listen_host", "0.0.0.0"))
                           or theme != current_theme)
            save_settings(listen_host=smtp_host, web_listen_host=web_host, allowed_networks=nets,
                                  rate_limit_per_minute=int(rate), workers=int(workers),
                                  admin_address=admin.strip(), failover=failover, web_theme=theme)
            ok, out = systemctl("restart", SMTP_UNIT)
            if ok and restart_web:
                ok, out = systemctl("restart", "--no-block", WEB_UNIT)
            done(_("Configurações aplicadas") if ok else _("Salvo, mas o reinício falhou: {error}", error=out),
                 "✅" if ok else "⚠️")

    st.subheader(_("Serviços"))
    st.write(_("SMTP: **{state}**", state=service_state(SMTP_UNIT)))
    a, b, c = st.columns(3)
    if a.button(_("Ligar ou reiniciar SMTP"), width="stretch"):
        ok, out = systemctl("restart", SMTP_UNIT)
        done(_("SMTP reiniciado") if ok else _("Falhou: {error}", error=out), "✅" if ok else "⚠️")
    if b.button(_("Desligar SMTP"), width="stretch"):
        ask(_("As aplicações deixarão de conseguir enviar."), "stop-smtp", _("Desligar SMTP"))
    if c.button(_("Desligar esta tela"), width="stretch"):
        ask(_("Para religar, rode no servidor: sudo email-relay web on"), "stop-web", _("Desligar tela"))

    with st.form("password", clear_on_submit=True):
        st.subheader(_("Senha desta tela"))
        old = st.text_input(_("Senha atual"), type="password")
        new = st.text_input(_("Nova senha (mínimo {n} caracteres)", n=MIN_PASSWORD_LENGTH), type="password")
        again = st.text_input(_("Repita a nova senha"), type="password")
        change = st.form_submit_button(_("Trocar senha"))
    if change:
        if not verify_password(old, data.get("web_password", "")):
            st.error(_("A senha atual não confere."))
        elif new != again or len(new) < MIN_PASSWORD_LENGTH:
            st.error(_("A nova senha precisa ter {n} caracteres e ser igual nos dois campos.",
                       n=MIN_PASSWORD_LENGTH))
        else:
            hashed = hash_password(new)
            save_settings(web_password=hashed)
            st.session_state["auth"] = hashed
            done(_("Senha trocada"))


def status_label(state: str) -> str:
    """Situação da tradução na aba Idiomas (textos literais, para o catálogo)."""
    return {"default": _("Padrão"), "custom": _("Personalizado"),
            "missing": _("Falta tradução")}.get(state, state)


def i18n_tab() -> None:
    """Trocar o idioma e editar os textos (aba Idiomas)."""
    st.subheader(_("Idioma da interface"))
    st.write(_("Vale para esta tela web e para a tela em modo texto (`relay ui`). "
               "Uma frase sem tradução aparece em português."))
    language_picker(st, key="settings-language")
    done_count, total = T.stats()
    if T.locale != SOURCE_LOCALE:
        st.caption(_("{done} de {total} frases traduzidas.", done=done_count, total=total))
    else:
        st.caption(_("Português (Brasil) é o idioma de origem: as frases vêm do próprio código."))

    st.divider()
    st.subheader(_("Editar textos"))
    st.caption(_("Escolha o idioma, procure a frase e mude a coluna Tradução. "
                 "O que você mudar fica gravado em {path} e prevalece sobre a tradução padrão.",
                 path=str(Path(store.path).resolve().parent / "locales")))
    editable = [code for code in LANGUAGES if code != SOURCE_LOCALE]
    target = st.selectbox(_("Idioma a editar"), editable,
                          format_func=lambda code: LANGUAGES[code], key="edit-language")
    editor = translator_for(store.path, {"language": target})
    rows = []
    for source in editor.sources():
        value = editor.get(source) or source
        state = editor.status(source)
        wrong = placeholders(value) != placeholders(source)
        rows.append({_("Original (pt-BR)"): source, _("Tradução"): value,
                     _("Situação"): _("Conflito de campos") if wrong and state != "missing"
                     else status_label(state)})
    f1, f2, f3 = st.columns([3, 1, 1])
    needle = f1.text_input(_("Filtrar"), key="i18n-filter",
                           placeholder=_("parte da frase em português ou na tradução"))
    only_missing = f2.checkbox(_("Só sem tradução"), key="i18n-missing")
    only_custom = f3.checkbox(_("Só personalizadas"), key="i18n-custom")
    needle_l = needle.strip().lower()
    view = [r for r in rows if (not needle_l or needle_l in r[_("Original (pt-BR)")].lower()
                                or needle_l in r[_("Tradução")].lower())
            and (not only_missing or r[_("Situação")] == status_label("missing"))
            and (not only_custom or r[_("Situação")] == status_label("custom"))]
    edited = st.data_editor(view, hide_index=True, width="stretch", key=f"editor-{target}",
                            disabled=[_("Original (pt-BR)"), _("Situação")],
                            column_config={_("Original (pt-BR)"): st.column_config.TextColumn(width="medium"),
                                           _("Tradução"): st.column_config.TextColumn(width="large")})
    changes = {}
    for row in edited:
        source = row[_("Original (pt-BR)")]
        value = row[_("Tradução")]
        if value != (editor.get(source) or source):
            changes[source] = value
    conflicts = [source for source, value in changes.items() if placeholders(value) != placeholders(source)]
    c1, c2, c3 = st.columns([1, 1, 2])
    if c1.button(_("Salvar traduções"), type="primary", width="stretch",
                 disabled=not changes or bool(conflicts)):
        if persist(lambda: editor.save_changes(changes)):
            done(_("{count} tradução(ões) salva(s) em {language}", count=len(changes), language=LANGUAGES[target]))
    if conflicts:
        c3.error(_("Mantenha os campos entre {chaves} iguais aos do original: {items}",
                   chaves="{}", items=", ".join(sorted(conflicts))[:300]))
    if c2.button(_("Restaurar padrão"), width="stretch", disabled=not editor.user_values()):
        removed = list(editor.user_values())
        if persist(lambda: editor.save_changes({}, removed=removed)):
            done(_("Traduções padrão de {language} restauradas", language=LANGUAGES[target]))
    catalog = {source: (editor.get(source) or source) for source in editor.sources()}
    d1, d2 = st.columns(2)
    d1.download_button(_("Baixar .json"), json.dumps(catalog, ensure_ascii=False, indent=2),
                       f"{target}.json", "application/json", width="stretch")
    with d2.popover(_("Enviar .json"), width="stretch"):
        uploaded = st.file_uploader(_("Arquivo do idioma"), type=["json"], key=f"i18n-up-{target}")
        if uploaded is not None and st.button(_("Aplicar arquivo"), width="stretch"):
            try:
                data = json.loads(uploaded.getvalue().decode("utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError(_("o arquivo precisa ser um objeto JSON"))
            except ValueError as exc:
                st.error(_("Arquivo inválido: {error}", error=exc))
            else:
                known = {source for source in editor.sources()}
                applied = {k: v for k, v in data.items() if k in known and isinstance(v, str)}
                bad = [k for k, v in applied.items() if placeholders(v) != placeholders(k)]
                if st.session_state.get("i18n-confirm") == target:
                    st.session_state.pop("i18n-confirm", None)
                    if persist(lambda: editor.save_changes(applied)):
                        done(_("{count} tradução(ões) salva(s) em {language}", count=len(applied),
                               language=LANGUAGES[target]))
                else:
                    st.session_state["i18n-confirm"] = target
                    st.warning(_("{count} frases encontradas; {ignored} fora da lista e {bad} com campos "
                                 "diferentes serão ignoradas. Clique de novo para aplicar.",
                                 count=len(applied), ignored=len(data) - len(applied), bad=len(bad)))


def help_tab() -> None:
    st.markdown(_("""
**Primeiros passos**

1. Em **Contas**, crie a conta e salve.
2. Se usar OAuth2, autorize em **Adicionar conta**.
3. Volte a **Contas** e use **Enviar teste**.
4. Em **Configurações**, informe o e-mail do administrador para receber os avisos do cron.

**Quando algo falha**, abra **Fila**, selecione a linha e leia o erro. Corrija a conta e use **Tentar de novo**.

**Idioma:** troque no seletor do topo ou edite os textos na aba **Idiomas**.

**No servidor:** `sudo email-relay status`, `sudo mailq`, `sudo tail -f /var/log/mail.log`.
"""))


# a conta recém-salva fica selecionada (antes de criar o widget)
if "pending-select" in st.session_state:
    st.session_state["selected"] = st.session_state.pop("pending-select")

tab_names = [_("Início"), _("Contas"), _("Adicionar conta"), _("Fila"), _("Histórico"),
             _("Configurações"), _("Idiomas"), _("Ajuda")]
tabs = st.tabs(tab_names)
for tab, render in zip(tabs, (overview, accounts_tab, connect_tab, queue_view,
                              history_tab, settings_tab, i18n_tab, help_tab)):
    with tab:
        render()

st.caption(_("Vagner Fonseca <vagner@vagner.net.br>, AGPL-3.0-or-later. Config: `{path}`", path=store.path))
