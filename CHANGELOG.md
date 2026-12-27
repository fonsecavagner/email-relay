# Changelog

Todas as mudanças relevantes deste projeto são documentadas aqui.
O formato segue [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e
o versionamento segue [SemVer](https://semver.org/lang/pt-BR/).

## [1.7.2] - 2026-12-27

### Corrigido
- Dois workers podiam enviar a mesma mensagem duas vezes: o worker relê a
  mensagem no disco depois de reservá-la e respeita o `next_retry`.
- Disco cheio apagava o e-mail guardado na pasta de queda: o arquivo só é
  removido depois de gravado na fila, ou se for inválido. Se o `.json` não
  pôde ser gravado, o `.eml` não fica sozinho na fila.
- Diretório, link ou FIFO `*.msg` travava o worker e ocupava a cota de 100
  arquivos. Agora são removidos sem bloquear; um que não pode ser removido
  gera **um** aviso no log, não um por segundo.
- Segredo ilegível ou erro inesperado deixava a mensagem presa em `cur/`:
  conta ilegível é ignorada (outras contas enviam), erro inesperado devolve
  a mensagem à fila e falha no histórico não provoca reenvio.
- **Tela web e TUI**: conta com segredo ilegível (chave trocada, backup sem
  `secret.key`) não derruba mais a página inteira. Ela aparece como
  *segredo ilegível* e pode ser regravada na própria tela; `status`,
  `validate` e `send-test` mostram uma mensagem clara.

### Alterado
- Falha da conta não move mais a mensagem para `dead/` na primeira tentativa:
  ela aguarda até 5 dias (`ACCOUNT_HOLD_SECONDS`), com novas tentativas a cada
  1 h no máximo. Depois de corrigir a conta, `flush` envia na hora. Isso vale
  também para "nenhuma conta ativa": a mensagem espera a configuração.

### CI
- Matriz Python 3.11 e 3.12 (o runner do GitHub para 3.10 falhava por
  pacote da imagem exigindo `streamlit>=1.69`). O programa continua
  aceitando 3.10.

### Pendente conhecido
- Queda brusca do processo entre o provedor aceitar e a gravação de volta da
  mensagem pode reenviar aos destinatários já entregues.

## [1.7.1] - 2026-12-26

### Corrigido
- **Tela web não gravava nada como serviço** (`OSError: [Errno 30] Read-only
  file system` ao trocar o idioma): a unit `email-relay-web.service` tinha
  `ProtectSystem=strict` sem `ReadWritePaths`, então `/etc/email-relay` ficava
  somente leitura. A unit (e a gerada pelo `install.sh`) agora libera o
  config e a fila de queda. Afetava idioma, senha, contas e traduções.
- Se o config ainda estiver somente leitura, a web não mostra mais traceback:
  o idioma vale só para a tela atual, com aviso e o comando
  `sudo email-relay language CÓDIGO`; as demais gravações mostram um aviso
  explicando como corrigir. `email-relay language` mostra erro claro.
- `test_webui.py`: novo cenário `somente-leitura`; `test_hardening.py`
  confere o `ReadWritePaths` das units e do `install.sh`.

Para atualizar: `cd /opt/email-relay && sudo git pull && sudo ./install.sh`
(regenera a unit) e depois `sudo systemctl restart email-relay-web`.

## [1.7.0] - 2026-12-26

### Idiomas (i18n)
- Interface web e tela em modo texto em **português do Brasil, inglês,
  espanhol e chinês simplificado (简体中文)**. O seletor fica no topo da web
  (e no login) e troca na hora; a TUI segue o mesmo `language` do config.
- Nova aba **Idiomas** na web: lista todas as frases com a situação
  (*Padrão*, *Personalizado*, *Falta tradução*, *Conflito de campos*),
  filtra, edita a tradução e salva em `<pasta do config>/locales/<idioma>.json`
  (0600, por cima da tradução padrão), restaura o padrão, baixa e envia o
  `.json` revisado (com confirmação).
- Português é o idioma de origem: a chave é o próprio texto em português;
  frase sem tradução aparece em português. Campos `{nome}` precisam ser
  mantidos (a tela avisa e recusa salvar com campos trocados).
- Novo módulo `i18n.py`, catálogos em `locales/` e ferramentas em `tools/`
  (`extract_strings.py`, `translate_locales.py`, `check_locales.py`).
- Novo comando `email-relay language [IDIOMA]` e opção
  `install.sh --language CÓDIGO` para o config novo.
- `test_i18n.py` e `test_webui.py` em quatro idiomas; a CI confere os
  catálogos (frases completas e mesmos campos).
- **Site**: os mesmos quatro idiomas, seletor no cabeçalho, `?lang=`,
  textos em `site/i18n/<idioma>.json` (`tools/site_i18n.py`); página 404
  também traduzida.

## [1.6.1] - 2026-12-26

### Comandos mais curtos
- Novo comando **`relay`** (`/usr/local/bin/relay`, instalado pelo
  `install.sh`): roda qualquer comando do `main.py` como o usuário do
  serviço, com o config de `/etc/email-relay`, **com ou sem sudo** — sem
  sudo, ele mesmo pede a senha. Exemplos:
  `relay ui` (tela de configuração), `relay validate [CONTA]`,
  `relay send-test [CONTA]`, `relay status`, `relay flush`, `relay retry ID`.
  Sem argumento abre a tela; `relay --help` mostra todos os comandos.
- `main.py tui` como atalho de `main.py ui`.
- O `/usr/local/sbin/email-relay` (já instalado) continua valendo:
  `sudo email-relay ui`, `sudo email-relay validate`.
- `--uninstall` remove agora sempre os atalhos `email-relay` e `relay`.

## [1.6.0] - 2026-12-26

### Interface
- **Tela de configuração (TUI) refeita no modelo da interface web**: cinco
  abas — **Início** (situação do relay, números de 24 h, último envio, último
  erro, exemplo de configuração das aplicações e atividade), **Contas**,
  **Fila** (grupos Com falha / Aguardando / Enviando, tabela e detalhe com
  erro e próxima tentativa), **Histórico** e **Ajuda**.
- Funções F6–F12 por aba (Contas: Nova, Salvar, Validar, Enviar teste,
  Excluir, Obter token, Importar .txt; Fila: Enviar pendentes, Tentar de
  novo, Apagar mensagem, Limpar fila) com botões clicáveis, além de **1–5**
  e F1–F5 para trocar de aba.
- Exclusões e limpeza da fila agora pedem confirmação numa janela (Esc
  cancela); sair ou trocar de conta com alteração pendente oferece
  **Salvar / Descartar / Cancelar**.
- Busca com **/** em Contas, Fila e Histórico, ajuda rápida com **?**,
  formulário em seções com só os campos que valem para o provedor e dica
  por campo, cores, mouse e modo ASCII (`EMAIL_RELAY_TUI_ASCII=1`).
- A tela não repinta o terminal inteiro a cada quadro (sem piscar e sem
  gasto de CPU/terminal), trata sequências de seta sem quebrar e desenha
  sem resíduos ao trocar de aba.
- `test_tui.py`: testes headless da TUI (tela falsa), incluídos no CI.

### Corrigido
- TUI antiga: cancelar a confirmação de exclusão ainda apagava a conta;
  trocar o provedor de uma conta existente sobrescrevia o nome da conta.

## [1.5.0] - 2026-12-26

### Interface
- **Tema escuro na interface web**: a tela sobe escura por padrão
  (`web_theme: "dark"` no config). Em **Configurações → Aparência → Tema desta
  tela** dá para trocar para **Claro**; ao salvar, o serviço web reinicia e a
  mudança vale na hora. Configs antigas, sem `web_theme`, já abrem escuras.
- Site: o seletor de tema no cabeçalho agora mostra o texto (**Automático**,
  **Claro**, **Escuro**) e não só o ícone.

### Segurança
- Senha da web em formato versionado `scrypt$<n>$<salt>$<digest>` com n=2^15
  (32 MiB) e re-hash automático de hashes antigos no primeiro login; custo
  lido do config limitado (4 KiB a 128 MiB) para um arquivo adulterado não
  virar DoS; verificação em tempo uniforme mesmo sem hash.
- Login protegido contra força bruta **por origem**: espera exponencial de
  0,5 s a 30 s, bloqueio de 10 min após 20 falhas e freio global alto. O
  contador global de 5 falhas (que trancava a tela para todos) saiu.
- Tenant Microsoft validado antes de entrar na URL do OAuth2; endpoint OAuth2
  só por HTTPS; resposta OAuth2 limitada a 256 KiB; cache de token limitado
  e com expiração.
- Tela web sobe com XSRF e CORS explícitos; aviso quando a chave TLS é
  legível por outros usuários ou o certificado não existe.
- Contas: aviso na tela ao desligar "Verificar certificado TLS" e ao enviar
  sem criptografia para servidor externo.
- Units systemd com `UMask=0077` (arquivos da fila 0600/0700),
  `RestrictAddressFamilies` e limite de reinícios (`StartLimitBurst`); a unit
  da web ganhou `ProtectSystem=strict`, `ProtectHome` e `PrivateTmp`.

### Estabilidade
- Encerramento gracioso em SIGTERM/SIGINT (systemctl stop/restart): fecha a
  porta, espera até 30 s o envio em andamento e sai com código 0.
- Porta SMTP aberta antes de iniciar os workers (bind com falha não deixa
  worker rodando à toa) e fila de conexões pendentes de 5 para 128.
- Worker com espera progressiva (até 30 s) em erro repetido; limitador de
  taxa remove IPs inativos da memória.
- Criação da `secret.key` atômica (hard link) e à prova de corrida entre
  daemon, web e CLI; ninguém lê chave meio-gravada.
- Conexão ao provedor com prazo total e no máximo 8 endereços tentados
  (antes: N endereços × timeout).

### Adicionado
- Site institucional (`site/`) com tema claro/escuro, publicado pelo branch
  `gh-pages` fora do download do código, e `scripts/publish_site.sh`.
- Documentação de apoio (Pix) e de publicação do site; `test_hardening.py`.
- CI com ruff, bandit, shellcheck, Python 3.10 e 3.12 e verificação do site.

### Corrigido
- `test_e2e.py` falhava em máquinas cujo único IP é link-local (169.254/16).

## [1.4.0] - 2026-12-25

### Adicionado
- Logout por inatividade na web, configurável em Configurações: 2, 5, 10
  (padrão), 15 ou 20 minutos.

## [1.3.0] - 2026-12-25

### Segurança
- Web com senha (scrypt) e HTTPS; segredos salvos não voltam ao navegador e não
  podem ser redirecionados a outro servidor sem redigitar.
- SMTP com redes permitidas, limites de taxa, conexões, linha e destinatários.
- Código instalado pertence ao root; unit SMTP endurecida.

### Corrigido
- Reenvio a destinatários já entregues; DATA truncado enfileirado.
- Erros temporários tratados como definitivos; failover entre contas.
- Conta perdida na renovação de token; fantasmas na fila; nome do remetente.
- Aba Rede vazia; rsyslog não instalado; atualização reabria a rede;
  sendmail do Postfix apagado; pacote do comando `mail`; token por IPv4.

### Adicionado
- Painel, fila e histórico com busca; OAuth2 pela web; aliases e administrador;
  workers, cache de token e reuso de conexão; fila local quando o daemon para;
  `email-relay web on|off|password`; `test_fixes.py`.

## [1.2.3] - 2026-12-25

### Corrigido

- **Múltiplos destinatários colados por vírgula** (`"a@ex.com,b@ex.com"`
  num argumento só, típico de `mail -s assunto "a@ex.com,b@ex.com"`, ou
  um `RCPT TO` malformado) eram gravados na fila como **um único
  destinatário** e o provedor devolvia `501 5.1.3 Invalid address`,
  jogando a mensagem para `dead/`. Agora `relay.split_recipients()`
  separa em `,`/`;` fora de `<...>` (preservando `Nome <email>`),
  deduplica e é aplicada nas três camadas: no shim de `sendmail`
  (argumentos posicionais e headers), no `RCPT` do servidor SMTP local
  e no `enqueue`/envio upstream do spool — inclusive mensagens antigas
  já mortas, cujo `retry` passa a entregar para cada endereço separado.
  Regressão coberta em `test_e2e.py`.

## [1.2.2] - 2026-12-25

### Corrigido

- Comando **`mailq` travava** esperando mensagem no stdin
  (`sys.stdin.buffer.read()`, Ctrl+C mostrava o traceback): o
  `/usr/bin/mailq` do Postfix é um symlink para `/usr/sbin/sendmail`, que
  passou a ser o shim de envio do relay — então o `mailq` “enviava” em vez
  de listar a fila. Agora o instalador instala um **`mailq` local**
  (`/usr/local/sbin/mailq` → `mailq-relay`, novo `mailq_local.py`) que
  lista a fila real do relay (`new/`/`cur/`/`dead/`, `--dead`, `-v` e
  detalhe por ID), e o shim roteia `sendmail -bp`/`-bq`/`-bl`/`-bv` e a
  invocação como `mailq`/`postqueue` (inclusive `/usr/bin/mailq` direto)
  para ele, sem nunca ler o stdin.
- Como root, o `mailq` procurava a fila em `~/.config/email-relay/spool`
  (vazio) em vez da fila do serviço; agora resolve para
  `/etc/email-relay/config.json` quando ele existe (respeitando
  `$EMAIL_RELAY_CONFIG` e spool de usuário com mensagens).
- Como usuário comum sem sudo, o spool do serviço (`/etc/email-relay/spool`,
  dono `emailrelay`) não é legível: o `mailq` agora avisa
  “rode com `sudo mailq`” em vez de lançar traceback de permissão —
  inclusive quando o próprio `stat` do config do serviço falha.

## [1.2.1] - 2026-12-25

### Corrigido

- Interface web quebrava ao abrir (`StopIteration`) quando havia conta
  cadastrada mas **nenhuma marcada como padrão**: a seleção inicial usava
  `next(gerador) or contas[0]`, e o `next` lançava exceção antes do `or`.
  Agora usa `next(gerador, contas[0])`. Novo `test_webui.py` (AppTest)
  cobre esse cenário e roda na CI.
- Botão **Enviar teste** da web sempre enviava para a própria conta em
  edição. Agora há o seletor **“Enviar teste para”**: qualquer conta
  cadastrada ou um e-mail digitado (`✏️ Outro e-mail`).

## [1.2.0] - 2026-12-25

### Adicionado

- Escuta em **todas as interfaces (`0.0.0.0`) por padrão**, tanto no SMTP
  (porta 25) quanto na interface web (porta 8501): além de `127.0.0.1`, o
  relay e a tela passam a responder também no **IP da rede local**, para
  outras máquinas enviarem e acessarem a configuração. Novos campos
  `web_listen_host`/`web_listen_port` no `config.json`; o instalador ganha
  `--web-host`/`--web-port` (além de `--host` para o SMTP).
- Aba **Rede** na interface web: mostra os IPs locais e o bind atual das
  portas 25/8501, **liga/desliga a exposição na rede** (`0.0.0.0` ×
  `127.0.0.1`) salvando no config e reiniciando os serviços pela própria
  tela, e liga/desliga/reinicia `email-relay` e `email-relay-web`
  separadamente. Instalador instala sudoers restrito
  (`/etc/sudoers.d/email-relay-web`): só `restart`/`stop`/`start` dessas
  duas units, sem senha.
- `web_launcher.py`: a unit web passa a ler o bind do `config.json`, para a
  troca pela aba Rede valer sem editar a unit na mão.

### Alterado

- Padrão de escuta de `127.0.0.1` para `0.0.0.0` (SMTP 25 e web 8501) no
  código, no instalador e nas units de referência; `main.py status` mostra
  as duas escutas. Sem autenticação local, proteja com firewall/VPN —
  restringir a `127.0.0.1` continua a um clique na aba Rede.

## [1.1.0] - 2026-12-25

### Adicionado

- Interface web amigável em Streamlit (`webui.py`) na porta **8501**
  (`http://127.0.0.1:8501`): abas Contas (criar/editar, Salvar, Validar,
  Enviar teste, Excluir), Fila (flush, limpar `dead`/tudo, `retry` por
  mensagem) e Importar (.txt). Usa o mesmo `config.json` e a mesma fila.
- Serviço web **separado** do daemon (`email-relay-web.service`): pode ser
  ligado/desligado (`systemctl stop/start/disable/enable email-relay-web`)
  sem afetar o relay da porta 25.
- Suporte a `mail` e `/usr/sbin/sendmail` (scripts):
  `sendmail_local.py` instalado como `/usr/local/sbin/sendmail-relay` e
  linkado em `/usr/sbin/sendmail`, entregando no relay local
  (`127.0.0.1:25`); `mail` (mailutils) configurado para usá-lo — sem
  instalar Postfix.
- Dependência `streamlit>=1.37` em `requirements.txt`; instalador atualiza
  as dependências do venv a cada execução.

### Corrigido

- `mail` e scripts não enviavam mesmo com o relay no ar: faltavam o comando
  `mail` e um `/usr/sbin/sendmail` válido (o do Postfix parado prendia a
  mensagem na fila morta). Agora ambos entregam no relay.

## [1.0.1] - 2026-12-25

### Adicionado

- Operação da fila por CLI e pela tela: `flush` (entrega imediata, zera o
  backoff), `purge` (limpa `dead/` por padrão; `--new` inclui pendentes;
  `--yes` dispensa confirmação) e `retry ID` (torna uma mensagem devida
  agora, inclusive tirando de `dead/`); botões **Flush fila** (F9) e
  **Limpar fila** (F10, confirmação em dois cliques) na tela de configuração.
- Logs do serviço também em `/var/log/mail.log` via rsyslog (facility
  `mail`, como o Postfix): unit com `SyslogIdentifier=email-relay` +
  `SyslogFacility=mail`, regra `/etc/rsyslog.d/30-email-relay.conf` sem
  duplicar no `/var/log/syslog`, instalada e removida pelo `install.sh`.
- Documentação atualizada (README e seções 01/02/04/05/07) com fila, logs,
  IPv4 e envio manual ao Git.

### Corrigido

- **Mensagens aceitas não saíam da máquina** em redes com IPv6 quebrado: a
  conexão com o provedor agora resolve o host preferindo IPv4 (`AF_INET`),
  o que elimina timeouts e o falso “STARTTLS não anunciado” com
  Google/Microsoft 365.
- Erros permanentes de autenticação/entrega (token inválido, `535`, 5xx) vão
  direto para `spool/dead/` na primeira tentativa, sem consumir retries.
- `mail.log` vazio: removido o envio via `/dev/log` (`SysLogHandler`), que o
  journald não repassa ao rsyslog; corrigidos a propriedade da regra
  (`$syslogfacility == '2'`) e o dono de `/var/log/mail.log`
  (`syslog:adm`), cuja permissão suspendia a action do rsyslog.

### Removido

- Handler syslog para `/dev/log` no `main.py` (log único em stderr/journal;
  a cópia no `mail.log` vem do rsyslog).

## [1.0.0] - 2026-12-25

### Adicionado

- Servidor SMTP local em Python escutando em `127.0.0.1:25` (como um Postfix
  local), sem autenticação local, para as aplicações da máquina;
- Fila em disco (spool `new`/`cur`/`dead`) com retry/backoff exponencial,
  fallback entre contas e reescrita do `From` para o remetente da conta;
- Múltiplas contas com presets Microsoft 365, Google e personalizado;
  autenticação por senha ou OAuth2 (XOAUTH2), com renovação e persistência
  automática de refresh tokens rotacionados;
- Tela de configuração em modo texto (curses) com botões Salvar, Validar,
  Enviar teste, Nova, Excluir, Obter token (fluxo OAuth2 guiado) e
  Importar txt;
- Importação de contas OAuth2 a partir de arquivo `.txt`
  (`import-oauth2`, botão F8) com modelo gerável (`oauth2-template`) e arquivo
  `modelo-conta-oauth2.txt`;
- Segredos criptografados em repouso (Fernet, chave `secret.key` 0600);
- Instalador de sistema `install.sh`: usuário dedicado, unit systemd com
  `CAP_NET_BIND_SERVICE` para a porta 25, parada do Postfix, atualização
  preservando config/fila e desinstalação com restauração do Postfix;
- Documentação completa em `docs/` (instalação, uso, importação,
  configuração, operação, segurança e desenvolvimento);
- Licença **AGPL-3.0-or-later**, `CITATION.cff`, templates de issue/PR e CI
  com teste ponta a ponta.

[1.2.2]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.2.2
[1.2.3]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.2.3
[1.2.1]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.2.1
[1.2.0]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.2.0
[1.1.0]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.1.0
[1.0.1]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.0.1
[1.0.0]: https://github.com/vagnerfonseca/email-relay/releases/tag/v1.0.0
