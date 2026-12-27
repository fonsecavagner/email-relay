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

### Comando `mail` e `/usr/sbin/sendmail` (scripts)

Muitas ferramentas — o comando `mail` e scripts em geral —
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

# estilo script: pipe para /usr/sbin/sendmail -t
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
  1h, 2h, 4h…), até `max_attempts` (padrão 8). Mensagem recusada em definitivo
  pelo provedor (5xx) vai direto para `spool/dead/`. Falhas da **conta** (token inválido, `535`, remetente recusado) não gastam tentativas: a mensagem aguarda em `new/`, é tentada de novo em intervalos de até 1 h e só vai para `dead/` após 5 dias. Para enviar logo
  após corrigir a conta, use `flush`.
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
| `main.py language [IDIOMA]` | Mostra ou define o idioma da interface: `pt-BR`, `en`, `es`, `zh-Hans` (sem argumento, lista) |

`CONTA` pode ser o nome, o usuário ou o `id` da conta; sem argumento, usa-se a
conta padrão (ou a primeira ativa). O caminho do config é definido pela
variável `EMAIL_RELAY_CONFIG` (padrão `~/.config/email-relay/config.json`;
no serviço, `/etc/email-relay/config.json`).

### Interface web (Streamlit, porta 8501)

Além da tela em modo texto, há uma interface web amigável em
`https://127.0.0.1:8501` (e no IP da rede local) com abas **Início**, **Contas**,
**Adicionar conta**, **Fila**, **Histórico**, **Configurações**, **Idiomas** e
**Ajuda**, que lê/grava o mesmo `config.json` e opera a mesma fila.

### Idioma da interface (web e tela em modo texto)

O seletor de idioma fica no topo da tela web (e no login): português do Brasil,
inglês, espanhol e chinês simplificado. A escolha fica em `language` no
config e vale também para `relay ui`. Para trocar os textos, use a aba
**Idiomas**: escolha o idioma, procure a frase, mude a coluna *Tradução* e
clique em **Salvar traduções** (gravado em
`/etc/email-relay/locales/<idioma>.json`); **Restaurar padrão** desfaz os
ajustes, e **Baixar .json** / **Enviar .json** servem para revisar fora da
tela ou levar as traduções para outro servidor. As traduções precisam manter
os campos entre chaves (`{n}`, `{path}`...) do original.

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
para ler/gravar o mesmo config. O comando curto **`relay`** (instalado pelo
`install.sh` em `/usr/local/bin/relay`) faz isso com ou sem sudo:

```bash
relay ui        # ou só: relay
relay tui       # o mesmo
```

Equivalente completo (funciona sem o `install.sh`):

```bash
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py ui
```

Os demais comandos seguem o mesmo atalho: `relay validate [CONTA]`,
`relay send-test [CONTA]`, `relay status`, `relay flush`, `relay retry ID`,
`relay purge --yes`. Vale também `sudo email-relay <comando>`.

![Aba Início: situação do relay, números de 24 h, último envio e exemplo de configuração](img/tui-inicio.png)

![Aba Fila: grupos Com falha / Aguardando / Enviando, tabela e detalhe com o último erro](img/tui-fila.png)

![Confirmação antes de excluir uma conta (Esc cancela)](img/tui-confirmacao.png)

O servidor em execução **relê o `config.json` quando ele muda** — salvar uma
conta pela tela ou importar um `.txt` não exige reiniciar o serviço (a
mudança de `listen_host`/`listen_port`, sim).

## A tela de configuração (`ui`)

A tela sai no idioma escolhido no config (mesmo `language` da web). A tela
segue o mesmo modelo da interface web: cinco abas no topo —
**1 Início**, **2 Contas**, **3 Fila**, **4 Histórico** e **5 Ajuda**. A
linha de botões mostra sempre as funções da aba atual.

| Aba | O que mostra | Funções |
|---|---|---|
| 1 Início | Situação do relay em uma linha (SMTP, contas prontas, falhas), números de 24 h, último envio, último erro, exemplo de configuração das aplicações e registro de atividade | F6 Nova conta · F9 Enviar pendentes agora |
| 2 Contas | Lista com ● ativa / ◐ pausada / ⚠ incompleta e ★ padrão; formulário em seções (Conexão, Identificação, Autenticação, Opções) com só os campos que valem para o provedor | F6 Nova · F7 Salvar · F8 Validar · F9 Enviar teste · F10 Excluir · F11 Obter token · F12 Importar .txt |
| 3 Fila | Grupos Com falha / Aguardando / Enviando com contagem, tabela e detalhe da mensagem (erro e próxima tentativa) | F6 Enviar pendentes agora · F7 Tentar de novo · F8 Apagar mensagem · F9 Limpar fila |
| 4 Histórico | Últimos envios com data, destinatário, assunto, tamanho e conta | F7 Atualizar |
| 5 Ajuda | Primeiros passos, o que fazer quando algo falha e todas as teclas | F7 Atualizar |

- **Tab / Shift-Tab** alterna a área em foco (abas → conteúdo → botões);
  **1–5** (ou F1–F5) vão direto para uma aba; **←→** também trocam de aba.
- **Enter** abre a conta selecionada ou aciona o botão em foco; **↑↓**
  navega; **←→** ajusta provedor, segurança e autenticação; **Espaço**
  liga/desliga sim/não; **Home/End** vão ao início/fim do campo.
- **/** busca contas, mensagens da fila ou envios do histórico;
  **?** abre a ajuda rápida; **Esc** fecha a janela, volta um nível ou sai
  — se houver alteração não salva, a tela pergunta se quer **Salvar**,
  **Descartar** ou **Cancelar**.
- **F10 Excluir**, **F8 Apagar mensagem** e **F9 Limpar fila** pedem
  confirmação numa janela; Esc cancela.
- **Validar** conecta no provedor e autentica **sem** enviar e-mail;
  **Enviar teste** envia uma mensagem para o próprio remetente da conta.
- O mouse funciona: clique nas abas, contas, campos, mensagens e botões.
- Senhas, client secrets e refresh tokens aparecem mascarados e são
  gravados criptografados (`enc:v1:...`) no `config.json`; a chave fica em
  `secret.key` ao lado dele (permissão `0600`). Faça backup dos dois juntos
  — sem a chave, os segredos não podem ser lidos.
- Campos por conta: provedor, servidor, porta, segurança
  (STARTTLS/SSL/nenhuma), verificar certificado, nome, e-mail da caixa,
  remetente (From), autenticação (OAuth2 ou senha), senha/senha de app,
  Client ID, Client Secret, Tenant Microsoft, Refresh Token, timeout, ativa
  e padrão. Trocar o **provedor** preenche servidor, porta e segurança com
  os padrões dele.
- Terminais sem UTF-8 (ou símbolos quebrados): `EMAIL_RELAY_TUI_ASCII=1`
  troca os símbolos por ASCII. O tamanho mínimo é 72x20.

![Aba Contas da tela de configuração](img/tui-contas.png)

## Limites dos provedores (não são do relay)

- **Microsoft 365:** ~10.000 destinatários/dia por caixa no SMTP AUTH;
  Basic Auth (senha) está bloqueado na maioria dos tenants — prefira OAuth2.
- **Google:** contas pessoais têm limite baixo (~500/dia); senha só funciona
  como **senha de app** com verificação em 2 etapas — prefira OAuth2.
- Mensagens grandes: `max_message_size_mb` (padrão 25) limita o que o relay
  aceita localmente; acima disso responde `552`.
