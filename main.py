#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Email Relay — ponto de entrada.

Comandos:
  python3 main.py ui                          abre a tela de configuração (curses)
  python3 main.py run                         inicia o servidor SMTP local
  python3 main.py status                      mostra escuta, contas e a fila (spool)
  python3 main.py import-oauth2 ARQUIVO.txt   importa conta OAuth2 de um .txt (modelo: oauth2-template)
  python3 main.py oauth2-template [SAIDA.txt] grava o modelo do .txt OAuth2 (padrão: stdout)
  python3 main.py validate [CONTA]            valida uma conta (conta = nome, usuário ou id)
  python3 main.py send-test [CONTA] [DESTINO] valida e envia um e-mail de teste
  python3 main.py flush                         força a entrega imediata da fila (zera o backoff)
  python3 main.py purge [--dead] [--new] [--yes] limpa a fila (padrão: só dead; pede confirmação sem --yes)
  python3 main.py retry ID                      torna uma mensagem devida agora (tira de dead/ se preciso)
  python3 main.py list                        lista as contas (segredos mascarados)
  python3 main.py language [IDIOMA]          mostra/define o idioma da interface (pt-BR, en, es, zh-Hans)

O caminho do config pode ser definido com a variável EMAIL_RELAY_CONFIG.
Padrão: ~/.config/email-relay/config.json
"""
from __future__ import annotations

import argparse
import errno
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (  # noqa: E402
    OAUTH_TXT_TEMPLATE,
    ConfigStore,
    PROVIDER_SHORT,
    account_from,
    load_oauth2_txt,
    normalize_listen_host,
    validate_account,
)


def _plain(store: ConfigStore, acc: dict) -> dict:
    """Conta com segredos; segredo ilegível encerra com mensagem clara."""
    plain, error = store.safe_decrypted(acc)
    if error:
        print(f"Segredo ilegível na conta '{acc.get('name') or acc.get('username') or acc.get('id')}' "
              f"({error}): regrave a senha/token na tela (main.py ui) ou na web.", file=sys.stderr)
        raise SystemExit(2)
    return plain


def _resolve_account(store: ConfigStore, ref):
    if ref:
        acc = store.find(ref)
        if acc is None:
            print(f"Conta não encontrada: {ref}", file=sys.stderr)
            raise SystemExit(2)
        return _plain(store, acc)
    for acc in store.accounts:
        if acc.get("is_default") and acc.get("enabled", True):
            return _plain(store, acc)
    for acc in store.accounts:
        if acc.get("enabled", True):
            return _plain(store, acc)
    print("Nenhuma conta ativa configurada. Abra a tela com: python3 main.py ui", file=sys.stderr)
    raise SystemExit(2)


def cmd_ui(args):
    import curses

    from tui import RelayTUI

    store = ConfigStore()
    curses.wrapper(lambda s: RelayTUI(store).run(s))
    return 0


def _setup_logging():
    """Log unico em stderr (journal).

    Como servico, a unit define SyslogIdentifier=email-relay e
    SyslogFacility=mail: o journald encaminha essas mensagens ao rsyslog
    (ForwardToSyslog) e a regra de /etc/rsyslog.d/30-email-relay.conf as
    grava em /var/log/mail.log, como o Postfix. NAO usar SysLogHandler
    para /dev/log aqui: o journald nao repassa ao rsyslog mensagens
    recebidas via transporte syslog (evita loop), entao esse caminho
    nunca chegaria ao mail.log.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.handlers = [console]


def cmd_run(args):
    _setup_logging()
    from relay import serve

    serve(ConfigStore())
    return 0


def cmd_status(args):
    from config import spool_dir_for

    store = ConfigStore()
    print(f"Config:      {store.path}")
    smtp_host = normalize_listen_host(store.data.get("listen_host", "0.0.0.0"))
    web_host = normalize_listen_host(store.data.get("web_listen_host", "0.0.0.0"))
    print(f"Escuta SMTP: {smtp_host}:{store.data.get('listen_port', 25)}"
          + ("  (localhost + rede local)" if smtp_host == "0.0.0.0" else ""))
    print(f"Escuta Web:  {web_host}:{store.data.get('web_listen_port', 8501)}"
          + ("  (localhost + rede local)" if web_host == "0.0.0.0" else ""))
    print(f"Tamanho máx: {store.data.get('max_message_size_mb', 25)} MB · tentativas máx: {store.data.get('max_attempts', 8)}")
    print(f"Contas:      {len(store.accounts)} ({sum(1 for a in store.accounts if a.get('enabled', True))} ativas)")
    for acc in store.accounts:
        marker = "*" if acc.get("is_default") else " "
        state = "ativa" if acc.get("enabled", True) else "inativa"
        if store.safe_decrypted(acc)[1]:
            state += " — SEGREDO ILEGÍVEL: regrave a senha/token"
        print(f"  {marker} {acc.get('name') or '(sem nome)'} <{acc.get('username')}> "
              f"[{PROVIDER_SHORT.get(acc.get('provider'), acc.get('provider'))}] "
              f"{acc.get('host')}:{acc.get('port')} ({acc.get('auth_method')}) {state}")
    spool = spool_dir_for(store.path)
    counts = {}
    for sub in ("new", "cur", "dead"):
        counts[sub] = len(list((spool / sub).glob("*.eml"))) if spool.exists() else 0
    print(f"Fila (spool {spool}): new={counts['new']} cur={counts['cur']} dead={counts['dead']}")
    for meta_path in sorted((spool / "dead").glob("*.json")) if spool.exists() else []:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            print(f"  dead {meta.get('id')}: {meta.get('last_error', '')[:160]}")
        except Exception:
            pass
    return 0


def cmd_list(args):
    store = ConfigStore()
    if not store.accounts:
        print("Nenhuma conta cadastrada. Abra a tela: python3 main.py ui")
        return 0
    for acc in store.accounts:
        marker = "*" if acc.get("is_default") else " "
        state = "ativa" if acc.get("enabled", True) else "inativa"
        if store.safe_decrypted(acc)[1]:
            state += " — SEGREDO ILEGÍVEL: regrave a senha/token"
        print(f"{marker} {acc.get('id')}")
        print(f"    nome: {acc.get('name') or '-'}  provedor: {PROVIDER_SHORT.get(acc.get('provider'), acc.get('provider'))}")
        print(f"    servidor: {acc.get('host')}:{acc.get('port')} ({acc.get('security')})  usuário: {acc.get('username')}")
        print(f"    remetente: {account_from(acc)}  auth: {acc.get('auth_method')}  estado: {state}")
    return 0


def cmd_import_oauth2(args):
    store = ConfigStore()
    try:
        acc = load_oauth2_txt(args.file)
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"ERRO ao ler {args.file}: {exc}", file=sys.stderr)
        return 2

    # Dedupe: mesma conta (provedor + usuario) substitui a existente,
    # preservando o id para nao quebrar referencias.
    existing = None
    for stored in store.accounts:
        if (stored.get("provider") == acc.get("provider")
                and (stored.get("username") or "").strip().lower()
                == (acc.get("username") or "").strip().lower()):
            existing = stored
            break
    if existing is not None:
        acc["id"] = existing.get("id")
        if not (acc.get("name") or "").strip():
            acc["name"] = existing.get("name") or ""
        action = "atualizada"
    else:
        action = "criada"

    try:
        store.persist_account(acc)
    except Exception as exc:
        print(f"ERRO ao salvar a conta: {exc}", file=sys.stderr)
        return 1

    print(f"Conta {action}: {acc.get('name') or acc.get('username')} "
          f"[{PROVIDER_SHORT.get(acc.get('provider'), acc.get('provider'))}] "
          f"<{acc.get('username')}> via {acc.get('host')}:{acc.get('port')} "
          f"({acc.get('auth_method')})")
    if args.validate:
        print("Validando ...")
        ok, lines = validate_account(
            acc, on_token_refreshed=lambda tok: store.update_refresh_token(acc.get("id"), tok)
        )
        for line in lines:
            print(line)
        return 0 if ok else 1
    return 0


def cmd_oauth2_template(args):
    if args.output:
        out = Path(args.output).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(OAUTH_TXT_TEMPLATE, encoding="utf-8")
        print(f"Modelo gravado em {out}")
    else:
        sys.stdout.write(OAUTH_TXT_TEMPLATE)
    return 0


def _spool_for(store):
    from config import spool_dir_for
    from relay import Spool

    return Spool(spool_dir_for(store.path))


def cmd_flush(args):
    store = ConfigStore()
    spool = _spool_for(store)
    n = spool.flush_due()
    print(f"Flush: {n} mensagem(ns) marcadas como devidas agora. "
          "O worker entrega em ate ~2s (servico) - acompanhe com: journalctl -u email-relay -f")
    return 0


def cmd_purge(args):
    store = ConfigStore()
    spool = _spool_for(store)
    targets = []
    if args.dead:
        targets.append("dead")
    if args.new:
        targets.append("new")
    if not targets:
        targets = ["dead"]
    # conta antes de apagar, para a confirmacao mostrar o tamanho do estrago
    counts = {}
    for sub in targets:
        folder = spool.base / sub
        counts[sub] = len(list(folder.glob("*.eml"))) if folder.exists() else 0
    total = sum(counts.values())
    if total == 0:
        print("Nada para limpar nas pastas: " + ", ".join(targets))
        return 0
    print("Pastas afetadas: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    if not args.yes:
        try:
            answer = input(f"Apagar {total} mensagem(ns) da fila? [s/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("s", "sim", "y", "yes"):
            print("Cancelado (nada apagado). Use --yes para confirmar sem perguntar.")
            return 1
    removed = spool.purge(tuple(targets))
    print(f"Fila limpa: {removed} mensagem(ns) removida(s) de {', '.join(targets)}.")
    return 0


def cmd_retry(args):
    store = ConfigStore()
    spool = _spool_for(store)
    if spool.retry_now(args.id):
        print(f"Mensagem {args.id}: devida agora (tentativas zeradas; "
              "se estava em dead/, voltou para new/).")
        return 0
    print(f"Mensagem nao encontrada na fila: {args.id}", file=sys.stderr)
    return 1


def cmd_validate(args):
    store = ConfigStore()
    acc = _resolve_account(store, args.account)
    print(f"Validando conta: {acc.get('name') or acc.get('username')} ({acc.get('host')}:{acc.get('port')})")
    ok, lines = validate_account(
        acc, on_token_refreshed=lambda tok: store.update_refresh_token(acc.get("id"), tok)
    )
    for line in lines:
        print(line)
    return 0 if ok else 1


def cmd_send_test(args):
    store = ConfigStore()
    acc = _resolve_account(store, args.account)
    recipient = args.recipient or account_from(acc)
    if "@" not in recipient:
        print("Destino inválido; informe o e-mail de destino.", file=sys.stderr)
        return 2
    print(f"Enviando teste da conta {acc.get('name') or acc.get('username')} para {recipient} ...")
    ok, lines = validate_account(
        acc,
        test_recipient=recipient,
        on_token_refreshed=lambda tok: store.update_refresh_token(acc.get("id"), tok),
    )
    for line in lines:
        print(line)
    return 0 if ok else 1


def cmd_web(args):
    import getpass
    import secrets
    import subprocess

    from config import hash_password

    if args.action == "password":
        store = ConfigStore()
        if args.random:
            password = secrets.token_urlsafe(12)
        elif args.stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("Nova senha da tela web: ")
            if password != getpass.getpass("Repita a senha: "):
                print("As senhas não conferem.", file=sys.stderr)
                return 2
        try:
            store.update_settings(web_password=hash_password(password))
        except (ValueError, OSError) as exc:
            print(f"ERRO: {exc}", file=sys.stderr)
            return 1
        print(f"Senha da web: {password}" if args.random else "Senha da web atualizada.")
        return 0
    command = {"on": ["enable", "--now"], "off": ["disable", "--now"], "status": ["is-active"]}[args.action]
    return subprocess.run(["systemctl", *command, "email-relay-web.service"]).returncode


def cmd_language(args):
    from i18n import LANGUAGES, is_supported, normalize_locale

    if args.code and not is_supported(args.code):
        print(f"Idioma não reconhecido: {args.code} (use um de: {', '.join(LANGUAGES)})", file=sys.stderr)
        return 2
    store = ConfigStore()
    current = normalize_locale(store.data.get("language"))
    if not args.code:
        print(f"Idioma atual: {current} ({LANGUAGES[current]})")
        print("Disponíveis: " + ", ".join(f"{c} = {n}" for c, n in LANGUAGES.items()))
        print("Traduções ajustadas (tela web > Idiomas) ficam em " +
              str(Path(store.path).resolve().parent / "locales"))
        return 0
    code = normalize_locale(args.code)
    try:
        store.update_settings(language=code)
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
            raise
        print(f"Sem permissão para gravar {store.path} ({exc.strerror}). "
              "Rode como root (sudo) ou verifique o sistema de arquivos.", file=sys.stderr)
        return 1
    print(f"Idioma definido: {code} ({LANGUAGES[code]}). A tela web aplica na próxima interação; a TUI, na próxima abertura.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="email-relay", description="Relay de e-mail local (SMTP -> Microsoft 365 / Google / SMTP)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ui", help="abre a tela de configuração")
    sub.add_parser("tui", help="o mesmo que ui (atalho)")
    sub.add_parser("run", help="inicia o servidor SMTP local")
    sub.add_parser("status", help="mostra escuta, contas e fila")
    sub.add_parser("list", help="lista as contas")

    p_imp = sub.add_parser("import-oauth2", help="importa conta OAuth2 de um arquivo .txt")
    p_imp.add_argument("file", help="arquivo .txt no modelo oauth2-template")
    p_imp.add_argument("--validate", action="store_true",
                       help="valida a conta apos importar (conecta no provedor)")

    p_tpl = sub.add_parser("oauth2-template", help="mostra/grava o modelo do .txt OAuth2")
    p_tpl.add_argument("output", nargs="?", help="arquivo de saida (padrao: stdout)")

    sub.add_parser("flush", help="força a entrega imediata da fila (zera o backoff)")

    p_purge = sub.add_parser("purge", help="limpa a fila (padrão: só mensagens mortas)")
    p_purge.add_argument("--dead", action="store_true", help="inclui a pasta dead/ (padrão)")
    p_purge.add_argument("--new", action="store_true", help="inclui a pasta new/ (pendentes)")
    p_purge.add_argument("--yes", action="store_true", help="não pede confirmação")

    p_retry = sub.add_parser("retry", help="torna uma mensagem devida agora")
    p_retry.add_argument("id", help="id da mensagem (veja 'status')")

    p_val = sub.add_parser("validate", help="valida conexão e autenticação de uma conta")
    p_val.add_argument("account", nargs="?", help="nome, usuário ou id da conta (padrão: conta padrão)")

    p_test = sub.add_parser("send-test", help="valida e envia um e-mail de teste")
    p_test.add_argument("account", nargs="?", help="nome, usuário ou id da conta (padrão: conta padrão)")
    p_test.add_argument("recipient", nargs="?", help="e-mail de destino (padrão: o próprio remetente)")

    p_web = sub.add_parser("web", help="liga/desliga a tela web e define a senha")
    p_web.add_argument("action", choices=["on", "off", "status", "password"])
    p_web.add_argument("--random", action="store_true", help="gera e mostra uma senha")
    p_web.add_argument("--stdin", action="store_true", help="lê a senha da entrada padrão")

    p_lang = sub.add_parser("language", help="mostra/define o idioma da interface")
    p_lang.add_argument("code", nargs="?", help="pt-BR, en, es ou zh-Hans")

    args = parser.parse_args(argv)
    handlers = {
        "import-oauth2": cmd_import_oauth2,
        "oauth2-template": cmd_oauth2_template,
        "ui": cmd_ui,
        "tui": cmd_ui,
        "run": cmd_run,
        "status": cmd_status,
        "list": cmd_list,
        "flush": cmd_flush,
        "purge": cmd_purge,
        "retry": cmd_retry,
        "validate": cmd_validate,
        "send-test": cmd_send_test,
        "web": cmd_web,
        "language": cmd_language,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
