# Email Relay local (Python)

**Autor:** Vagner Fonseca <vagner@vagner.net.br> · **Licença:** AGPL-3.0-or-later (veja [LICENSE](LICENSE))

> Documentação completa em [docs/](docs/README.md): instalação, uso, importação
> de contas via `.txt`, configuração, operação/troubleshooting, segurança e
> desenvolvimento.

> **Site:** [fonsecavagner.github.io/email-relay](https://fonsecavagner.github.io/email-relay/)
> (publicado pelo branch `gh-pages`; a pasta `site/` fica fora do download do código).

> **Apoie o projeto:** Se você gostou do projeto, me pague uma pizza.
> O Email Relay é livre e continua evoluindo com contribuições de quem usa. Sua contribuição é bem vinda.
> Pix: `pix@vagnerfonseca.com.br`


Servidor SMTP **local** para as aplicações da máquina entregarem e-mail sem
falar direto com o provedor. Ele recebe as mensagens na porta **25**
(`0.0.0.0` por padrão — localhost **e** IP da rede local —, sem autenticação
local) e as envia para o
provedor configurado: **Microsoft 365**, **Google (Gmail/Workspace)** ou um
**SMTP personalizado**, com **senha** ou **OAuth2 (refresh token)**.

As mensagens aceitas são gravadas em fila no disco (`spool/`) e um worker as
entrega com retry e backoff exponencial. Se a conta do remetente (ou a conta
padrão) falhar, as demais contas ativas são tentadas em seguida. Mensagens que
esgotam as tentativas, ou que o provedor recusa em definitivo, ficam em
`spool/dead/` para inspeção manual. Falhas da **conta** (token inválido, `535`, remetente recusado) não gastam tentativas: a mensagem aguarda em `new/`, é tentada de novo em intervalos de até 1 h e só vai para `dead/` após 5 dias. A fila pode ser operada
por linha de comando (`flush`, `purge`, `retry`) e pela tela (aba Fila).

As conexões com os provedores preferem **IPv4** (necessário para Google e
Microsoft 365 em redes com IPv6 quebrado) e os logs do serviço vão para o
journal **e** para `/var/log/mail.log` via rsyslog (facility `mail`, como o
Postfix).

Há também uma **interface web amigável (Streamlit) em `https://127.0.0.1:8501`**
para configurar contas e operar a fila — ela roda como serviço separado
(`email-relay-web`), pode ser desligada sem afetar o daemon da porta 25 e,
por padrão, também responde no IP da rede local (`0.0.0.0:8501`).
E o instalador deixa o comando **`mail`** e o **`/usr/sbin/sendmail`**
(scripts) entregando neste relay, sem instalar Postfix.
O **`mailq`** também é do relay (lista a fila real) — sem isso, o `mailq`
do Postfix (symlink para o `sendmail`) travaria lendo o stdin.

> **Aviso honesto:** isto substitui um Postfix apenas como *relay local de
> envio*. Não tem DKIM, não escuta MX público e não substitui um servidor de
> entrada. Por padrão escuta em `0.0.0.0` (localhost + rede local) **sem
> autenticação local**: qualquer máquina que alcance a porta 25 envia pela
> sua conta, e quem alcança a 8501 controla a tela web. Rode atrás de
> firewall/VPN; para restringir só a esta máquina, use a aba **Configurações** da web
> (volta tudo para `127.0.0.1`).

> **Versão 1.3:** a tela web exige senha e usa HTTPS, e o SMTP só aceita as redes de
> `allowed_networks`. Leia [o que mudou e como atualizar](docs/08-atualizacao-1.3.md).

## Arquitetura

```
Aplicações locais/rede ──SMTP (sem auth)──▶ 0.0.0.0:25 (relay.py)
                                          │ grava no spool (disco)
                                          ▼
                                     Worker com retry
                                          │
              ┌───────────────────────────┼───────────────────────────┐
              ▼                           ▼                           ▼
   smtp.office365.com:587      smtp.gmail.com:587          seu SMTP:587/465/25
   (STARTTLS, senha ou XOAUTH2) (STARTTLS, senha de app ou XOAUTH2)
```

## Instalação (Linux)

**Recomendado — instalador de sistema** (porta 25, serviço systemd, usuário
dedicado, substitui o Postfix local):

```bash
tar xzf email-relay.tar.gz && cd email-relay
sudo ./install.sh
```

O instalador copia o projeto para `/opt/email-relay`, cria o venv, gera o
config em `/etc/email-relay/config.json` escutando em `0.0.0.0:25` (SMTP) e
`0.0.0.0:8501` (web) — localhost e rede local —, instala
a unit `email-relay.service` (com `CAP_NET_BIND_SERVICE` para poder escutar
na porta privilegiada 25 como usuário dedicado), instala a regra do rsyslog
que grava a cópia dos logs do relay em `/var/log/mail.log`, instala a
interface web (`email-relay-web.service`, Streamlit via `web_launcher.py`) e o
`sendmail` local para `mail`/scripts e o `mailq` local (fila do relay), para e desabilita o Postfix e inicia os
serviços. Opções: `--port N`, `--host ENDEREÇO` (SMTP), `--web-host ENDEREÇO`
e `--web-port N` (web; use `127.0.0.1` para restringir só a esta máquina),
`--no-stop-postfix`, `--no-start`, `--uninstall`, `--purge`.
Rodar de novo atualiza o código mantendo config, chave e fila.

**Manual** (sem serviço, porta alta para desenvolvimento):

```bash
cd email-relay
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run webui.py --server.port 8501   # interface web (opcional)
```

Dependências: `cryptography` (segredos em repouso) e `streamlit` (interface
web). O restante é biblioteca padrão do Python 3.10+.

## Uso

```bash
# 1) Configure as contas na interface web (recomendado) ...
#    https://127.0.0.1:8501
#    ... ou na tela em modo texto:
.venv/bin/python main.py ui

# 2) Valide uma conta pela linha de comando (opcional)
.venv/bin/python main.py validate            # conta padrão
.venv/bin/python main.py send-test           # envia um e-mail de teste

# 3) Inicie o servidor
.venv/bin/python main.py run
```

Outros comandos: `status` (escuta, contas e fila), `list` (contas cadastradas),
`oauth2-template [SAIDA]` (modelo do .txt OAuth2),
`import-oauth2 ARQUIVO.txt [--validate]` e os de operação da fila:
`flush` (entrega imediata, zera o backoff), `purge` (limpa a fila) e
`retry ID` (torna uma mensagem devida agora).

**No servidor instalado**, use o comando curto **`relay`** — ele roda como
o usuário do serviço, com o config de `/etc/email-relay`, e pede a senha do
sudo sozinho se você não for root:

```bash
relay                        # tela de configuração (o mesmo que relay ui)
relay validate               # valida a conta padrão (ou: relay validate "Financeiro")
relay send-test              # envia um e-mail de teste
relay status                 # escuta, contas e fila
relay flush                  # entrega imediata da fila
relay --help                 # todos os comandos
```

Também funciona `sudo email-relay ui` / `sudo email-relay validate`
(o wrapper `/usr/local/sbin/email-relay` que o `install.sh` cria). Se
preferir, crie atalhos no `~/.bashrc`:

```bash
alias relayui='relay ui'
alias relayval='relay validate'
```

Se preferir rodar direto do código (instalação manual, sem `install.sh`),
use o caminho completo:

```bash
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py flush
```

### Interface web (`webui.py`, porta 8501)

Tela amigável em Streamlit com as abas **Contas** (criar/editar, Salvar,
Validar, Enviar teste, Excluir), **Fila** (flush, limpar `dead`/tudo,
`retry` por mensagem), **Importar (.txt)** e **Rede**. Ela usa o mesmo
config e a mesma fila do daemon. Por padrão escuta em `0.0.0.0:8501`
(localhost e IP da rede local). A tela abre em **tema escuro**; para usar o
claro, vá em **Configurações → Aparência → Tema desta tela** (vale ao salvar).

**Idiomas:** português do Brasil, inglês, espanhol e chinês simplificado
(简体中文). O seletor fica no topo da tela (e no login) e troca na hora; vale
também para a TUI. A aba **Idiomas** lista as frases com a situação de cada
uma, deixa editar a tradução e salvar (fica em
`/etc/email-relay/locales/<idioma>.json`, por cima do padrão), restaurar o
original e exportar/importar o `.json`. Pela linha de comando:
`email-relay language en`. Detalhes em
[docs/04-configuracao.md](docs/04-configuracao.md#idiomas-tradução-da-interface).

A web é um serviço **separado** do relay — desligá-la não afeta a porta 25:

```bash
sudo systemctl stop email-relay-web            # desliga só a web
sudo systemctl start email-relay-web           # liga de novo
sudo systemctl disable --now email-relay-web   # desliga e não sobe no boot
sudo systemctl enable --now email-relay-web    # volta a subir no boot
```

### Rede (`0.0.0.0` × `127.0.0.1`) — aba Configurações da web

O SMTP (25) e a web (8501) escutam em `0.0.0.0` por padrão: outras máquinas
da rede local podem enviar para `<IP>:25` e abrir a tela em
`<IP>:8501`. Na aba **Configurações** da própria interface web você **desliga essa
exposição** (volta tudo para `127.0.0.1`, somente esta máquina) ou a
**religa**, sem editar arquivo: a tela grava `listen_host`/`web_listen_host`
no config e reinicia os dois serviços (o instalador deixa um sudoers
restrito só para `restart`/`stop`/`start` dessas units). A aba também
mostra os IPs da máquina e liga/desliga/reinicia cada serviço separadamente.

> Sem autenticação local: na rede local, proteja com firewall/VPN. Quem
> alcança a 8501 pode alterar contas e operar a fila.

### Comando `mail` e `/usr/sbin/sendmail`

Ferramentas clássicas não falam SMTP direto: chamam `/usr/sbin/sendmail` (e o
`mail` do sistema usa esse mesmo binário). O instalador instala um `sendmail`
local que entrega no relay (via `127.0.0.1:25`) e configura o `mail` para usá-lo —
sem instalar Postfix:

```bash
printf 'corpo\n' | mail -s "Teste" -r svc@empresa.com.br destino@exemplo.com
printf 'From: svc@empresa.com.br\nTo: destino@exemplo.com\nSubject: Teste\n\ncorpo\n' \
  | /usr/sbin/sendmail -t -i
```

O **`mailq`** do sistema (Postfix) é um symlink para o `sendmail`; o
instalador coloca um `mailq` próprio em `/usr/local/sbin` que lista a fila
do relay (e o shim roteia `sendmail -bp` para ele), em vez de travar
esperando mensagem no stdin:

```bash
sudo mailq            # lista new/ + cur/ + dead/
sudo mailq --dead     # só as mortas, com o último erro
sudo mailq <ID>       # detalhe de uma mensagem
```

### A tela de configuração (`ui`)

A tela segue o mesmo modelo da interface web: cinco abas no topo —
**1 Início**, **2 Contas**, **3 Fila**, **4 Histórico** e **5 Ajuda**. A
barra de status diz onde você está (seta antes da linha de teclas) e as
funções F6–F12 mudam conforme a aba.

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

![Aba Contas da tela de configuração](docs/img/tui-contas.png)

![Aba Fila da tela de configuração](docs/img/tui-fila.png)

### Provedores e autenticação

| Provedor | Host padrão | Porta | Segurança | Senha | OAuth2 |
|---|---|---|---|---|---|
| Microsoft 365 | `smtp.office365.com` | 587 | STARTTLS | Só funciona com **SMTP AUTH habilitado no tenant** e na caixa (a Microsoft bloqueia Basic Auth na maioria dos tenants) | **Recomendado**: app registrado no Azure AD com permissão `SMTP.Send` |
| Google | `smtp.gmail.com` | 587 | STARTTLS | **Senha de app** (exige verificação em 2 etapas); a senha normal é recusada | Client ID/Secret do Google Cloud Console |
| Personalizado | o que você informar | 587/465/25 | STARTTLS/SSL/nenhuma | senha do servidor | manual (cole o refresh token) |

**Microsoft 365 / OAuth2 — passo a passo**

1. No Azure Portal (App registrations), registre um aplicativo, adicione a
   permissão de API `Office 365 Exchange Online → SMTP.Send` (delegada) e, se o
   app for confidencial, crie um client secret.
2. Na tela, crie a conta com provedor *Microsoft 365*, autenticação *oauth2*,
   usuário = e-mail da caixa, Tenant = `common` (ou o domínio do tenant),
   Client ID (e Secret, se houver).
3. Pressione **Obter token**: a tela mostra um código de ativação. Abra
   `https://microsoft.com/devicelogin` no navegador, informe o código e
   autorize com a conta da caixa. O refresh token é preenchido no campo —
   pressione **Salvar**. Ele é renovado automaticamente a cada envio quando o
   provedor emite um novo.

**Google / OAuth2 — passo a passo**

1. No Google Cloud Console, crie um projeto, habilite a API do Gmail e crie
   credenciais OAuth 2.0 do tipo *Web application*, com
   `http://localhost:53682/` como URI de redirecionamento autorizado.
2. Na tela, provedor *Google*, autenticação *oauth2*, usuário = e-mail,
   Client ID e Client Secret.
3. Pressione **Obter token**: abra a URL exibida, autorize, copie o parâmetro
   `code` da URL final e cole na tela. O refresh token é preenchido — salve.

### Importar conta OAuth2 de um arquivo .txt

Além de preencher a tela, é possível importar uma conta OAuth2 (Microsoft 365
ou Google) de um arquivo de texto simples — útil para provisionar várias
caixas ou automatizar a configuração. O modelo do arquivo é gerado com:

```bash
.venv/bin/python main.py oauth2-template conta.txt   # ou: oauth2-template > conta.txt
```

**Modelo do arquivo** (uma conta por arquivo; linhas `chave=valor`; `#` =
comentário):

```
# Provedor: microsoft365 | google | custom   (obrigatorio)
provider=microsoft365
name=Financeiro M365
username=financeiro@empresa.com.br
from_address=
client_id=00000000-0000-0000-0000-000000000000
client_secret=
tenant=empresa.com.br
refresh_token=M.C517_...
enabled=true
is_default=false
```

Chaves: `provider` (`microsoft365`/`microsoft`/`office365`/`m365`, `google`/
`gmail` ou `custom`), `name`, `username` (obrigatório), `from_address`
(padrão: o usuário), `client_id` (obrigatório), `client_secret` (obrigatório
no Google; no M365 só se o app tiver segredo), `tenant` (padrão `common`),
`refresh_token` (obrigatório) e, opcionais, `host`, `port`, `security`
(`starttls`/`ssl`/`none`), `timeout`, `verify_tls`, `enabled`, `is_default`.
Sem `host`/`port`/`security`, valem os padrões do provedor. Com
`auth_method=password` + `password=...`, importa também uma conta com senha.

Importação:

```bash
.venv/bin/python main.py import-oauth2 conta.txt            # importa e salva
.venv/bin/python main.py import-oauth2 conta.txt --validate # importa e valida na hora
```

Na tela, o botão **Importar .txt** (F12, aba Contas) pede o caminho do arquivo e faz o
mesmo. Detalhes do comportamento:

- A conta é gravada no `config.json` com os segredos **criptografados**; o
  `.txt` é só a fonte de entrada — guarde-o em local seguro e apague-o depois.
- Reimportar a mesma conta (mesmo provedor + usuário) **atualiza** a existente
  em vez de duplicar, preservando o `id`.
- O arquivo é validado antes de salvar (campos obrigatórios por provedor);
  qualquer inconsistência é listada e nada é gravado.

## Como as aplicações locais devem enviar

Como o relay escuta na **porta 25** — a mesma do Postfix local —, as
aplicações que já apontavam para o Postfix **não precisam mudar nada**.
Apontar para o relay como servidor SMTP **sem autenticação** e **sem TLS**
(em `127.0.0.1` nesta máquina, ou no IP da máquina para outras da rede):

| Campo | Valor |
|---|---|
| Host | `127.0.0.1` (ou `<IP-da-máquina>` da rede local) |
| Porta | `25` |
| Usuário / senha | *(vazio)* |
| Segurança | nenhuma |
| Remetente (MAIL FROM / From) | e-mail de uma das contas ativas (define qual conta upstream será usada; se não bater com nenhuma, usa a conta padrão) |

Exemplo em Python:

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

O relay reescreve o cabeçalho `From` para o remetente da conta escolhida
(exigência do M365/Google), garante `Date` e `Message-ID` quando ausentes e
responde `250` somente depois de gravar a mensagem no spool.

### Fila, logs e operação

- **Logs:** `journalctl -u email-relay -f` e, via rsyslog (facility `mail`),
  a cópia do relay em `/var/log/mail.log` — sem duplicar no `/var/log/syslog`
  genérico. A regra fica em `/etc/rsyslog.d/30-email-relay.conf` e é removida
  pelo `--uninstall`.
- **Fila:** `flush` força a entrega imediata (zera o backoff); `purge` limpa
  `dead/` por padrão (`--new` inclui pendentes; pede confirmação sem
  `--yes`); `retry ID` devolve uma mensagem ao fluxo (inclusive de `dead/`).
  Falha da conta (token/senha, remetente recusado) segura a mensagem em
  `new/` (até 1 h entre tentativas, 5 dias no total); recusa definitiva do
  provedor (5xx) vai direto para `dead/`. Detalhes na seção 05 da documentação.

## Configuração (config.json)

Caminho padrão: `~/.config/email-relay/config.json` (ou `$EMAIL_RELAY_CONFIG`).
Na instalação como serviço, o exemplo usa `/etc/email-relay/config.json`.

```json
{
  "listen_host": "0.0.0.0",
  "listen_port": 25,
  "web_listen_host": "0.0.0.0",
  "web_listen_port": 8501,
  "max_message_size_mb": 25,
  "max_attempts": 8,
  "language": "pt-BR",
  "accounts": [ "..." ]
}
```

O spool fica ao lado do config (`spool/new`, `spool/cur`, `spool/dead`).
Reinicie o servidor após mudar `listen_host`/`listen_port` (ou use a aba
Rede da web, que já reinicia). `0.0.0.0` = localhost + rede local;
`127.0.0.1` = somente esta máquina.

### Como serviço (systemd)

Use o instalador (`sudo ./install.sh`) — ele gera a unit com os caminhos e
permissões corretos, incluindo `AmbientCapabilities=CAP_NET_BIND_SERVICE`
para a porta 25. O arquivo `email-relay.service` no projeto é o modelo
genérico equivalente, para referência.

## Publicar no Git

O repositório local já está inicializado (branch `main`, identidade de commit
Vagner Fonseca <vagner@vagner.net.br>) e a versão atual está etiquetada.
Para publicar manualmente, crie o repositório **vazio** no GitHub/GitLab e
associe o remoto — nenhum segredo vai junto (o `.gitignore` bloqueia
`config.json`, `secret.key`, spool, `.eml` e `.txt` preenchidos):

```bash
# estado atual: git log --oneline   (confira o último commit)
git remote add origin <URL_DO_SEU_REPOSITORIO>
git push -u origin main
git push origin --tags
```

Antes do push, confira `git status` e `git ls-files` para garantir que nenhum
segredo entrou. Para uma nova versão, atualize `CITATION.cff`/`CHANGELOG.md`,
faça o commit e mova a tag (ex.: `v1.0.1`). Veja
[docs/07-desenvolvimento.md](docs/07-desenvolvimento.md).

## Licença

AGPL-3.0-or-later. Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>.
Texto completo em [LICENSE](LICENSE); cada arquivo-fonte traz o cabeçalho
SPDX correspondente.

## Limites e observações importantes

- **Porta 25 de entrada não é necessária**: o relay envia pelo provedor
  (587/465), então a porta 25 de saída do seu servidor não precisa estar
  liberada — mas o provedor pode aplicar limites de envio (M365: ~10.000
  destinatários/dia por caixa; Gmail: ~500/dia em contas pessoais).
- **Entregabilidade**: como quem envia é o M365/Google, valem SPF/DKIM/DMARC
  do provedor. O `From` é forçado para o remetente da conta; remetentes
  arbitrários serão recusados pelo upstream (e a mensagem vai para retry/dead).
- **Sem autenticação local por desenho**: proteja a porta com firewall
  (padrão `0.0.0.0` = localhost + rede local; restrinja a `127.0.0.1` pela
  aba Configurações se a máquina tiver outros usuários ou estiver em rede não confiável).
- **Uma instância por config**: rode um único `main.py run` por arquivo de
  config/spool; duas instâncias disputariam a mesma fila.
- Mensagens em `spool/dead/` **não** são reenviadas automaticamente: corrija a
  conta e rode `retry ID` (ou mova os arquivos de `dead/` para `new/`).

## Site institucional

A página de apresentação fica em `site/` (HTML/CSS/JS sem dependências, com
tema **automático/claro/escuro** e os mesmos quatro idiomas — seletor no
cabeçalho, `?lang=en`, textos em `site/i18n/<idioma>.json`) e é publicada pelo Git no branch `gh-pages`
deste repositório — em `https://fonsecavagner.github.io/email-relay/`.

Ela **não faz parte do código**: `site/` está no `.gitignore` e no
`.gitattributes` (`export-ignore`), então `git clone`, "Download ZIP" e
`git archive`/releases não recebem o site. Para publicar depois de editar:

```bash
scripts/publish_site.sh --dry-run   # confere
scripts/publish_site.sh             # publica em origin/gh-pages
```

E, uma única vez, no GitHub: **Settings → Pages → Source: Deploy from a
branch → `gh-pages` / (root)**. Detalhes em
[docs/09-site.md](docs/09-site.md).

## Apoie o projeto

Se você gostou do projeto, me pague uma pizza.

O Email Relay é livre e continua evoluindo com contribuições de quem usa. Sua contribuição é bem vinda.

**Pix: pix@vagnerfonseca.com.br**

Veja também [docs/10-apoio.md](docs/10-apoio.md).
