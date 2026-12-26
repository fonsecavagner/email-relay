<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 06 — Segurança

## Modelo de confiança (leia antes de expor qualquer porta)

O relay local **não autentica** quem entrega mensagens nele — por desenho:
ele existe para as aplicações da própria máquina, como um Postfix local.
Consequência direta: **quem alcança a porta de escuta consegue enviar e-mail
usando as suas contas**. Portanto:

- O padrão é **`listen_host=0.0.0.0`** (localhost **e** rede local) — outras
  máquinas da LAN podem enviar. Se a rede não for confiável, restrinja para
  **`127.0.0.1`** (só esta máquina alcança) pela aba **Configurações** da interface
  web ou no config + restart.
- Escutando em `0.0.0.0`, restrinja com firewall/VPN e aceite o risco
  explicitamente — não há autenticação local para compensar.
- Em máquinas multiusuário, qualquer usuário local pode enviar pelas contas
  configuradas. Se isso é inaceitável, não é o relay certo para esse host.

O relay também **não** é um servidor de entrada: não escuta MX público, não
recebe e-mail da internet e não faz DKIM próprio (a entrega usa SPF/DKIM do
provedor). Não o exponha como servidor de correio público.

## Interface web (Streamlit, porta 8501)

A tela web (`webui.py`) **não tem autenticação própria**: ela confia no mesmo
modelo do relay. Por padrão escuta em **`0.0.0.0:8501`** (localhost e rede
local), configurável em `web_listen_host`/`web_listen_port`. Quem alcança
essa porta pode alterar contas (incluindo segredos), validar/enviar testes
e operar a fila. Portanto:

- Não exponha a 8501 na rede sem um proxy com autenticação/TLS na frente.
- Para restringir só a esta máquina sem parar a tela, use a aba **Configurações**
  (“Somente esta máquina”) — ela grava o config e reinicia os serviços.
- Se a tela web não for necessária, desligue o serviço separado
  (`sudo systemctl disable --now email-relay-web`) — o daemon da porta 25
  continua funcionando normalmente sem ela.
- A aba **Configurações** reinicia/para os serviços por um sudoers restrito
  (`/etc/sudoers.d/email-relay-web`): apenas `restart`/`stop`/`start` de
  `email-relay` e `email-relay-web`, sem senha, como `root` a partir do
  usuário de serviço. Não há outro comando liberado; remova o arquivo se
  não quiser esse controle pela tela.

### Logout por inatividade

Em **Configurações > Sessão**, escolha 2, 5, 10 (padrão), 15 ou 20 minutos
(`web_idle_minutes` no config.json). Contam mouse, teclado e toque; a atualização
automática do painel não renova o prazo.

## Segredos em repouso

- Senhas, client secrets e refresh tokens são gravados no `config.json`
  criptografados com Fernet (`enc:v1:...`); a chave fica em `secret.key`
  (permissão `0600`, mesmo diretório do config).
- `config.json` e `secret.key` são gravados com permissão `0600` e pertencem
  ao usuário de serviço (`emailrelay`).
- **Backup dos dois juntos.** Perder a `secret.key` significa perder todos os
  segredos (reemita os tokens/senhas).
- O `.txt` de importação contém segredos em texto puro: trate-o como material
  sigiloso, não o versione (o `.gitignore` já bloqueia `conta*.txt`) e
  apague-o após importar.

## Privilégio mínimo na porta 25

A porta 25 é privilegiada (<1024). Em vez de rodar como root, o serviço roda
como o usuário dedicado `emailrelay` e recebe **somente**
`CAP_NET_BIND_SERVICE` via `AmbientCapabilities`/`CapabilityBoundingSet` na
unit gerada pelo instalador.

## Rede de saída

O relay conecta nos provedores (587/465). A porta 25 de **saída** do servidor
não precisa estar liberada. Mantenha a verificação TLS ligada
(`verify_tls=true`); desligá-la expõe credenciais/tokens a MITM.

## Reportar vulnerabilidades

Veja `SECURITY.md` na raiz do repositório. Por favor, não abra issue pública
para falhas que exponham segredos ou permitam envio não autorizado.
