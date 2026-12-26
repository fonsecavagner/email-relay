#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Interface web (Streamlit) do Email Relay, porta 8501. Exige senha
(`main.py web password`). Lê e grava o mesmo config.json e a mesma fila do
daemon; segredos salvos nunca são enviados de volta ao navegador.
"""
from __future__ import annotations

import ipaddress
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
from login_guard import LoginGuard, human_wait  # noqa: E402
from relay import Spool  # noqa: E402

GOOGLE_REDIRECT = "http://localhost:53682/"
SMTP_UNIT, WEB_UNIT = "email-relay.service", "email-relay-web.service"
SECURITY = {"starttls": "STARTTLS", "ssl": "SSL/TLS", "none": "Nenhuma (sem criptografia)"}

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


def spool() -> Spool:
    return Spool(spool_dir_for(store.path))


def when(ts) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%d/%m %H:%M:%S") if ts else ""


def done(message: str, icon: str = "✅") -> None:
    st.session_state["notice"] = (message, icon)
    st.rerun()


def systemctl(*args: str) -> tuple[bool, str]:
    last = "sem resposta"
    for prefix in ([], ["sudo", "-n"]):
        try:
            flags = [] if prefix else ["--no-ask-password"]
            proc = subprocess.run(prefix + ["systemctl", *flags, *args],
                                  capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        last = (proc.stdout + proc.stderr).strip() or f"código {proc.returncode}"
        if proc.returncode == 0:
            return True, last
    return False, last


def service_state(unit: str) -> str:
    try:
        return subprocess.run(["systemctl", "is-active", unit], capture_output=True,
                              text=True, timeout=10).stdout.strip() or "desconhecido"
    except Exception:  # noqa: BLE001
        return "desconhecido"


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
    return ip or "desconhecido"


stored_hash = store.data.get("web_password", "")
if not stored_hash:
    st.title("✉️ Email Relay")
    st.error("A tela está bloqueada porque ainda não há senha. No servidor, rode:")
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
    _, middle, _ = st.columns([1, 1, 1])
    with middle:
        st.title("✉️ Email Relay")
        if st.session_state.get("expired"):
            st.info("Sessão encerrada por inatividade. Entre de novo.")
        with st.form("login"):
            typed = st.text_input("Senha de administração", type="password")
            entered = st.form_submit_button("Entrar", type="primary", width="stretch")
        if entered:
            guard, origin = login_guard(), client_key()
            wait = guard.delay_for(origin)
            if wait > 0:
                # Espera exponencial por origem (o resto da rede não é afetado).
                time.sleep(min(wait, 5.0))
                st.error(f"Muitas tentativas desta origem. Aguarde {human_wait(wait)}.")
            else:
                # verify_password sempre roda o scrypt completo (tempo uniforme)
                if verify_password(typed, stored_hash):
                    guard.record_success(origin)
                    if password_needs_rehash(stored_hash):
                        # hash legado (1.4) é regravado mais forte no 1º login
                        stored_hash = hash_password(typed)
                        store.update_settings(web_password=stored_hash)
                    st.session_state.pop("expired", None)
                    st.session_state.update(auth=stored_hash, last_seen=time.time())
                    st.rerun()
                else:
                    guard.record_failure(origin)
                    time.sleep(0.5)
                    st.error("Senha incorreta.")
        st.caption("Esqueceu? No servidor: `sudo email-relay web password`")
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
            store.delete_account(st.session_state.pop("selected"))
            done("Conta excluída")
        elif action == "purge-dead":
            done(f"{spool().purge(('dead',))} mensagem(ns) apagada(s)")
        elif action == "purge-all":
            done(f"{spool().purge(('dead', 'new'))} mensagem(ns) apagada(s)")
        elif action.startswith("delete-msg:"):
            _, sub, qid = action.split(":")
            spool().delete(qid, sub)
            done("Mensagem apagada")
        elif action == "stop-smtp":
            ok, out = systemctl("stop", SMTP_UNIT)
            done("SMTP desligado" if ok else f"Falhou: {out}", "✅" if ok else "⚠️")
        elif action == "stop-web":
            ok, out = systemctl("stop", "--no-block", WEB_UNIT)
            done("Desligando a tela" if ok else f"Falhou: {out}", "✅" if ok else "⚠️")


def ask(question: str, action: str, label: str) -> None:
    """Pede a janela no nível da página: a atualização automática não a fecha."""
    st.session_state["ask"] = (question, action, label)
    st.rerun()


if "ask" in st.session_state:
    confirm(*st.session_state.pop("ask"))

title, leave = st.columns([6, 1], vertical_alignment="bottom")
title.title("✉️ Email Relay")
if leave.button("Sair", width="stretch"):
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
    active = [a for a in store.enabled_accounts() if not account_problems(store.decrypted(a))]
    smtp = service_state(SMTP_UNIT)

    if smtp not in ("active", "desconhecido"):
        st.error("O serviço SMTP está parado. Ligue em Configurações.")
    elif not active:
        st.warning("Nenhuma conta pronta para enviar. Comece em **Adicionar conta**.")
    elif dead:
        st.warning(f"{len(dead)} mensagem(ns) precisam de atenção. Veja o erro na aba **Fila**.")
    else:
        st.success("Tudo certo: o relay está pronto para enviar.")

    day = [h for h in history if time.time() - h.get("when", 0) < 86400]
    cols = st.columns(4)
    cols[0].metric("Enviadas em 24 h", len(day))
    cols[1].metric("Aguardando", len(waiting))
    cols[2].metric("Com falha", len(dead))
    cols[3].metric("Contas prontas", f"{len(active)} de {len(store.accounts)}")
    if history:
        last = history[0]
        st.caption(f"Último envio: {when(last['when'])} para {', '.join(last['to'])} via {last['account']}")
    errors = [m for m in waiting + dead if m.get("last_error")]
    if errors:
        latest = max(errors, key=lambda m: m.get("created", 0))
        st.caption("Erro mais recente:")
        st.code(latest["last_error"][:500], language=None)

    st.markdown("**Configure suas aplicações assim**")
    ips = local_ipv4_addresses()
    st.code(f"Servidor: 127.0.0.1{' ou ' + ips[0] if ips else ''}\n"
            f"Porta: {store.data.get('listen_port', 25)}\n"
            "Usuário e senha: deixe em branco\nTLS: desativado", language=None)


@st.fragment(run_every=5)
def queue_view() -> None:
    queue = spool()
    groups = {"Com falha": "dead", "Aguardando": "new", "Enviando": "cur"}
    left, right = st.columns([2, 3])
    chosen = left.radio("Mostrar", list(groups), horizontal=True, key="queue-group")
    search = right.text_input("Buscar", placeholder="destinatário, assunto ou erro", key="queue-search").lower()
    sub = groups[chosen]
    items = [m for m in queue.items(sub)
             if search in f"{m.get('rcpts')} {m.get('subject')} {m.get('last_error')}".lower()]

    a, b, c = st.columns(3)
    if a.button("Enviar pendentes agora", width="stretch"):
        st.toast(f"{queue.flush_due()} mensagem(ns) liberada(s)")
    if b.button("Tentar de novo todas com falha", width="stretch"):
        count = sum(queue.retry_now(m["id"]) for m in queue.items("dead"))
        st.toast(f"{count} mensagem(ns) reenfileirada(s)")
    with c.popover("Limpar fila", width="stretch"):
        if st.button("Apagar as com falha", width="stretch"):
            ask("Apagar todas as mensagens com falha? Elas não serão entregues.", "purge-dead", "Apagar")
        if st.button("Apagar falhas e pendentes", width="stretch"):
            ask("Apagar falhas e pendentes? Elas não serão entregues.", "purge-all", "Apagar tudo")

    if not items:
        st.info("Nenhuma mensagem aqui.")
        return
    table = [{"Quando": when(m.get("created")), "Para": ", ".join(m.get("rcpts", [])),
              "Assunto": m.get("subject", ""), "Tentativas": m.get("attempts", 0),
              "KB": round(m.get("size", 0) / 1024, 1)} for m in items[:500]]
    st.caption("Clique no quadrado à esquerda de uma linha para ver detalhes.")
    event = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun",
                         selection_mode="single-row", key=f"table-{sub}")
    rows = event.selection.rows if event else []
    if not rows or rows[0] >= len(items):
        return
    meta = items[rows[0]]
    st.write(f"De `{meta.get('envelope_from')}`  ·  ID `{meta['id']}`")
    if meta.get("last_error"):
        st.error(meta["last_error"])
    try:
        raw = queue.read_raw(meta["id"], sub)
    except OSError:
        st.info("A mensagem já saiu desta pasta.")
        return
    st.code(raw[:4000].decode("utf-8", "replace"), language=None)
    x, y, z = st.columns(3)
    x.download_button("Baixar .eml", raw, f"{meta['id']}.eml", "message/rfc822", width="stretch")
    if sub != "cur":
        if y.button("Tentar de novo", type="primary", width="stretch"):
            queue.retry_now(meta["id"])
            st.toast("Mensagem reenfileirada")
        if z.button("Apagar mensagem", width="stretch"):
            ask("Apagar esta mensagem? Ela não será entregue.", f"delete-msg:{sub}:{meta['id']}", "Apagar")


# ---------------------------------------------------------------------------
# Contas
# ---------------------------------------------------------------------------
def account_label(acc: dict) -> str:
    stored = store.decrypted(acc)
    status = "incompleta" if account_problems(stored) else ("ativa" if acc.get("enabled", True) else "pausada")
    star = "⭐ " if acc.get("is_default") else ""
    return f"{star}{acc.get('name') or acc.get('username') or 'Sem nome'} ({status})"


def accounts_tab() -> None:
    ids = [a["id"] for a in store.accounts] + ["new"]
    if st.session_state.get("selected") not in ids:
        st.session_state["selected"] = ids[0]
    left, right = st.columns([1, 3], gap="large")
    selected = left.radio("Contas", ids, key="selected",
                          format_func=lambda i: "➕ Nova conta" if i == "new" else account_label(store.get(i)))
    stored = store.decrypted(store.get(selected)) if selected != "new" else None
    base = stored or dict(new_account(), provider="microsoft365", auth_method="oauth2",
                          enabled=True, is_default=not store.accounts)
    # a chave muda após salvar, para os campos de segredo voltarem vazios
    k = f"{selected}-{st.session_state.get('form-version', 0)}"

    with right:
        if stored and account_problems(stored):
            st.warning("Falta preencher: " + " ".join(account_problems(stored)))
        provider = st.selectbox("Provedor", PROVIDER_ORDER, PROVIDER_ORDER.index(base.get("provider", "custom")),
                                format_func=PROVIDER_SHORT.get, key=f"provider-{k}")
        preset = PRESETS[provider]
        same = provider == base.get("provider") and stored
        edited = dict(base, provider=provider)
        a, b = st.columns(2)
        edited["name"] = a.text_input("Nome da conta", base.get("name", ""), key=f"name-{k}")
        edited["username"] = b.text_input("E-mail da caixa", base.get("username", ""), key=f"user-{k}").strip()
        edited["from_address"] = a.text_input("Remetente (From)", base.get("from_address", ""),
                                              placeholder="vazio = o e-mail da caixa", key=f"from-{k}").strip()
        edited["auth_method"] = b.selectbox(
            "Autenticação", ["oauth2", "password"], 0 if base.get("auth_method") == "oauth2" else 1,
            format_func={"oauth2": "OAuth2 (token)", "password": "Senha"}.get, key=f"auth-{k}-{provider}")

        def secret(column, field, label):
            saved = bool(stored and stored.get(field))
            return column.text_input(label, "", type="password", key=f"{field}-{k}",
                                     placeholder="salvo (vazio mantém)" if saved else "")

        if edited["auth_method"] == "oauth2":
            edited["client_id"] = a.text_input("Client ID", base.get("client_id", ""), key=f"cid-{k}").strip()
            edited["client_secret"] = secret(b, "client_secret", "Client Secret")
            if provider == "microsoft365":
                edited["tenant"] = a.text_input("Tenant", base.get("tenant") or "common", key=f"tenant-{k}",
                                                help="Use o domínio ou o ID do seu tenant.").strip()
            edited["refresh_token"] = secret(b, "refresh_token", "Refresh token")
            st.caption("Sem refresh token? Salve a conta e use **Adicionar conta** para autorizar no navegador.")
        else:
            edited["password"] = secret(a, "password", "Senha ou senha de app")
            if provider == "microsoft365":
                st.warning("A Microsoft desativa por padrão o envio com senha a partir do fim de 2026. Prefira OAuth2.")

        with st.expander("Servidor e opções avançadas", expanded=provider == "custom"):
            c, d = st.columns(2)
            edited["host"] = c.text_input("Servidor SMTP", (base.get("host") if same else "") or preset["host"],
                                          key=f"host-{k}-{provider}").strip()
            edited["port"] = int(d.number_input("Porta", 1, 65535, int((base.get("port") if same else 0)
                                                or preset["port"]), key=f"port-{k}-{provider}"))
            edited["security"] = c.selectbox("Segurança", list(SECURITY), list(SECURITY).index(
                base.get("security", "starttls")), format_func=SECURITY.get, key=f"sec-{k}")
            edited["timeout"] = int(d.number_input("Tempo limite (s)", 5, 120, int(base.get("timeout") or 20),
                                                   key=f"timeout-{k}"))
            edited["verify_tls"] = st.checkbox("Verificar certificado TLS", base.get("verify_tls", True), key=f"tls-{k}")
            if not edited["verify_tls"] and edited["security"] != "none":
                st.warning("Sem verificar o certificado, um intermediário pode se passar pelo servidor "
                           "e ler a senha. Use só para teste.")
        if edited["security"] == "none" and edited["host"] and not edited["host"].lower().startswith(
                ("127.", "localhost", "::1", "[::1]")):
            st.warning("Envio sem criptografia para um servidor externo expõe a senha na rede. Prefira STARTTLS.")
        edited["enabled"] = a.checkbox("Conta ativa", base.get("enabled", True), key=f"on-{k}")
        edited["is_default"] = b.checkbox("Conta padrão", base.get("is_default", False), key=f"def-{k}")

        to = st.text_input("Enviar teste para", account_from(edited), key=f"to-{k}",
                           placeholder="destino@exemplo.com").strip()
        b1, b2, b3, b4 = st.columns(4)
        save = b1.button("Salvar", type="primary", width="stretch")
        check = b2.button("Validar", width="stretch")
        test = b3.button("Enviar teste", width="stretch")
        if b4.button("Excluir", width="stretch", disabled=stored is None):
            ask("Excluir esta conta e seus segredos?", "delete-account", "Excluir conta")
        if not (save or check or test):
            return
        try:
            final = merge_secrets(stored, edited) if stored else edited
        except ValueError as exc:
            st.error(str(exc))
            return
        if save:
            if not final["username"]:
                st.error("Informe o e-mail da caixa.")
                return
            store.persist_account(final)
            st.session_state.pop("selected")
            st.session_state["pending-select"] = final["id"]
            st.session_state["form-version"] = st.session_state.get("form-version", 0) + 1
            done("Conta salva")
        if test and "@" not in to:
            st.error("Informe um e-mail de destino válido.")
            return
        with st.spinner("Conectando ao provedor..."):
            ok, lines = validate_account(final, test_recipient=to if test else None,
                                         on_token_refreshed=lambda t: store.update_refresh_token(final["id"], t))
        (st.success if ok else st.error)("\n\n".join(lines))


def save_token(account_id: str, token: str) -> None:
    with store.transaction():
        acc = store.decrypted(store.get(account_id))
        acc.update(refresh_token=token, auth_method="oauth2")
        store.persist_account(acc)


def connect_tab() -> None:
    st.subheader("Autorizar no navegador")
    st.caption("Obtém o refresh token sem copiar arquivos. Antes, salve a conta com o Client ID.")
    options = [a["id"] for a in store.accounts if a.get("provider") in ("microsoft365", "google") and a.get("client_id")]
    if not options:
        st.info("Crie em **Contas** uma conta Microsoft 365 ou Google com Client ID e salve.")
    else:
        account_id = st.selectbox("Conta", options, format_func=lambda i: account_label(store.get(i)))
        acc = store.decrypted(store.get(account_id))
        try:
            if acc["provider"] == "microsoft365":
                if st.button("Gerar código", type="primary"):
                    st.session_state["device"] = (account_id, microsoft_device_start(acc["client_id"], acc.get("tenant")))
                pending = st.session_state.get("device")
                if pending and pending[0] == account_id:
                    info = pending[1]
                    st.write(f"1. Abra {info.get('verification_uri', 'https://microsoft.com/devicelogin')}")
                    st.write("2. Digite o código abaixo e entre com a caixa que vai enviar.")
                    st.code(info.get("user_code", ""), language=None)
                    if st.button("Já autorizei"):
                        answer = microsoft_device_check(acc["client_id"], info["device_code"], acc.get("tenant"))
                        if not answer or not answer.get("refresh_token"):
                            st.warning("Ainda sem autorização. Conclua no navegador e clique de novo.")
                        else:
                            save_token(account_id, answer["refresh_token"])
                            st.session_state.pop("device")
                            done("Conta Microsoft 365 autorizada")
            else:
                st.link_button("1. Autorizar no Google", google_auth_url(acc["client_id"], GOOGLE_REDIRECT))
                st.caption("O navegador abrirá um endereço localhost que não carrega. Copie o endereço inteiro.")
                pasted = st.text_input("2. Cole o endereço aqui").strip()
                if st.button("3. Concluir autorização", type="primary", disabled=not pasted):
                    from urllib.parse import parse_qs, urlparse

                    code = parse_qs(urlparse(pasted).query).get("code", [pasted])[0]
                    answer = google_exchange_code(acc["client_id"], acc.get("client_secret"), code, GOOGLE_REDIRECT)
                    if answer.get("refresh_token"):
                        save_token(account_id, answer["refresh_token"])
                        done("Conta Google autorizada")
                    st.error("O Google não devolveu refresh token. Revogue o acesso do app e tente de novo.")
        except Exception as exc:  # noqa: BLE001
            st.error(str(exc))

    st.divider()
    st.subheader("Importar de um arquivo .txt")
    st.download_button("Baixar modelo", OAUTH_TXT_TEMPLATE, "modelo-conta-oauth2.txt")
    uploaded = st.file_uploader("Arquivo preenchido", type=["txt"], key=f"up-{st.session_state.get('imports', 0)}")
    if st.button("Importar conta", disabled=uploaded is None):
        try:
            acc = parse_oauth2_txt(uploaded.getvalue().decode("utf-8-sig", "replace"))
        except ValueError as exc:
            st.error(f"Arquivo inválido: {exc}")
            return
        with store.transaction():
            for old in store.accounts:
                if (old.get("provider"), (old.get("username") or "").lower()) == (acc["provider"], acc["username"].lower()):
                    acc["id"] = old["id"]
            store.persist_account(acc)
        st.session_state["imports"] = st.session_state.get("imports", 0) + 1
        done("Conta importada. Valide em Contas e apague o arquivo .txt.")


def history_tab() -> None:
    entries = spool().history()
    search = st.text_input("Buscar no histórico", placeholder="destinatário, assunto ou conta").lower()
    table = [{"Quando": when(h["when"]), "Para": ", ".join(h["to"]), "Assunto": h.get("subject", ""),
              "Conta": h.get("account", "")} for h in entries]
    table = [row for row in table if search in " ".join(row.values()).lower()]
    if table:
        st.dataframe(table, hide_index=True, width="stretch")
    else:
        st.info("Nenhum envio registrado.")


def settings_tab() -> None:
    data = store.data
    scopes = {"0.0.0.0": "Esta máquina e a rede", "127.0.0.1": "Somente esta máquina"}

    def scope(column, label, field):
        current = normalize_listen_host(data.get(field, "0.0.0.0"))
        options = list(scopes) + ([current] if current not in scopes else [])
        return column.selectbox(label, options, options.index(current),
                                format_func=lambda h: scopes.get(h, h), key=field)

    st.subheader("Sessão")
    current = idle_minutes(data)
    minutes = st.selectbox("Sair após ficar sem usar a tela por", IDLE_CHOICES, IDLE_CHOICES.index(current),
                           format_func=lambda m: f"{m} minutos", key="idle-minutes")
    if minutes != current:
        store.update_settings(web_idle_minutes=minutes)
        done(f"Logout após {minutes} minutos sem uso")

    with st.form("settings"):
        st.subheader("Aparência")
        current_theme = normalize_web_theme(data.get("web_theme", "dark"))
        theme = st.selectbox("Tema desta tela", list(WEB_THEMES), list(WEB_THEMES).index(current_theme),
                             format_func=WEB_THEMES.get, key="web-theme",
                             help="A mudança vale ao salvar (reinício rápido do serviço web).")
        st.subheader("Rede")
        a, b = st.columns(2)
        smtp_host = scope(a, "Quem acessa o SMTP (porta 25)", "listen_host")
        web_host = scope(b, "Quem acessa esta tela (porta 8501)", "web_listen_host")
        networks = st.text_area("Redes que podem enviar (uma por linha)", "\n".join(data.get("allowed_networks", [])))
        a, b = st.columns(2)
        rate = a.number_input("Mensagens por minuto por IP (0 = sem limite)", 0, 10000,
                              int(data.get("rate_limit_per_minute", 60)))
        workers = b.number_input("Envios simultâneos", 1, 8, int(data.get("workers", 2)))
        st.subheader("Entrega")
        admin = st.text_input("E-mail do administrador (recebe mensagens para root e cron)",
                              data.get("admin_address", ""))
        failover = st.checkbox("Se uma conta falhar, tentar as outras", data.get("failover", True))
        submitted = st.form_submit_button("Salvar e aplicar", type="primary")
    if submitted:
        nets = [n.strip() for n in networks.splitlines() if n.strip()]
        try:
            for net in nets:
                ipaddress.ip_network(net, strict=False)
        except ValueError as exc:
            st.error(f"Rede inválida: {exc}")
        else:
            restart_web = (web_host != normalize_listen_host(data.get("web_listen_host", "0.0.0.0"))
                           or theme != current_theme)
            store.update_settings(listen_host=smtp_host, web_listen_host=web_host, allowed_networks=nets,
                                  rate_limit_per_minute=int(rate), workers=int(workers),
                                  admin_address=admin.strip(), failover=failover, web_theme=theme)
            ok, out = systemctl("restart", SMTP_UNIT)
            if ok and restart_web:
                ok, out = systemctl("restart", "--no-block", WEB_UNIT)
            done("Configurações aplicadas" if ok else f"Salvo, mas o reinício falhou: {out}", "✅" if ok else "⚠️")

    st.subheader("Serviços")
    st.write(f"SMTP: **{service_state(SMTP_UNIT)}**")
    a, b, c = st.columns(3)
    if a.button("Ligar ou reiniciar SMTP", width="stretch"):
        ok, out = systemctl("restart", SMTP_UNIT)
        done("SMTP reiniciado" if ok else f"Falhou: {out}", "✅" if ok else "⚠️")
    if b.button("Desligar SMTP", width="stretch"):
        ask("As aplicações deixarão de conseguir enviar.", "stop-smtp", "Desligar SMTP")
    if c.button("Desligar esta tela", width="stretch"):
        ask("Para religar, rode no servidor: sudo email-relay web on", "stop-web", "Desligar tela")

    with st.form("password", clear_on_submit=True):
        st.subheader("Senha desta tela")
        old = st.text_input("Senha atual", type="password")
        new = st.text_input(f"Nova senha (mínimo {MIN_PASSWORD_LENGTH} caracteres)", type="password")
        again = st.text_input("Repita a nova senha", type="password")
        change = st.form_submit_button("Trocar senha")
    if change:
        if not verify_password(old, data.get("web_password", "")):
            st.error("A senha atual não confere.")
        elif new != again or len(new) < MIN_PASSWORD_LENGTH:
            st.error(f"A nova senha precisa ter {MIN_PASSWORD_LENGTH} caracteres e ser igual nos dois campos.")
        else:
            hashed = hash_password(new)
            store.update_settings(web_password=hashed)
            st.session_state["auth"] = hashed
            done("Senha trocada")


def help_tab() -> None:
    st.markdown("""
**Primeiros passos**

1. Em **Contas**, crie a conta e salve.
2. Se usar OAuth2, autorize em **Adicionar conta**.
3. Volte a **Contas** e use **Enviar teste**.
4. Em **Configurações**, informe o e-mail do administrador para receber os avisos do cron.

**Quando algo falha**, abra **Fila**, selecione a linha e leia o erro. Corrija a conta e use **Tentar de novo**.

**No servidor:** `sudo email-relay status`, `sudo mailq`, `sudo tail -f /var/log/mail.log`.
""")


# a conta recém-salva fica selecionada (antes de criar o widget)
if "pending-select" in st.session_state:
    st.session_state["selected"] = st.session_state.pop("pending-select")

tabs = st.tabs(["Início", "Contas", "Adicionar conta", "Fila", "Histórico", "Configurações", "Ajuda"])
for tab, render in zip(tabs, (overview, accounts_tab, connect_tab, queue_view,
                              history_tab, settings_tab, help_tab)):
    with tab:
        render()

st.caption(f"Vagner Fonseca <vagner@vagner.net.br>, AGPL-3.0-or-later. Config: `{store.path}`")
