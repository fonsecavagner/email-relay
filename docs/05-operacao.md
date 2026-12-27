<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 05 — Operação e troubleshooting

## Logs

Como serviço, os logs vão para **dois destinos**:

1. **journal** (stderr do serviço):

   ```bash
   journalctl -u email-relay -f
   journalctl -u email-relay -n 100
   ```

2. **`/var/log/mail.log`** (cópia via rsyslog, facility `mail` — como o
   Postfix). A unit define `SyslogIdentifier=email-relay` e
   `SyslogFacility=mail`; o journald encaminha essas mensagens ao rsyslog
   (`ForwardToSyslog`) e a regra instalada pelo `install.sh`
   (`/etc/rsyslog.d/30-email-relay.conf`) grava a cópia do relay no
   `mail.log`, **sem duplicar** no `/var/log/syslog` genérico:

   ```bash
   sudo tail -f /var/log/mail.log
   ```

Rodando manualmente (`main.py run`), os logs vão para stdout/stderr. Linhas
relevantes:

- `Aceito <id> de <remetente> para [...] (N bytes)` — mensagem gravada no spool;
- `entregue via conta '<nome>'` — entrega concluída;
- `falha via '<nome>': ...` — tentativa falhou; outra conta é tentada;
- `nova tentativa em Ns (tentativa K): ...` — retry agendado (backoff);
- `problema na conta de envio; ...` — a mensagem aguarda a correção da conta;
- `movido para dead/ após N tentativas` — desistência; inspecione a mensagem.

> **Por que não enviar direto para `/dev/log`?** O relay emite os logs em
> stderr. O caminho `/dev/log` (transporte syslog) **não** é repassado pelo
> journald ao rsyslog — por desenho, para evitar loop —, então um
> `SysLogHandler` nunca chegaria ao `mail.log`. O caminho correto é
> stderr → journal (com tag/facility da unit) → rsyslog.

### Se o `mail.log` ficar vazio

1. O rsyslog está ativo e com a regra carregada?
   `systemctl is-active rsyslog` e `sudo rsyslogd -N1` (sem erro). Depois de
   mudar a regra, reinicie: `sudo systemctl restart rsyslog`.
2. O dono do arquivo está certo? O rsyslog roda como o usuário `syslog`
   (padrão Ubuntu) — `/var/log/mail.log` precisa ser `syslog:adm` `0640`.
   Se estiver `root:root`, a action do rsyslog suspende e nada é gravado
   (o `install.sh` já corrige isso; confira com `journalctl -u rsyslog`).
3. A unit instalada tem `SyslogIdentifier=email-relay` e
   `SyslogFacility=mail`? Sem isso, as mensagens chegam ao rsyslog com tag
   `python` e facility `user`, e a regra não casa.
4. O journald está encaminhando? No Ubuntu, o pacote `systemd` traz
   `ForwardToSyslog=yes` em `/usr/lib/systemd/journald.conf.d/syslog.conf`.
   Se você desabilitou isso, o `mail.log` não receberá nada (o journal
   continua funcionando).

## Fila (spool)

Ao lado do config (`/etc/email-relay/spool/` no serviço):

| Pasta | Significado |
|---|---|
| `new/` | Aguardando entrega (cada mensagem = `.eml` + `.json` com metadados e último erro) |
| `cur/` | Em processamento agora (volta para `new/` se o processo cair) |
| `dead/` | Recusa definitiva do provedor, conta com falha há mais de 5 dias ou tentativas esgotadas; requer intervenção manual |

### Operar a fila

Como serviço, rode como o usuário do serviço:

```bash
# ver a fila (contagens new/cur/dead e o erro das mensagens mortas)
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py status

# flush: zera o backoff de todas — entrega imediata (o worker pega em ~2s)
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py flush

# retry: torna UMA mensagem devida agora (tira de dead/ se preciso)
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py retry <ID>

# purge: limpa a fila (padrão: só dead/; pede confirmação sem --yes)
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py purge --yes
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py purge --dead --new --yes
```

Na tela de configuração (aba **3 Fila**), **F6** faz o flush, **F7** tenta de novo a
mensagem selecionada, **F8** apaga a mensagem selecionada e **F9** limpa
`dead/` + `new/` — cada uma pede confirmação antes de apagar.

> **Cuidado com o `purge`:** ele apaga as mensagens sem entrega. O padrão
> (só `dead/`) é o seguro; `--new` apaga também pendentes que ainda seriam
> entregues. Não há desfazer.

Para reenfileirar manualmente uma mensagem morta (alternativa ao `retry`):

```bash
sudo -u emailrelay mv /etc/email-relay/spool/dead/<id>.eml \
                      /etc/email-relay/spool/dead/<id>.json \
                      /etc/email-relay/spool/new/
```

> Rode **uma única instância** por config/spool. Duas instâncias disputando a
> mesma fila podem entregar duplicado ou corromper metadados.

## Backoff de retry

30s → 2min → 10min → 30min → 1h → 2h → 4h (teto), até `max_attempts`
(padrão 8). O erro da última tentativa fica em `last_error` no `.json` da
mensagem e aparece em `main.py status`.

Mensagens recusadas em definitivo pelo provedor vão direto para `dead/`.
Falhas da **conta** (token inválido, `535`, remetente recusado) não gastam tentativas: a mensagem aguarda em `new/`, é tentada de novo em intervalos de até 1 h e só vai para `dead/` após 5 dias.
Corrigida a conta, rode `flush` para enviar na hora.

## Problemas comuns

**Serviço sobe e cai / porta 25 ocupada.**
`ss -ltnp | grep :25` mostra quem escuta. Se for o Postfix, rode o instalador
(sem `--no-stop-postfix`) ou pare-o manualmente. Sem a capability, o bind na
porta 25 falha com `Permission denied` — use a unit gerada pelo instalador
(`AmbientCapabilities=CAP_NET_BIND_SERVICE`).

**Mensagens aceitas, mas nada sai (ficam em `new/`).**
Quase sempre é conta: rode `main.py validate` e veja o erro (autenticação,
rede, TLS). Sem nenhuma conta ativa, o worker registra "Nenhuma conta de
envio ativa configurada" e agenda retry — a mensagem não se perde. Depois de
corrigir a conta, rode `flush` para entregar na hora em vez de esperar o
backoff. Em redes com IPv6 quebrado, confira também a preferência IPv4
(seção 04) — timeouts/“STARTTLS não anunciado” com o Google/M365 costumam ser
isso, não a conta.

**O comando `mail` não envia, mas o relay está no ar.**
`mail` e scripts não falam SMTP direto: chamam
`/usr/sbin/sendmail`. Confira:

```bash
command -v mail                      # deve existir (/usr/bin/mail)
ls -la /usr/sbin/sendmail            # deve apontar para sendmail-relay
printf 'corpo\n' | mail -s Teste -r <remetente-da-conta> destino@exemplo.com
journalctl -u email-relay -n 20      # deve aparecer "Aceito ..."
```

Se `/usr/sbin/sendmail` for o do Postfix com o serviço parado, o `mail`
“aceita” a mensagem na fila morta do Postfix e ela nunca chega ao relay.
Rode `sudo ./install.sh` para instalar o shim local. Sem nenhuma conta ativa
com o remetente do `mail`, a mensagem é aceita e fica em retry (não se perde).

**`mailq` fica preso na tela (Ctrl+C mostra `stdin.buffer.read()`).**
O `/usr/bin/mailq` do Postfix é um symlink para `/usr/sbin/sendmail` — que
passou a ser o shim de envio do relay, então o `mailq` “enviava” em vez de
listar e lia o stdin sem fim. Rode `sudo ./install.sh` (versão com o
`mailq` local) e confira:

```bash
command -v mailq        # deve ser /usr/local/sbin/mailq
sudo mailq              # lista a fila do relay na hora (new/cur/dead)
sudo mailq --dead       # só as mortas, com o último erro
```

Como usuário comum sem sudo, o spool do serviço não é legível e o `mailq`
avisa para usar `sudo` (não deve travar). `/usr/sbin/sendmail -bp` também
lista a fila (roteado pelo shim para o `mailq` local).

**Interface web (8501) fora do ar, mas o relay continua enviando.**
É independente por desenho: a web é o serviço `email-relay-web`, o relay é o
`email-relay`. Para ligar/desligar só a web:

```bash
sudo systemctl stop email-relay-web       # desliga a web (porta 25 segue)
sudo systemctl start email-relay-web      # liga de novo
journalctl -u email-relay-web -f          # logs da web
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8501/
```

**Escuta na rede local (portas 25 e 8501 em `0.0.0.0`).**
Por padrão, SMTP e web escutam em todas as interfaces: além de `127.0.0.1`,
respondem no IP da rede local (`ss -ltnp | grep -E ':25 |:8501 '` mostra
`0.0.0.0`). Para **desligar essa exposição pela tela**, abra a aba **Configurações**
da interface web, escolha “Somente esta máquina (`127.0.0.1`)” e clique em
**Salvar e reiniciar os serviços** — a tela grava `listen_host`/
`web_listen_host` no config e reinicia os dois serviços (sudoers restrito
instalado pelo `install.sh`; sem ele, os botões mostram o erro e você
reinicia na mão). Para voltar à rede, escolha `0.0.0.0` na mesma aba.
Equivalentemente, pelo shell: edite `listen_host`/`web_listen_host` no
config e rode `sudo systemctl restart email-relay email-relay-web`, ou
reinstale com `sudo ./install.sh --host 127.0.0.1 --web-host 127.0.0.1`.
A aba **Configurações** também reinicia e liga/desliga cada serviço separadamente.

**Mensagens paradas em `new/` com erro de autenticação.**
Leia o `last_error` em `main.py status`, corrija a conta e rode `flush`.
Se a conta aparecer com **segredo ilegível** (na web, na TUI ou em
`main.py status`), a `secret.key` não abre mais o segredo guardado (chave
trocada, restauração de backup sem a chave). Abra a conta na tela e digite a
senha/token de novo; as demais contas continuam funcionando.

**`535` / erro de autenticação no Microsoft 365 com senha.**
Basic Auth está bloqueado no tenant ou o SMTP AUTH da caixa está desligado.
Use OAuth2 (seção 04) — é o caminho suportado.

**Google recusa a senha normal.**
Use uma **senha de app** (exige verificação em 2 etapas) ou OAuth2.

**E-mail de teste não chega, mas `validate` diz OK.**
Confira spam/lixeira do destinatário e se o `From` da conta é uma caixa válida
do provedor (SPF/DKIM/DMARC do provedor valem para o remetente real).

**`552` ao enviar.**
Mensagem acima de `max_message_size_mb` (padrão 25 MB). Aumente o limite no
config se necessário.

**Rodei a tela como root e o serviço não enxerga as contas.**
A tela precisa rodar como o **usuário do serviço** (`emailrelay`) com
`EMAIL_RELAY_CONFIG` apontando para o config dele — como root, ela grava no
config errado (ou falha por permissão).

**Troquei a porta no config e nada mudou.**
`listen_host`/`listen_port` só valem na subida: `systemctl restart email-relay`.

## Backup e restauração

Faça backup **junto** de:

- `/etc/email-relay/config.json`
- `/etc/email-relay/secret.key` — **sem ela, os segredos não são recuperáveis**
- `/etc/email-relay/spool/` (mensagens pendentes/mortas)

Para restaurar: instale (`sudo ./install.sh`), pare o serviço, copie os três
itens de volta para `/etc/email-relay/` com dono `emailrelay:emailrelay` e
permissões `0600` nos arquivos, e inicie o serviço.

## Atualizar

Baixe a nova versão, entre na pasta e rode o instalador de novo — ele
atualiza o código preservando config, chave e fila (e reinstala a regra do
rsyslog e a unit com tag/facility):

```bash
tar xzf email-relay.tar.gz && cd email-relay
sudo ./install.sh
```
