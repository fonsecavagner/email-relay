<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 03 — Importação de contas (arquivo .txt)

Além de preencher a tela, é possível importar uma conta **OAuth2** (Microsoft
365 ou Google) de um arquivo de texto simples — útil para provisionar várias
caixas, automatizar a configuração ou restaurar um ambiente. O mesmo mecanismo
aceita contas com senha (`auth_method=password`).

> **Segurança:** o `.txt` contém segredos em texto puro (refresh token, client
> secret, senha). Ele é apenas a **fonte de entrada**: depois de importar,
> guarde-o em local seguro ou apague-o. No `config.json`, tudo é gravado
> criptografado. **Nunca** versione um `.txt` preenchido (o `.gitignore` do
> projeto já bloqueia `conta*.txt`).

## Gerar o modelo

```bash
python3 main.py oauth2-template            # imprime o modelo
python3 main.py oauth2-template conta.txt  # grava em arquivo
# o repositório também traz o arquivo modelo-conta-oauth2.txt
```

## Modelo do arquivo

Uma conta por arquivo. Linhas `chave=valor`; `#` inicia comentário; linhas em
branco são ignoradas. Exemplo Microsoft 365:

```ini
# Conta Microsoft 365 (OAuth2)
provider=microsoft365
name=Financeiro M365
username=financeiro@empresa.com.br
from_address=financeiro@empresa.com.br
client_id=00000000-0000-0000-0000-000000000000
client_secret=
tenant=empresa.com.br
refresh_token=M.C517_...
enabled=true
is_default=false
```

Exemplo Google:

```ini
provider=google
name=Suporte Google
username=suporte@gmail.com
client_id=123456789012-abc.apps.googleusercontent.com
client_secret=GOCSPX-...
refresh_token=1//0g...
enabled=true
```

### Chaves aceitas

| Chave | Valores / padrão | Obrigatória |
|---|---|---|
| `provider` | `microsoft365` (`microsoft`, `office365`, `m365`), `google` (`gmail`), `custom` | sim |
| `name` | nome da conta (padrão: o `username`) | não |
| `username` | e-mail da caixa / usuário SMTP | **sim** |
| `from_address` | remetente From (padrão: o `username`) | não |
| `client_id` | ID do app OAuth2 | sim (OAuth2) |
| `client_secret` | segredo do app — **obrigatório no Google**; no M365 só se o app tiver segredo | condicional |
| `tenant` | `common`, `consumers` ou `<domínio>.onmicrosoft.com` (padrão: `common`; ignorado no Google) | não |
| `refresh_token` | refresh token OAuth2 | sim (OAuth2) |
| `auth_method` | `oauth2` (padrão) ou `password` | não |
| `password` | senha/senha de app (só com `auth_method=password`) | condicional |
| `host`, `port`, `security` | sobrescrevem o preset do provedor (`starttls`/`ssl`/`none`) | não |
| `timeout` | segundos (padrão 20) | não |
| `verify_tls` | `true`/`false` (padrão `true`) | não |
| `enabled`, `is_default` | `true`/`false` | não |

Sem `host`/`port`/`security`, valem os padrões do provedor:
`smtp.office365.com:587`/STARTTLS (Microsoft 365) e `smtp.gmail.com:587`/
STARTTLS (Google). Para `provider=custom`, informe `host` explicitamente.

## Importar

Pela linha de comando:

```bash
python3 main.py import-oauth2 conta.txt             # importa e salva
python3 main.py import-oauth2 conta.txt --validate  # importa e já valida no provedor
```

Pela tela de configuração: botão **Importar .txt** (F12, aba Contas) — informe o caminho do
arquivo e pressione Enter.

Como serviço (mesmo usuário e config do serviço):

```bash
sudo -u emailrelay env EMAIL_RELAY_CONFIG=/etc/email-relay/config.json \
  /opt/email-relay/.venv/bin/python /opt/email-relay/main.py import-oauth2 conta.txt --validate
```

### Comportamento

- O arquivo é **validado antes de salvar** (campos obrigatórios por provedor).
  Qualquer inconsistência é listada de uma vez e **nada é gravado**; o comando
  sai com código 2.
- A conta é gravada no `config.json` com senhas/tokens **criptografados**
  (`enc:v1:...`); o serviço em execução a enxerga sem reiniciar.
- Reimportar a mesma conta (mesmo provedor + usuário) **atualiza** a existente
  em vez de duplicar, preservando o `id`.
- `--validate` conecta no provedor e autentica logo após importar (sem enviar
  e-mail) e grava um refresh token rotacionado, se o provedor emitir um novo.

## De onde vem o `refresh_token`

O importador espera que você já tenha o refresh token. Há duas formas de
obtê-lo:

1. **Pela tela (F11, "Obter token")** — o fluxo guiado coloca o token direto no
   campo da conta; nesse caso o `.txt` é desnecessário.
2. **Manualmente** — registre um app OAuth2 no provedor (Azure AD para o
   Microsoft 365, com permissão delegada `SMTP.Send`; Google Cloud Console
   para o Google, com a API do Gmail habilitada), complete o fluxo de
   autorização no navegador e copie o `refresh_token` retornado para o `.txt`.

Depois de importar, o relay renova o access token sozinho a cada envio e
persiste refresh tokens rotacionados automaticamente.
