<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 07 — Desenvolvimento

## Estrutura do repositório

```
email-relay/
├── main.py            # CLI: ui, run, status, list, validate, send-test,
│                      #      import-oauth2, oauth2-template, flush, purge, retry
├── i18n.py            # tradução da interface (pt-BR de origem; en/es/zh-Hans)
├── locales/           # catálogos: pt-BR.json (frases do código) + traduções
├── tools/             # extract_strings.py, check_locales.py, translate_locales.py,
│                      #      site_i18n.py (textos do site)
├── config.py          # contas, presets, criptografia, OAuth2, parser do .txt,
│                      #      conexão upstream (preferência IPv4) e validação
├── relay.py           # servidor SMTP local, spool em disco, worker de entrega,
│                      #      retry/backoff, erro permanente -> dead/ e operação da fila
├── tui.py             # tela de configuração em modo texto (curses)
├── webui.py           # interface web Streamlit (porta 8501; serviço separado; abas Contas/Fila/Importar/Rede/Ajuda)
├── web_launcher.py    # sobe o Streamlit lendo web_listen_* do config (unit web)
├── sendmail_local.py  # shim /usr/sbin/sendmail -> relay local (mail/scripts)
├── mailq_local.py     # mailq local: lista a fila (spool) do relay; o shim roteia -bp/-bq para ele
├── install.sh         # instalador de sistema (systemd porta 25 + web 8501 em 0.0.0.0, rsyslog/mail.log, sendmail/mailq, sudoers da aba Configurações)
├── email-relay.service# units de referência (o instalador gera as reais)
├── email-relay-web.service
├── modelo-conta-oauth2.txt  # modelo do .txt de importação
├── test_e2e.py        # teste ponta a ponta com provedor SMTP falso
├── test_webui.py      # teste da tela web (Streamlit AppTest, sem servidor, 4 idiomas)
├── test_i18n.py       # tradutor e catálogos (chaves completas, campos {x}, 0600)
├── requirements.txt   # cryptography, streamlit
├── docs/              # esta documentação
└── LICENSE            # AGPL-3.0-or-later
```

## Ambiente de desenvolvimento

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m py_compile main.py config.py i18n.py relay.py tui.py webui.py web_launcher.py sendmail_local.py test_e2e.py test_webui.py test_tui.py test_i18n.py
```

## Testes

```bash
.venv/bin/python test_e2e.py
.venv/bin/python test_webui.py
.venv/bin/python test_i18n.py
.venv/bin/streamlit run webui.py --server.port 8501 --server.address 0.0.0.0   # confira a tela no navegador
```

O teste sobe um **provedor SMTP falso** local (exige AUTH, captura mensagens)
e um relay em porta alta com bind `0.0.0.0`, e verifica: senha gravada criptografada (`enc:v1:`,
`secret.key` 0600), round-trip de descriptografia, `validate`/`send-test`,
entrega pelo relay com `From` reescrito, escuta também no IP local da
máquina e o caminho sem conta ativa (mensagem fica na fila para retry). A
CI (`.github/workflows/ci.yml`) roda o mesmo teste a cada push/PR.

O `test_webui.py` roda a tela com o **AppTest** do Streamlit (sem servidor)
em três cenários — conta sem padrão marcada, config vazia e conta padrão
explícita — e falha se a tela lançar qualquer exceção ao abrir. Repete o
cenário principal em `en`, `es` e `zh-Hans` e confere que as abas saem do
catálogo do idioma.

O `test_tui.py` roda a TUI sem terminal (uma tela falsa que guarda o que foi
desenhado): abas, diálogos, alteração não salva, busca, mouse, modo ASCII,
terminal pequeno e as ações de cada aba. Para exercitar de verdade, use um
PTY real e envie as teclas de função no formato do terminal (ex.: xterm —
F2 = `ESC O Q`, F8 = `ESC [ 19 ~`).

## Convenções

- Python 3.10+, **somente biblioteca padrão** além de `cryptography`;
- Todo arquivo-fonte novo deve ter o cabeçalho SPDX/AGPL (veja os existentes)
  e manter a licença `AGPL-3.0-or-later`;
- Segredos **nunca** em texto puro no config: use `SecretStore` e os campos
  `SECRET_FIELDS` de `config.py`;
## Textos e tradução

Na interface (web e TUI) todo texto visível passa por `_("texto em português")`
(web) ou `t("texto em português")` (TUI), **sempre com o literal em
português** — é a chave da tradução. Depois de mexer nos textos:

```bash
python3 tools/extract_strings.py                 # regrava locales/pt-BR.json
python3 tools/translate_locales.py --locale es   # completa o que falta (usa OpenAI)
python3 tools/check_locales.py                   # chaves completas e mesmos {campos}
python3 tools/extract_strings.py --check         # a CI também roda isto
```

Revise as traduções geradas antes do commit (ou ajuste pela aba **Idiomas**).
Para textos do site, `tools/site_i18n.py` (ver `docs/09-site.md`).

- Mudanças de comportamento devem vir com teste atualizado e documentação em
  `docs/`/`README.md`;
- Commits em português ou inglês, mensagens curtas no imperativo.

## Publicar uma versão

1. Atualize `version`/`date-released` no `CITATION.cff` e o `CHANGELOG.md`;
2. Rode `py_compile`, `test_e2e.py` e o `install.sh` num ambiente limpo
   (confira a porta 25, `status`/`flush`/`purge`/`retry` e o `/var/log/mail.log`);
3. Commit e tag: `git tag vX.Y.Z`;
4. Gere o tarball a partir do Git (só arquivos versionados, sem segredos):
   `git archive --format=tar.gz --prefix=email-relay/ -o email-relay.tar.gz vX.Y.Z`;
5. Crie o repositório vazio no GitHub/GitLab, associe o remoto e empurre:
   `git remote add origin <URL> && git push -u origin main && git push origin --tags`
   (envio manual — confira antes `git status`/`git ls-files`).

Veja `CONTRIBUTING.md` para o fluxo de contribuições.
