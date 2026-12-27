<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# Documentação do Email Relay

Índice da documentação completa. Para uma visão geral rápida, comece pelo
`README.md` da raiz.

| Guia | Conteúdo |
|---|---|
| [01 — Instalação](01-instalacao.md) | Instalador de sistema (porta 25/systemd), instalação manual, verificação, desinstalação |
| [02 — Uso](02-uso.md) | Como as aplicações enviam, comportamento da fila/retry, comandos da CLI e a tela de configuração |
| [03 — Importação de contas (.txt)](03-importacao.md) | Modelo do arquivo, chaves, como importar (CLI e tela) e de onde vem o refresh token |
| [04 — Configuração](04-configuracao.md) | `config.json`, estrutura de conta, provedores Microsoft 365/Google/personalizado, OAuth2 passo a passo |
| [05 — Operação e troubleshooting](05-operacao.md) | Logs (journal + `/var/log/mail.log` via rsyslog), spool/`dead`, `flush`/`purge`/`retry`, backoff, espera da conta (5 dias), problemas comuns, backup/restauração e atualização |
| [06 — Segurança](06-seguranca.md) | Modelo de confiança do relay local, segredos em repouso, privilégio mínimo na porta 25 |
| [07 — Desenvolvimento](07-desenvolvimento.md) | Estrutura do repositório, testes, convenções e como publicar uma versão |
| [09 — Site (GitHub Pages)](09-site.md) | Página de apresentação publicada pelo branch `gh-pages`, fora do download do código, com tema claro/escuro |
| [10 — Apoie o projeto](10-apoio.md) | Como contribuir e apoiar (Pix) |

Arquivos relacionados: `modelo-conta-oauth2.txt` (modelo de importação),
`CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md` e `LICENSE`
(AGPL-3.0-or-later) na raiz do repositório.
