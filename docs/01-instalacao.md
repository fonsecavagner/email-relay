<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 01 — Instalação

O Email Relay roda em Linux com Python 3.10+ e systemd. Há dois caminhos de
instalação: o **instalador de sistema** (recomendado, escuta na porta 25 como
um Postfix local) e a **instalação manual** (porta alta, para desenvolvimento
ou máquinas sem systemd).

## Requisitos

- Linux (testado no Ubuntu 24.04) com `systemd`, para a instalação de serviço;
- Python 3.10 ou superior e `python3-venv`;
- Acesso à rede para o provedor de e-mail (Microsoft 365/Google/SMTP) nas
  portas 587 ou 465 de saída;
- Para a instalação na porta 25: permissão de `root` (`sudo`) — o instalador
  pede isso uma única vez.

## Instalação como serviço (porta 25)

```bash
tar xzf email-relay.tar.gz
cd email-relay
sudo ./install.sh
```

O que o `install.sh` faz, nesta ordem:

1. Cria o usuário de serviço **`emailrelay`** (sem login, sem home interativa);
2. Para e desabilita o **Postfix** local, liberando a porta 25
   (use `--no-stop-postfix` para pular esta etapa);
3. Copia o código para **`/opt/email-relay`** e cria um venv em
   `/opt/email-relay/.venv`, instalando a única dependência
   (`cryptography`);
4. Gera **`/etc/email-relay/config.json`** escutando em `0.0.0.0:25` (SMTP) e
   `0.0.0.0:8501` (web) — localhost **e** IP da rede local —, junto
   de `secret.key` (quando criada) e do spool `new/`, `cur/`, `dead/` — tudo
   de posse do usuário `emailrelay`, com permissões restritivas;
5. Instala a unit **`email-relay.service`** em `/etc/systemd/system/`, com
   `AmbientCapabilities=CAP_NET_BIND_SERVICE` — é isso que permite escutar na
   porta privilegiada 25 **sem rodar como root**;
6. Instala a regra do **rsyslog** (`/etc/rsyslog.d/30-email-relay.conf`) que
   grava a cópia dos logs do relay (facility `mail`) em **`/var/log/mail.log`**,
   como o Postfix — sem duplicar no `/var/log/syslog` genérico. Se o rsyslog
   não existir, o instalador tenta instalá-lo via `apt`; sem ele, os logs
   seguem apenas no journal;
7. Instala a **interface web** (`email-relay-web.service`, Streamlit em
   `https://127.0.0.1:8501` e no IP da rede local) como serviço separado —
   pode ser desligada sem afetar o daemon da porta 25. A unit executa
   `web_launcher.py`, que lê o bind do `config.json`; o instalador também
   deixa um **sudoers restrito** (`/etc/sudoers.d/email-relay-web`, só
   `restart`/`stop`/`start` das duas units) para a aba **Configurações** poder
   ligar/desligar a exposição na rede e reiniciar os serviços pela tela;
8. Instala o **`sendmail` local** (`/usr/sbin/sendmail` →
   `/usr/local/sbin/sendmail-relay`) e configura o comando `mail` para
   entregar neste relay, para `mail` e scripts funcionarem sem
   instalar Postfix. Também instala o **`mailq` local**
   (`/usr/local/sbin/mailq` → `mailq-relay`, que lista a fila real do
   relay) — sem isso, o `mailq` do Postfix (symlink para o `sendmail`)
   cairia no shim de envio e travaria lendo o stdin;
9. Habilita e inicia os serviços e roda um **smoke test** SMTP em `127.0.0.1:25`.

Ao terminar, nenhuma aplicação local precisa mudar: quem apontava para o
Postfix em `localhost:25` continua apontando para o mesmo lugar. Outras
máquinas da rede local podem usar `<IP-da-máquina>:25` e `<IP>:8501`
(escuta em `0.0.0.0` por padrão; para restringir só a esta máquina, use a
aba **Configurações** da web ou `--host 127.0.0.1 --web-host 127.0.0.1`).

### Opções do instalador

| Opção | Efeito |
|---|---|
| `--port N` | Porta de escuta (padrão: `25`) |
| `--host ENDEREÇO` | Endereço de escuta SMTP (padrão: `0.0.0.0` = localhost + rede local; `127.0.0.1` = só esta máquina) |
| `--web-host ENDEREÇO` | Endereço de escuta da web (padrão: `0.0.0.0`) |
| `--web-port N` | Porta da interface web (padrão: `8501`) |
| `--language CÓDIGO` | Idioma inicial da interface (`pt-BR`, `en`, `es`, `zh-Hans`; padrão: `pt-BR`) — só vale para um config novo |
| `--no-stop-postfix` | Não para/desabilita o Postfix (útil para testar lado a lado numa porta alta) |
| `--no-start` | Instala, mas não inicia o serviço |
| `--reinstall` | Recria o venv do zero |
| `--uninstall` | Remove serviço e programa, **mantém** config, chave e fila; reabilita o Postfix |
| `--uninstall --purge` | Remove também `/etc/email-relay` (config, `secret.key`, spool) |
| `-h`, `--help` | Mostra a ajuda |

Rodar o instalador de novo **atualiza o código preservando**
`config.json`, `secret.key` e o spool — é o caminho seguro de upgrade:

```bash
cd /caminho/para/email-relay      # onde você clonou o repositório
git pull
sudo ./install.sh                 # copia o código novo e reinicia o serviço
relay status                      # confere (novo comando curto, ver seção 02)
```

O instalador também copia os catálogos de tradução para
`/opt/email-relay/locales/` (idioma de origem `pt-BR.json` + `en`, `es`,
`zh-Hans`). Os textos ajustados pelo administrador ficam fora do código, em
`/etc/email-relay/locales/` (um arquivo por idioma), e são preservados na
atualização. Para trocar o idioma depois: `sudo email-relay language en` ou
o seletor da tela web.

Se a tela `relay ui` (ou `sudo email-relay ui`) ainda mostrar a versão
antiga, é porque o `/opt/email-relay` não foi atualizado: rode o
`install.sh` acima (ou baixe o `.zip` da versão e rode o `install.sh` de
dentro dele).

> **Atenção:** o instalador para o Postfix antes de subir o relay. Se o
> relay ainda não tiver nenhuma conta cadastrada, os e-mails das aplicações
> serão aceitos e ficarão na fila (não se perdem), mas só serão entregues
> depois que você cadastrar uma conta. O fluxo prudente é: importar/validar
> a conta primeiro (seção 03) e instalar depois — ou instalar com
> `--no-start`, cadastrar a conta e iniciar o serviço.

## Instalação manual (sem serviço)

Para desenvolvimento ou depuração, sem systemd e sem porta privilegiada:

```bash
cd email-relay
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py ui     # configura as contas (tela em modo texto)
.venv/bin/python main.py run    # inicia o relay (porta do config.json)
```

Sem o serviço, a porta padrão 25 exige rodar como root ou com
`CAP_NET_BIND_SERVICE`; para testes locais, mude `listen_port` no
`config.json` para uma porta alta (ex.: 2525) e aponte a aplicação de teste
para ela.

## Verificar a instalação

```bash
systemctl status email-relay
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py status
ss -ltnp | grep :25        # deve mostrar 0.0.0.0:25 escutando (localhost + rede)
journalctl -u email-relay -f
sudo tail -f /var/log/mail.log   # copia dos logs via rsyslog (facility mail)
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8501/   # interface web (localhost)
curl -sk -o /dev/null -w '%{http_code}\n' https://<IP-da-maquina>:8501/  # interface web (rede local)
command -v mail; ls -la /usr/sbin/sendmail   # mail + sendmail (scripts) -> relay
command -v mailq; sudo mailq                # fila do relay (precisa de sudo/leitura do spool)
```

## Desinstalar / voltar ao Postfix

```bash
sudo ./install.sh --uninstall          # mantém config e fila
sudo ./install.sh --uninstall --purge  # apaga tudo, inclusive segredos
```

O `--uninstall` para e desabilita os serviços (relay **e** web), remove as
units, o sudoers da web (`/etc/sudoers.d/email-relay-web`), o `mailq`
local (`/usr/local/sbin/mailq*`, só se for o nosso) e
`/opt/email-relay`, remove o shim de `sendmail` local (só se for o
nosso), remove a regra do rsyslog (reiniciando o rsyslog; o
`/var/log/mail.log` é mantido) e **reabilita o Postfix** se ele existir no
sistema.
