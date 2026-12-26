<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 02 — Uso

O Email Relay é um servidor SMTP **local** de saída: as aplicações da máquina
entregam as mensagens nele (como entregariam a um Postfix local) e ele as
encaminha ao provedor configurado — Microsoft 365, Google ou SMTP
personalizado — com senha ou OAuth2.

```
Aplicações locais/rede ──SMTP (sem auth, sem TLS)──▶ 0.0.0.0:25 (relay.py)
                                                    │ grava no spool (disco)
                                                    ▼
                                               Worker com retry
                                                    │
            ┌───────────────────────────────────────┼───────────────────────────────────────┐
            ▼                                       ▼                                       ▼
 smtp.office365.com:587                 smtp.gmail.com:587                  seu SMTP:587/465/25
 (STARTTLS, senha ou XOAUTH2)           (STARTTLS, senha de app ou XOAUTH2)
```

## Como as aplicações devem enviar

Como o relay escuta na **porta 25** — a mesma do Postfix local —, as
aplicações que já apontavam para o Postfix **não precisam mudar nada**. Por
padrão a escuta é `0.0.0.0` (esta máquina **e** IP da rede local); para
restringir só a esta máquina, use a aba **Configurações** da interface web.
Configuração esperada de qualquer aplicação:

| Campo | Valor |
|---|---|
| Host | `127.0.0.1` (ou `localhost`) nesta máquina; `<IP-da-máquina>` a partir de outra da rede |
| Porta | `25` |
| Usuário / senha | *(vazio — o relay local não autentica)* |
| Segurança/TLS | nenhuma |
| Remetente (MAIL FROM / From) | e-mail de uma das contas ativas |

O remetente define qual conta upstream será usada: se o `MAIL FROM` (ou o
`From`) bater com o usuário/`from_address` de uma conta ativa, ela é a
primeira tentada; senão, usa-se a **conta padrão** e, em caso de falha, as
demais contas ativas em seguida.

Exemplo mínimo em Python:

```python
import smtplib
from email.message import EmailMessage

msg = EmailMessage()
msg["From"] = "remetente@empresa.com.br"
msg["To"] = "destino@cliente.com"
msg["Subject"] = "Teste"
msg.set_content("corpo da mensagem")

with smtplib.SMTP("127.0.0.1", 25, timeout=30) as smtp:
    smtp.send_message(msg)
```

O relay responde `250` **somente depois de gravar a mensagem no spool** —
uma vez aceita, ela não se perde se o processo cair: na próxima subida, o que
estiver em `spool/cur/` volta para `spool/new/` e é reprocessado.

### Comando `mail` e `/usr/sbin/sendmail` (Checkmk/scripts)

Muitas ferramentas — o comando `mail`, o **Checkmk/OMD** e scripts em geral —
não falam SMTP direto: elas chamam o binário clássico **`/usr/sbin/sendmail`**
(ou o `mail` do sistema, que por baixo usa esse mesmo `sendmail`). Sem esse
binário, nada é entregue, mesmo com o relay no ar na porta 25.

O `install.sh` resolve isso **sem instalar Postfix**: ele instala um
`sendmail` local mínimo (`sendmail_local.py` → `/usr/local/sbin/sendmail-relay`,
linkado em `/usr/sbin/sendmail`) que lê a mensagem do stdin e a entrega no
relay local (`127.0.0.1:25`), e configura o `mail` (GNU mailutils) para usar
esse `sendmail`. Com isso, funcionam sem nenhuma configuração extra:

```bash
# comando mail (precisa de uma conta ativa cujo remetente bata com -r/From)
printf 'corpo\n' | mail -s "Teste" -r svc@empresa.com.br destino@exemplo.com

# estilo Checkmk/scripts: pipe para /usr/sbin/sendmail -t
printf 'From: svc@empresa.com.br\nTo: destino@exemplo.com\nSubject: Teste\n\ncorpo\n' \
  | /usr/sbin/sendmail -t -i
```

Se o `mail` “envia” mas nada chega ao relay, confira: `command -v mail`,
`ls -la /usr/sbin/sendmail` (deve apontar para `sendmail-relay`, não para o
Postfix) e `journalctl -u email-relay` (deve aparecer `Aceito ...`). Se o
`/usr/sbin/sendmail` for o do Postfix com o serviço parado, a mensagem fica
presa na fila do Postfix — rode `sudo ./install.sh` para instalar o shim.

### Comando `mailq` (fila)

O `mailq` clássico do Postfix é um symlink para `/usr/sbin/sendmail`; com o
shim de envio no lugar, `mailq` sem correção **trava esperando mensagem no
stdin** (Ctrl+C mostra `stdin.buffer.read()`). O instalador resolve
instalando um `mailq` próprio (`/usr/local/sbin/mailq`, que vem antes de
`/usr/bin` no PATH) que lista a fila real do relay (spool), e o shim de
envio ainda roteia `sendmail -bp`/`-bq` para ele:

```bash
sudo mailq              # lista new/ + cur/ + dead/ (com sudo: o spool é do serviço)
sudo mailq --dead       # só as mortas, com o último erro
sudo mailq <ID>         # detalhe de uma mensagem (headers + erro)
/usr/sbin/sendmail -bp  # equivalente (roteado pelo shim)
```

Sem sudo como usuário comum, o spool do serviço (`/etc/email-relay/spool`,
pertencente a `emailrelay`) não é legível e o `mailq` avisa para rodar com
`sudo` — não deve travar nem lançar traceback.

## Comportamento no envio upstream

- O cabeçalho `From` é **reescrito** para o remetente da conta escolhida
  (exigência do Microsoft 365/Google: só é permitido enviar como a própria
  caixa). `Date` e `Message-ID` são acrescentados quando ausentes.
- Cada mensagem é tentada primeiro pela conta correspondente ao remetente,
  depois pela conta padrão e depois pelas demais ativas.
- Falhas entram em **retry com backoff exponencial** (30s, 2min, 10min, 30min,
  1h, 2h, 4h…), até `max_attempts` (padrão 8). Erros **permanentes** de
  autenticação/entrega (token inválido, `535`, 5xx do provedor) vão direto
  para `spool/dead/` na primeira tentativa, sem retries inúteis. Esgotadas as
  tentativas, a mensagem também vai para `spool/dead/` — corrija a conta e
  rode `retry ID` (ou mova os arquivos de `dead/` para `new/`).
- As conexões com o provedor preferem **IPv4** — em redes com IPv6 quebrado,
  o Google/Microsoft 365 falhavam com erros confusos (ex.: “STARTTLS não
  anunciado”); o relay resolve o host filtrando `AF_INET` primeiro.
- Refresh tokens OAuth2 rotacionados pelo provedor são **regravados
  automaticamente** no config (criptografados), sem intervenção sua.

## Comandos (`main.py`)

| Comando | O que faz |
|---|---|
| `main.py ui` | Abre a tela de configuração em modo texto (curses) |
| `main.py run` | Inicia o servidor SMTP local (é o que o systemd executa) |
| `main.py status` | Escuta, contas, tamanhos e a fila (spool), incluindo mensagens mortas |
| `main.py list` | Lista as contas cadastradas (segredos mascarados) |
| `main.py validate [CONTA]` | Conecta no provedor e autentica, **sem enviar** e-mail |
| `main.py send-test [CONTA] [DESTINO]` | Valida e envia um e-mail de teste |
| `main.py import-oauth2 ARQUIVO.txt [--validate]` | Importa conta de um `.txt` (ver seção 03) |
| `main.py oauth2-template [SAIDA]` | Mostra/grava o modelo do `.txt` OAuth2 |
| `main.py flush` | Força a entrega imediata da fila (zera o backoff de todas) |
| `main.py purge [--dead] [--new] [--yes]` | Limpa a fila (padrão: só `dead/`; pede confirmação sem `--yes`) |
| `main.py retry ID` | Torna **uma** mensagem devida agora (tira de `dead/` se preciso) |

`CONTA` pode ser o nome, o usuário ou o `id` da conta; sem argumento, usa-se a
conta padrão (ou a primeira ativa). O caminho do config é definido pela
variável `EMAIL_RELAY_CONFIG` (padrão `~/.config/email-relay/config.json`;
no serviço, `/etc/email-relay/config.json`).

### Interface web (Streamlit, porta 8501)

Além da tela em modo texto, há uma interface web amigável em
`https://127.0.0.1:8501` (e no IP da rede local) com abas **Contas**, **Fila**,
**Importar (.txt)**, **Rede** e **Ajuda**, que lê/grava o mesmo `config.json`
e opera a mesma fila.

Ela roda como **serviço separado** (`email-relay-web.service`), então pode ser
ligada/desligada **sem afetar o daemon principal** da porta 25:

```bash
sudo systemctl stop email-relay-web        # desliga só a web (relay segue na 25)
sudo systemctl start email-relay-web       # liga de novo
sudo systemctl disable --now email-relay-web   # desliga e não sobe no boot
sudo systemctl enable --now email-relay-web    # volta a subir no boot
journalctl -u email-relay-web -f           # logs da web
```

> A web escuta em `0.0.0.0:8501` por padrão (localhost + rede local), sem
> autenticação própria: quem acessa a tela pode alterar contas e operar a
> fila. Proteja com firewall/VPN — ou desligue a exposição na aba **Configurações**.

### Aba Configurações: ligar/desligar a exposição na rede local pela tela

A aba **Configurações** mostra os IPs da máquina, o bind atual das portas 25/8501 e
os estados dos serviços. Nela você escolhe entre **rede local + esta
máquina (`0.0.0.0`)** e **somente esta máquina (`127.0.0.1`)** para as duas
portas: ao salvar, a tela grava `listen_host`/`web_listen_host` no config e
reinicia `email-relay` e `email-relay-web` (o instalador deixa um sudoers
restrito só para `restart`/`stop`/`start` dessas units). A aba também
reinicia e liga/desliga cada serviço separadamente — desligar a web, por
exemplo, não toca no relay da porta 25. Se você restringir para
`127.0.0.1` estando conectado pelo IP da rede, a tela passa a responder só
em `https://127.0.0.1:8501`.

Como serviço, os comandos de fila rodam como o usuário do serviço:

```bash
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py flush
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py purge --dead --yes
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py retry <ID>
```

### Rodando a tela como serviço

A tela precisa de um terminal (TTY) e roda como o **mesmo usuário do serviço**,
para ler/gravar o mesmo config:

```bash
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py ui
```

O servidor em execução **relê o `config.json` quando ele muda** — salvar uma
conta pela tela ou importar um `.txt` não exige reiniciar o serviço (a
mudança de `listen_host`/`listen_port`, sim).

## A tela de configuração (`ui`)

- **Tab / Shift-Tab** alterna o foco: lista de contas → campos → botões;
- **Seta cima/baixo** navega; **esquerda/direita** ajusta provedor, segurança e
  autenticação; **Espaço** liga/desliga sim/não; o mouse também funciona
  (clique numa conta, num campo ou num botão);
- Botões (também por tecla de função):

| Botão | Tecla | Ação |
|---|---|---|
| Salvar | F2 | Grava a conta com os segredos criptografados |
| Validar | F3 | Conecta no provedor e autentica, sem enviar nada |
| Enviar teste | F4 | Valida e envia um e-mail de teste para o próprio remetente |
| Nova | F5 | Cria uma conta em branco (provedor Microsoft 365) |
| Excluir | F6 | Apaga a conta (pressionar duas vezes confirma) |
| Obter token | F7 | Fluxo OAuth2 guiado (Microsoft: código de ativação; Google: código de autorização) |
| Importar txt | F8 | Importa conta OAuth2 de um arquivo `.txt` (seção 03) |
| Flush fila | F9 | Força a entrega imediata da fila (zera o backoff) |
| Limpar fila | F10 | Apaga `dead/` + `new/` (pressionar duas vezes confirma) |
| Voltar | Esc | Sai da tela |

Campos por conta: nome, provedor, host, porta, segurança
(STARTTLS/SSL/nenhuma), usuário, remetente (From), método de autenticação
(senha ou OAuth2), senha/senha de app, Client ID, Client Secret, Tenant
Microsoft, Refresh Token, timeout, verificar certificado TLS, ativa e padrão.
Trocar o **provedor** preenche automaticamente host/porta/segurança com os
padrões dele (sobrescrevíveis).

## Limites dos provedores (não são do relay)

- **Microsoft 365:** ~10.000 destinatários/dia por caixa no SMTP AUTH;
  Basic Auth (senha) está bloqueado na maioria dos tenants — prefira OAuth2.
- **Google:** contas pessoais têm limite baixo (~500/dia); senha só funciona
  como **senha de app** com verificação em 2 etapas — prefira OAuth2.
- Mensagens grandes: `max_message_size_mb` (padrão 25) limita o que o relay
  aceita localmente; acima disso responde `552`.
