#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
# Instalador do Email Relay como serviço de sistema (porta 25, estilo Postfix local).
#
# Uso:
#   sudo ./install.sh [--port N] [--host ENDERECO] [--web-host ENDERECO]
#                     [--web-port N] [--no-stop-postfix]
#                     [--no-start] [--reinstall] [--uninstall [--purge]]
#
# O que faz:
#   - cria o usuário de serviço "emailrelay" (sem login)
#   - copia o projeto para /opt/email-relay e cria o venv (.venv) com cryptography
#   - gera /etc/email-relay/config.json (escuta em 0.0.0.0:25 por padrão:
#     localhost + IP da rede local; web em 0.0.0.0:8501),
#     secret.key e spool/, tudo de posse do usuário de serviço
#   - instala a unit email-relay.service com AmbientCapabilities=CAP_NET_BIND_SERVICE
#     (permite escutar na porta 25 privilegiada como usuário não-root)
#   - para e desabilita o Postfix local, para liberar a porta 25
#   - habilita e inicia o serviço, e testa a entrega local na porta
#
# Rodar de novo atualiza o código mantendo config.json, secret.key e o spool.
# Para restringir a escuta a esta máquina: aba Rede da web, ou
#   sudo ./install.sh --host 127.0.0.1 --web-host 127.0.0.1
# Para voltar ao Postfix: sudo ./install.sh --uninstall
set -euo pipefail

SERVICE_USER="emailrelay"
INSTALL_DIR="/opt/email-relay"
CONFIG_DIR="/etc/email-relay"
UNIT_NAME="email-relay.service"
UNIT_PATH="/etc/systemd/system/${UNIT_NAME}"
MIN_PYTHON="3.10"
SUDOERS_PATH="/etc/sudoers.d/email-relay-web"

PORT=25
HOST="0.0.0.0"
WEB_HOST="0.0.0.0"
WEB_PORT=8501
LANGUAGE_CODE="pt-BR"
STOP_POSTFIX=1
START_SERVICE=1
UNINSTALL=0
PURGE=0
REINSTALL=0
HOST_SET=""; PORT_SET=""; WEB_HOST_SET=""; WEB_PORT_SET=""
HTTPS=1
DROP_DIR="/var/spool/email-relay-drop"

usage() {
    echo "Uso: sudo ./install.sh [opcoes]"
    echo "  --port N           porta de escuta local (padrao: 25)"
    echo "  --host ENDERECO    endereco de escuta SMTP (padrao: 0.0.0.0 = localhost + rede local)"
    echo "  --web-host ENDERECO endereco de escuta web (padrao: 0.0.0.0 = localhost + rede local)"
    echo "  --web-port N       porta da interface web (padrao: 8501)"
    echo "  --language CODIGO  idioma da interface: pt-BR, en, es ou zh-Hans (padrao: pt-BR)"
    echo "  --no-stop-postfix  nao para/desabilita o Postfix (porta 25 ocupada falhara)"
    echo "  --no-start         instala mas nao inicia o servico"
    echo "  --reinstall        recria o venv do zero"
    echo "  --uninstall        remove servico e programa (mantem config e fila)"
    echo "  --purge            junto de --uninstall, apaga tambem config/chave/spool"
    echo "  -h, --help         esta ajuda"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --port) PORT="${2:?--port precisa de um valor}"; PORT_SET="$PORT"; shift 2 ;;
        --host) HOST="${2:?--host precisa de um valor}"; HOST_SET="$HOST"; shift 2 ;;
        --web-host) WEB_HOST="${2:?--web-host precisa de um valor}"; WEB_HOST_SET="$WEB_HOST"; shift 2 ;;
        --web-port) WEB_PORT="${2:?--web-port precisa de um valor}"; WEB_PORT_SET="$WEB_PORT"; shift 2 ;;
        --language) LANGUAGE_CODE="${2:?--language precisa de um valor}"; shift 2 ;;
        --no-stop-postfix) STOP_POSTFIX=0; shift ;;
        --no-start) START_SERVICE=0; shift ;;
        --no-https) HTTPS=0; shift ;;
        --reinstall) REINSTALL=1; shift ;;
        --uninstall) UNINSTALL=1; shift ;;
        --purge) PURGE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Opcao desconhecida: $1" >&2; usage >&2; exit 2 ;;
    esac
done

case "$PORT" in
    ''|*[!0-9]*) echo "Porta invalida: $PORT" >&2; exit 2 ;;
esac
if [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
    echo "Porta invalida: $PORT" >&2; exit 2
fi
case "$LANGUAGE_CODE" in
    pt-BR|en|es|zh-Hans) ;;
    *) echo "Idioma invalido: $LANGUAGE_CODE (use pt-BR, en, es ou zh-Hans)" >&2; exit 2 ;;
esac
case "$WEB_PORT" in
    ''|*[!0-9]*) echo "Porta web invalida: $WEB_PORT" >&2; exit 2 ;;
esac
if [ "$WEB_PORT" -lt 1 ] || [ "$WEB_PORT" -gt 65535 ]; then
    echo "Porta web invalida: $WEB_PORT" >&2; exit 2
fi
if [ "$PORT" -eq "$WEB_PORT" ] && [ "${HOST}" = "${WEB_HOST}" ]; then
    echo "Portas SMTP e web iguais no mesmo endereco: $HOST:$PORT" >&2; exit 2
fi

log()  { printf '[email-relay] %s\n' "$*"; }
warn() { printf '[email-relay] AVISO: %s\n' "$*" >&2; }
die()  { printf '[email-relay] ERRO: %s\n' "$*" >&2; exit 1; }

require_root() {
    [ "$(id -u)" -eq 0 ] || die "Execute como root (sudo ./install.sh)."
}

have_systemd() {
    [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1
}

ensure_service_user() {
    if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
        log "Criando usuario de servico '${SERVICE_USER}' ..."
        useradd --system --no-create-home --shell /usr/sbin/nologin \
            --home-dir "${INSTALL_DIR}" "${SERVICE_USER}" \
            || die "Falha ao criar o usuario ${SERVICE_USER}."
    fi
}

install_code() {
    local src_dir
    src_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    [ -f "${src_dir}/main.py" ] || die "main.py nao encontrado em ${src_dir} (rode o install.sh de dentro do projeto)."
    [ -f "${src_dir}/requirements.txt" ] || die "requirements.txt nao encontrado em ${src_dir}."

    log "Instalando codigo em ${INSTALL_DIR} ..."
    mkdir -p "${INSTALL_DIR}"
    # copia apenas os arquivos do projeto (nao copia .venv/spool antigos)
    local f
    for f in main.py config.py relay.py tui.py login_guard.py test_e2e.py test_webui.py README.md \
             webui.py web_launcher.py sendmail_local.py mailq_local.py test_hardening.py \
             test_fixes.py test_relay_bugs.py test_tui.py i18n.py requirements.txt email-relay.service email-relay-web.service install.sh modelo-conta-oauth2.txt \
             LICENSE CITATION.cff CONTRIBUTING.md SECURITY.md CHANGELOG.md \
             scripts/publish_site.sh; do
        if [ -f "${src_dir}/${f}" ]; then
            install -m 0644 "${src_dir}/${f}" "${INSTALL_DIR}/${f}"
        fi
    done
    chmod +x "${INSTALL_DIR}/install.sh" || true
    [ -f "${INSTALL_DIR}/sendmail_local.py" ] && chmod 0755 "${INSTALL_DIR}/sendmail_local.py" || true
    [ -f "${INSTALL_DIR}/mailq_local.py" ] && chmod 0755 "${INSTALL_DIR}/mailq_local.py" || true
    [ -f "${INSTALL_DIR}/web_launcher.py" ] && chmod 0755 "${INSTALL_DIR}/web_launcher.py" || true
    if [ -f "${src_dir}/scripts/relay" ]; then
        mkdir -p "${INSTALL_DIR}/scripts"
        install -m 0755 "${src_dir}/scripts/relay" "${INSTALL_DIR}/scripts/relay"
    fi
    if [ -f "${src_dir}/scripts/publish_site.sh" ]; then
        mkdir -p "${INSTALL_DIR}/scripts"
        install -m 0755 "${src_dir}/scripts/publish_site.sh" "${INSTALL_DIR}/scripts/publish_site.sh"
    fi
    rm -rf "${INSTALL_DIR}/idle"
    cp -R "${src_dir}/idle" "${INSTALL_DIR}/idle"
    # documentacao e licenca acompanham a instalacao
    if [ -d "${src_dir}/docs" ]; then
        rm -rf "${INSTALL_DIR}/docs"
        cp -R "${src_dir}/docs" "${INSTALL_DIR}/docs"
    fi
    # catálogos de idioma (traduções padrão; os ajustes do administrador
    # ficam em ${CONFIG_DIR}/locales/)
    if [ -d "${src_dir}/locales" ]; then
        rm -rf "${INSTALL_DIR}/locales"
        cp -R "${src_dir}/locales" "${INSTALL_DIR}/locales"
        chmod -R a+rX "${INSTALL_DIR}/locales"
    fi
    if [ -f "${src_dir}/LICENSE" ]; then
        install -m 0644 "${src_dir}/LICENSE" "${INSTALL_DIR}/LICENSE"
    fi

    if [ ! -x "${INSTALL_DIR}/.venv/bin/python" ] || [ "${REINSTALL}" -eq 1 ]; then
        log "Criando venv em ${INSTALL_DIR}/.venv ..."
        python3 -m venv "${INSTALL_DIR}/.venv" || die "Falha ao criar o venv (instale python3-venv: sudo apt install python3-venv)."
        log "Instalando dependencias (cryptography, streamlit) ..."
        "${INSTALL_DIR}/.venv/bin/pip" install --quiet --upgrade pip \
            || warn "Nao foi possivel atualizar o pip; seguindo com o atual."
        "${INSTALL_DIR}/.venv/bin/pip" install --quiet -r "${INSTALL_DIR}/requirements.txt" \
            || die "Falha ao instalar cryptography no venv (verifique a rede/pip)."
    else
        # venv existente: garante as dependencias atuais (ex.: streamlit novo)
        log "Atualizando dependencias do venv ..."
        "${INSTALL_DIR}/.venv/bin/pip" install --quiet -r "${INSTALL_DIR}/requirements.txt" \
            || warn "Nao foi possivel atualizar as dependencias (verifique a rede/pip)."
    fi
    "${INSTALL_DIR}/.venv/bin/python" -c "import cryptography" \
        || die "cryptography nao importavel no venv."
    # codigo pertence ao root: o servico (e a web) nao conseguem altera-lo
    chown -R root:root "${INSTALL_DIR}"
    chmod -R go-w "${INSTALL_DIR}"
    chmod 0755 "${INSTALL_DIR}"
}

check_python() {
    command -v python3 >/dev/null 2>&1 || die "python3 nao encontrado no PATH."
    local ver
    ver="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
    python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" \
        || die "Python >= ${MIN_PYTHON} necessario (encontrado: ${ver})."
}

init_config() {
    mkdir -p "${CONFIG_DIR}/spool/new" "${CONFIG_DIR}/spool/cur" "${CONFIG_DIR}/spool/dead"
    if [ ! -f "${CONFIG_DIR}/config.json" ]; then
        log "Gerando ${CONFIG_DIR}/config.json (SMTP em ${HOST}:${PORT}, web em ${WEB_HOST}:${WEB_PORT}) ..."
        cat > "${CONFIG_DIR}/config.json" <<EOF
{
  "listen_host": "${HOST}",
  "listen_port": ${PORT},
  "web_listen_host": "${WEB_HOST}",
  "web_listen_port": ${WEB_PORT},
  "max_message_size_mb": 25,
  "max_attempts": 8,
  "language": "${LANGUAGE_CODE}",
  "accounts": []
}
EOF
    else
        log "Mantendo config existente ${CONFIG_DIR}/config.json."
        # so altera o que foi passado na linha de comando
        "${INSTALL_DIR}/.venv/bin/python" - "${CONFIG_DIR}/config.json" \
            "${HOST_SET}" "${PORT_SET}" "${WEB_HOST_SET}" "${WEB_PORT_SET}" <<'PYEOF'
import json, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
keys = ("listen_host", "listen_port", "web_listen_host", "web_listen_port")
for key, value in zip(keys, sys.argv[2:]):
    if value:
        data[key] = int(value) if key.endswith("port") else value
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
PYEOF
    fi
    chown -R "${SERVICE_USER}:${SERVICE_USER}" "${CONFIG_DIR}"
    chmod 0750 "${CONFIG_DIR}"
    chmod 0600 "${CONFIG_DIR}/config.json"
    # a chave dos segredos e criada pelo app na primeira escrita, ja com 0600;
    # se ja existir, garante a permissao.
    if [ -f "${CONFIG_DIR}/secret.key" ]; then
        chown "${SERVICE_USER}:${SERVICE_USER}" "${CONFIG_DIR}/secret.key"
        chmod 0600 "${CONFIG_DIR}/secret.key"
    fi
}

setup_security() {
    # fila de entrega local usada quando o daemon esta parado: qualquer usuario
    # grava, so o servico lista (modo 1733)
    install -d -m 1733 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${DROP_DIR}"
    "${INSTALL_DIR}/.venv/bin/python" - "${CONFIG_DIR}/config.json" "${HTTPS}" <<'PYEOF'
import json, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
data["web_https"] = sys.argv[2] == "1"
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
PYEOF
    if [ "${HTTPS}" -eq 1 ] && [ ! -f "${CONFIG_DIR}/web.crt" ] && command -v openssl >/dev/null 2>&1; then
        log "Gerando certificado autoassinado para a tela web ..."
        openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=$(hostname)" \
            -keyout "${CONFIG_DIR}/web.key" -out "${CONFIG_DIR}/web.crt" >/dev/null 2>&1 \
            || warn "Falha ao gerar o certificado; a tela ficara em HTTP."
    fi
    if ! grep -q '"web_password": *"scrypt' "${CONFIG_DIR}/config.json"; then
        WEB_PASSWORD_MSG="$(EMAIL_RELAY_CONFIG="${CONFIG_DIR}/config.json" \
            "${INSTALL_DIR}/.venv/bin/python" "${INSTALL_DIR}/main.py" web password --random)"
    fi
    chown -R "${SERVICE_USER}:${SERVICE_USER}" "${CONFIG_DIR}"
    chmod 0600 "${CONFIG_DIR}/config.json"
    [ ! -f "${CONFIG_DIR}/web.key" ] || chmod 0600 "${CONFIG_DIR}/web.key"
    # comando unico de administracao, sempre como o usuario do servico
    cat > /usr/local/sbin/email-relay <<EOFW
#!/bin/sh
export EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json
if [ "\$1" = "web" ] && [ "\$2" != "password" ]; then
    exec ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py "\$@"
fi
exec runuser -u ${SERVICE_USER} -- ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py "\$@"
EOFW
    chmod 0755 /usr/local/sbin/email-relay
    # atalho curto: `relay ui`, `relay validate CONTA`, ... (funciona com ou sem sudo)
    if [ -f "${INSTALL_DIR}/scripts/relay" ]; then
        install -m 0755 "${INSTALL_DIR}/scripts/relay" /usr/local/bin/relay
    fi
}

# guarda o sendmail do Postfix (dpkg-divert) para o --uninstall devolver
link_sendmail() {
    if [ -L /usr/sbin/sendmail ] && [ "$(readlink /usr/sbin/sendmail)" = "/usr/local/sbin/sendmail-relay" ]; then
        rm -f /usr/sbin/sendmail
    fi
    if command -v dpkg-divert >/dev/null 2>&1; then
        dpkg-divert --local --rename --divert /usr/sbin/sendmail.distrib --add /usr/sbin/sendmail >/dev/null
    elif [ -e /usr/sbin/sendmail ] && [ ! -e /usr/sbin/sendmail.distrib ]; then
        mv /usr/sbin/sendmail /usr/sbin/sendmail.distrib
    fi
    ln -sfn /usr/local/sbin/sendmail-relay /usr/sbin/sendmail
}

install_rsyslog() {
    # Logs do relay no /var/log/mail.log via rsyslog (facility mail), como o Postfix.
    # Caminho: stderr do servico -> journal (SyslogIdentifier=email-relay,
    # SyslogFacility=mail na unit) -> journald ForwardToSyslog -> rsyslog.
    # A regra casa programa E facility, e o 'stop' impede duplicar no
    # /var/log/syslog generico. Nao usar SysLogHandler para /dev/log: o
    # journald nao repassa mensagens do transporte syslog ao rsyslog.
    if ! command -v rsyslogd >/dev/null 2>&1; then
        log "rsyslog nao encontrado; tentando instalar (apt) ..."
        if command -v apt-get >/dev/null 2>&1; then
            apt-get update -qq >/dev/null 2>&1 || true
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq rsyslog >/dev/null 2>&1 || true
        fi
    fi
    if ! command -v rsyslogd >/dev/null 2>&1; then
        warn "rsyslog indisponivel neste sistema; logs seguem apenas no journal (journalctl -u email-relay)."
        return 0
    fi
    local rule="/etc/rsyslog.d/30-email-relay.conf"
    log "Instalando regra do rsyslog em ${rule} (facility mail -> /var/log/mail.log) ..."
    cat > "${rule}" <<'EOFR'
# Email Relay: copia dos logs do relay no mail.log, como o Postfix.
# Chegam aqui via journald (ForwardToSyslog) com tag email-relay e
# facility mail (SyslogIdentifier/SyslogFacility na unit do servico).
# O stop impede a duplicacao no /var/log/syslog generico.
if $programname == 'email-relay' and $syslogfacility == '2' then {
    action(type="omfile" file="/var/log/mail.log" createDirs="on"
           fileCreateMode="0640" dirCreateMode="0755"
           ioBufferSize="64k" flushOnTXEnd="on" asyncWriting="off")
    stop
}
EOFR
    chmod 0644 "${rule}"
    rsyslogd -N1 >/dev/null 2>&1 || warn "rsyslogd -N1 reportou problema na config; verifique com: rsyslogd -N1"
    if systemctl is-active --quiet rsyslog; then
        systemctl restart rsyslog || warn "Falha ao reiniciar o rsyslog."
    else
        systemctl enable --now rsyslog >/dev/null 2>&1 || warn "Nao foi possivel iniciar o rsyslog."
    fi
    # O rsyslog roda como usuario 'syslog' (padrao Ubuntu): o mail.log
    # precisa ser dele, senao a action suspende e nada e gravado.
    touch /var/log/mail.log 2>/dev/null || true
    if id syslog >/dev/null 2>&1; then
        chown syslog:adm /var/log/mail.log 2>/dev/null || true
    fi
    chmod 0640 /var/log/mail.log 2>/dev/null || true
    log "Logs do relay tambem em /var/log/mail.log (facility mail)."
}

install_unit() {
    log "Instalando unit ${UNIT_PATH} ..."
    cat > "${UNIT_PATH}" <<EOF
[Unit]
Description=Email Relay (SMTP ${HOST}:${PORT} -> Microsoft 365 / Google / SMTP)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
Environment=EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json
ExecStart=${INSTALL_DIR}/.venv/bin/python main.py run
Restart=on-failure
RestartSec=3
# Permite escutar na porta 25 (privilegiada) como usuario nao-root.
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
UMask=0077
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
ReadWritePaths=${CONFIG_DIR} -${DROP_DIR}
StandardOutput=journal
StandardError=journal
# Tag/facility dos logs no journal: o journald encaminha ao rsyslog
# (ForwardToSyslog) e a regra instalada grava a copia em /var/log/mail.log.
SyslogIdentifier=email-relay
SyslogFacility=mail

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "${UNIT_PATH}"
    systemctl daemon-reload || die "systemctl daemon-reload falhou."
}

WEB_UNIT_NAME="email-relay-web.service"
WEB_UNIT_PATH="/etc/systemd/system/${WEB_UNIT_NAME}"

install_web_unit() {
    # A escuta (host/porta) vem de web_listen_host/web_listen_port no
    # config.json, lidos pelo web_launcher.py — a aba Rede da web altera
    # esses valores e reinicia o servico, sem editar esta unit.
    log "Instalando unit web ${WEB_UNIT_PATH} (Streamlit via web_launcher.py, padrao ${WEB_HOST}:${WEB_PORT}) ..."
    cat > "${WEB_UNIT_PATH}" <<EOF
[Unit]
Description=Email Relay - interface web (Streamlit, porta ${WEB_PORT})
After=network-online.target ${UNIT_NAME}
Wants=network-online.target
# Limita reinícios seguidos (config quebrada não gira em fio quente).
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}
Environment=EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json
ExecStart=${INSTALL_DIR}/.venv/bin/python web_launcher.py
Restart=on-failure
RestartSec=3
# Endurecimento da tela. NoNewPrivileges NAO entra: a aba Rede usa o sudoers
# restrito (restart/stop/start dos dois servicos) instalado por este script.
# ReadWritePaths: sem ele, ProtectSystem=strict deixa /etc somente leitura e
# a tela nao grava config, idioma, senha, contas nem traducoes (erro EROFS).
ProtectSystem=strict
ReadWritePaths=${CONFIG_DIR} -${DROP_DIR}
ProtectHome=true
PrivateTmp=true
UMask=0077
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
StandardOutput=journal
StandardError=journal
SyslogIdentifier=email-relay-web
SyslogFacility=mail

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "${WEB_UNIT_PATH}"
    systemctl daemon-reload || die "systemctl daemon-reload falhou."
}

install_web_sudoers() {
    # Permite que a aba Rede reinicie/pause os DOIS servicos pela tela.
    # Regra minima: somente restart/stop/start destes dois units, sem senha,
    # executado como o usuario do servico (sem virar root).
    # Sem isto, os botoes de servico da web falham e o erro e mostrado na tela.
    local sysctl_bin
    sysctl_bin="$(command -v systemctl || echo /usr/bin/systemctl)"
    log "Instalando sudoers restrito ${SUDOERS_PATH} (aba Rede pode reiniciar os servicos) ..."
    cat > "${SUDOERS_PATH}" <<EOFSUDO
# Email Relay: a interface web (usuario ${SERVICE_USER}) pode apenas
# reiniciar/parar/iniciar os dois servicos do relay — nada mais.
# Gerado pelo install.sh; remova com --uninstall.
${SERVICE_USER} ALL=(root) NOPASSWD: ${sysctl_bin} restart ${UNIT_NAME}, ${sysctl_bin} stop ${UNIT_NAME}, ${sysctl_bin} start ${UNIT_NAME}, ${sysctl_bin} restart ${WEB_UNIT_NAME}, ${sysctl_bin} stop ${WEB_UNIT_NAME}, ${sysctl_bin} start ${WEB_UNIT_NAME}, ${sysctl_bin} restart --no-block ${WEB_UNIT_NAME}, ${sysctl_bin} stop --no-block ${WEB_UNIT_NAME}
EOFSUDO
    chmod 0440 "${SUDOERS_PATH}"
    if ! visudo -cf "${SUDOERS_PATH}" >/dev/null 2>&1; then
        warn "sudoers ${SUDOERS_PATH} invalido; removendo (botoes de servico da web nao funcionarao)."
        rm -f "${SUDOERS_PATH}"
        return 0
    fi
    # sudo so aceita a regra se o sudoers.d nao tiver erro global.
    if ! sudo -n true >/dev/null 2>&1; then
        warn "sudo -n falhou apos instalar o sudoers; verifique com: sudo visudo -c"
    fi
    log "sudoers web instalado (restart/stop/start de email-relay e email-relay-web)."
}

start_web_service() {
    systemctl enable "${WEB_UNIT_NAME}" >/dev/null 2>&1 || true
    systemctl restart "${WEB_UNIT_NAME}" || warn "Falha ao iniciar ${WEB_UNIT_NAME}. Veja: journalctl -u ${WEB_UNIT_NAME} -xe"

    for _ in $(seq 1 15); do
        if systemctl is-active --quiet "${WEB_UNIT_NAME}"; then
            break
        fi
        sleep 1
    done
    if systemctl is-active --quiet "${WEB_UNIT_NAME}"; then
        log "Servico web ${WEB_UNIT_NAME} ativo (escuta conforme web_listen_host/web_listen_port do config; padrao ${WEB_HOST}:${WEB_PORT})."
    else
        warn "Servico web nao ficou ativo. Veja: journalctl -u ${WEB_UNIT_NAME} -xe"
    fi
}

install_sendmail() {
    # mail (GNU mailutils) + /usr/sbin/sendmail compativel entregando no relay
    # local (via 127.0.0.1:${PORT}). E o caminho que mail e scripts usam.
    # Nao instala Postfix: o shim sendmail_local.py faz a entrega via SMTP local.
    # Tambem instala o mailq local: o /usr/bin/mailq do Postfix e um symlink
    # para /usr/sbin/sendmail, entao sem isto `mailq` cairia no shim de envio
    # e travaria lendo o stdin. O mailq-relay lista a fila real (spool).
    if [ ! -f "${INSTALL_DIR}/sendmail_local.py" ]; then
        warn "sendmail_local.py nao encontrado; pulando shim de sendmail/mail."
        return 0
    fi
    log "Instalando sendmail local (entrega via relay em 127.0.0.1:${PORT}) ..."
    install -m 0755 "${INSTALL_DIR}/sendmail_local.py" /usr/local/sbin/sendmail-relay
    # /usr/sbin/sendmail pode ser arquivo do Postfix: substitui por symlink.
    link_sendmail
    if [ -f "${INSTALL_DIR}/mailq_local.py" ]; then
        install -m 0755 "${INSTALL_DIR}/mailq_local.py" /usr/local/sbin/mailq-relay
        # /usr/local/sbin precede /usr/bin no PATH padrao: este mailq vence
        # o do Postfix sem alterar o binario dele.
        ln -sf /usr/local/sbin/mailq-relay /usr/local/sbin/mailq
        log "mailq local instalado (/usr/local/sbin/mailq -> fila do relay)."
    else
        warn "mailq_local.py nao encontrado; 'mailq' pode cair no shim de envio."
    fi
    if ! command -v mail >/dev/null 2>&1; then
        log "mail nao encontrado; tentando instalar mailutils (apt, sem Postfix como MTA) ..."
        if command -v apt-get >/dev/null 2>&1; then
            apt-get update -qq >/dev/null 2>&1 || true
            # sem "recommends" para o apt nao trazer outro MTA junto
            DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends mailutils >/dev/null 2>&1 || true
            link_sendmail
        fi
    fi
    mkdir -p /etc/mailutils
    printf 'sendmail:/usr/sbin/sendmail\n' > /etc/mailutils/mailutils.conf
    if command -v mail >/dev/null 2>&1; then
        log "Comando 'mail' disponivel e configurado para o relay local."
    else
        warn "'mail' nao disponivel apos a instalacao; sendmail local esta ativo."
    fi
    if command -v mailq >/dev/null 2>&1; then
        log "Comando 'mailq' disponivel (fila do relay): $(command -v mailq)"
    else
        warn "'mailq' nao esta no PATH apos a instalacao."
    fi
}

port_in_use_by_other() {
    # retorna 0 (verdadeiro) se algo escuta na porta e nao e o nosso servico
    if command -v ss >/dev/null 2>&1; then
        local holders
        holders="$(ss -ltnp 2>/dev/null | awk -v p=":${PORT}\$" '$0 ~ p {print}' || true)"
        [ -n "${holders}" ] || return 1
        if grep -q "email-relay\|main.py" <<< "${holders}"; then
            return 1
        fi
        return 0
    fi
    return 1
}

stop_postfix() {
    if [ "${STOP_POSTFIX}" -ne 1 ]; then
        log "Postfix nao sera tocado (--no-stop-postfix)."
        return 0
    fi
    if systemctl list-unit-files postfix.service >/dev/null 2>&1 \
       && systemctl cat postfix.service >/dev/null 2>&1; then
        log "Parando e desabilitando o Postfix local (libera a porta ${PORT}) ..."
        systemctl disable --now postfix.service postfix@-.service 2>/dev/null || true
        # alguns sistemas usam o alias "postfix" sem .service completo
        systemctl disable --now postfix 2>/dev/null || true
    else
        log "Postfix nao detectado como servico; nada a parar."
    fi
}

start_service() {
    systemctl enable "${UNIT_NAME}" >/dev/null 2>&1 || true
    systemctl restart "${UNIT_NAME}" || die "Falha ao iniciar ${UNIT_NAME}. Veja: journalctl -u ${UNIT_NAME} -xe"

    for _ in $(seq 1 15); do
        if systemctl is-active --quiet "${UNIT_NAME}"; then
            break
        fi
        sleep 1
    done
    systemctl is-active --quiet "${UNIT_NAME}" \
        || die "Servico nao ficou ativo. Veja: journalctl -u ${UNIT_NAME} -xe"
    log "Servico ${UNIT_NAME} ativo."
}

smoke_test() {
    read -r HOST PORT < <("${INSTALL_DIR}/.venv/bin/python" -c '
import json,sys
d=json.load(open(sys.argv[1]))
h=d.get("listen_host","0.0.0.0")
print("127.0.0.1" if h in ("0.0.0.0","::","") else h, d.get("listen_port",25))' "${CONFIG_DIR}/config.json")
    log "Testando entrega local em ${HOST}:${PORT} ..."
    # o bind pode demorar alguns instantes apos o start: tenta por ate ~15s

    for _ in $(seq 1 15); do
        if "${INSTALL_DIR}/.venv/bin/python" - "${HOST}" "${PORT}" <<'PYEOF'
import smtplib, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    with smtplib.SMTP(host, port, timeout=5) as s:
        code, _ = s.ehlo()
        if code != 250:
            sys.exit(1)
except Exception:
    sys.exit(1)
PYEOF
        then
            log "Smoke test OK: relay respondendo em ${HOST}:${PORT}."
            return 0
        fi
        sleep 1
    done
    warn "Smoke test falhou em ${HOST}:${PORT} apos 15s. Verifique com:"
    warn "  journalctl -u ${UNIT_NAME} -f"
    warn "  sudo -u ${SERVICE_USER} env EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py status"
    return 1
}

print_next_steps() {
    cat <<EOF

[email-relay] Instalacao concluida.
${WEB_PASSWORD_MSG:-Senha da web: mantida (troque com: sudo email-relay web password)}
Tela web: https://<IP-da-maquina>:${WEB_PORT} (certificado autoassinado; http se usou --no-https)

Proximos passos:
  1) Abra a interface web (Streamlit) e cadastre a(s) conta(s):
       https://127.0.0.1:${WEB_PORT}  (nesta maquina)
       https://<IP-da-maquina>:${WEB_PORT}  (rede local)
     (abas Contas/Fila/Importar/Rede; Validar e Enviar teste ficam la dentro.
      Na aba Rede voce restringe as portas 25/8501 a 127.0.0.1 ou volta
      para a rede local, e liga/desliga os servicos pela tela.
      A tela em modo texto continua: main.py ui, com F2/F3/F4.)
  2) Alternativa em modo texto / linha de comando:
       sudo -u ${SERVICE_USER} env EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json \\
         ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py ui
     (a interface curses pede TTY; segredos sao gravados criptografados.)
  3) Valide pela linha de comando, se preferir:
       sudo -u ${SERVICE_USER} env EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json \\
         ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py validate
  4) As aplicacoes continuam apontando para localhost:25, sem usuario/senha/TLS.
     Outras maquinas da rede podem usar <IP-da-maquina>:25 (aba Rede).
     'mail' e /usr/sbin/sendmail (scripts) ja entregam no relay local.
  5) Logs: journalctl -u ${UNIT_NAME} -f  e  /var/log/mail.log (rsyslog, facility mail)
     Fila:  main.py flush (entrega imediata) | main.py purge (limpar) | main.py retry ID
     Status/fila: sudo -u ${SERVICE_USER} env EMAIL_RELAY_CONFIG=${CONFIG_DIR}/config.json \\
       ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/main.py status

Para voltar ao Postfix: sudo ./install.sh --uninstall
EOF
}

do_uninstall() {
    require_root
    if have_systemd; then
        log "Parando e desabilitando ${UNIT_NAME} ..."
        systemctl disable --now "${UNIT_NAME}" 2>/dev/null || true
        log "Parando e desabilitando ${WEB_UNIT_NAME} ..."
        systemctl disable --now "${WEB_UNIT_NAME}" 2>/dev/null || true
        rm -f "${UNIT_PATH}"
        rm -f "${WEB_UNIT_PATH}"
        systemctl daemon-reload 2>/dev/null || true
    fi
    if [ -f "${SUDOERS_PATH}" ]; then
        rm -f "${SUDOERS_PATH}"
        log "sudoers da web removido (${SUDOERS_PATH})."
    fi
    rm -rf "${INSTALL_DIR}"
    log "Programa removido de ${INSTALL_DIR}."
    rm -f /usr/local/sbin/email-relay /usr/local/bin/relay
    # Remove o shim de sendmail apenas se ele for o nosso (nao toca em Postfix real).
    if [ -L /usr/sbin/sendmail ] && [ "$(readlink /usr/sbin/sendmail)" = "/usr/local/sbin/sendmail-relay" ]; then
        rm -f /usr/sbin/sendmail /usr/local/sbin/sendmail-relay
        if command -v dpkg-divert >/dev/null 2>&1; then
            dpkg-divert --local --rename --remove /usr/sbin/sendmail >/dev/null || true
        elif [ -e /usr/sbin/sendmail.distrib ]; then
            mv /usr/sbin/sendmail.distrib /usr/sbin/sendmail
        fi
        [ -e /usr/sbin/sendmail ] || warn "Sem copia do sendmail original; rode: apt-get install --reinstall postfix"
        rm -f /etc/mailutils/mailutils.conf
        log "Shim sendmail local removido."
    fi
    # Remove o mailq local apenas se ele for o nosso (nao toca no do Postfix).
    if [ -L /usr/local/sbin/mailq ] && [ "$(readlink /usr/local/sbin/mailq)" = "/usr/local/sbin/mailq-relay" ]; then
        rm -f /usr/local/sbin/mailq /usr/local/sbin/mailq-relay
        log "mailq local removido."
    fi
    if [ -f /etc/rsyslog.d/30-email-relay.conf ]; then
        rm -f /etc/rsyslog.d/30-email-relay.conf
        log "Regra do rsyslog removida (o /var/log/mail.log foi mantido)."
        if have_systemd && systemctl is-active --quiet rsyslog; then
            systemctl restart rsyslog 2>/dev/null || true
        fi
    fi
    if [ "${PURGE}" -eq 1 ]; then
        rm -rf "${CONFIG_DIR}"
        log "Config, chave e fila removidos de ${CONFIG_DIR} (--purge)."
    else
        log "Mantidos ${CONFIG_DIR} (config, secret.key e spool). Use --purge para apagar."
    fi
    if systemctl list-unit-files postfix.service >/dev/null 2>&1 \
       && systemctl cat postfix.service >/dev/null 2>&1; then
        log "Reabilitando o Postfix local ..."
        systemctl enable --now postfix.service 2>/dev/null || true
    fi
    log "Desinstalacao concluida."
}

main() {
    if [ "${UNINSTALL}" -eq 1 ]; then
        do_uninstall
        return 0
    fi
    require_root
    have_systemd || die "systemd nao detectado (/run/systemd/system ausente). Use a instalacao manual (porta alta)."
    check_python
    ensure_service_user

    # Se o nosso servico ja estiver rodando, para antes de trocar os arquivos.
    if systemctl is-active --quiet "${UNIT_NAME}" 2>/dev/null; then
        log "Servico ja ativo; parando para atualizar os arquivos ..."
        systemctl stop "${UNIT_NAME}" || true
    fi

    install_code
    init_config
    setup_security
    stop_postfix
    install_rsyslog
    install_unit
    install_web_unit
    install_web_sudoers
    install_sendmail

    if port_in_use_by_other; then
        warn "Algo ainda escuta na porta ${PORT} (nao e o email-relay). O servico pode falhar ao subir."
        warn "Verifique com: ss -ltnp | grep :${PORT}"
    fi

    if [ "${START_SERVICE}" -eq 1 ]; then
        start_service
        smoke_test
        start_web_service
    else
        log "Servicos nao iniciados (--no-start). Inicie com: systemctl enable --now ${UNIT_NAME} ${WEB_UNIT_NAME}"
    fi
    print_next_steps
}

main "$@"
