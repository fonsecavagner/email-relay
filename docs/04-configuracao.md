<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
-->
# 04 — Configuração

## Onde ficam os arquivos

| Arquivo | Caminho (serviço) | Caminho (manual) |
|---|---|---|
| Configuração | `/etc/email-relay/config.json` | `~/.config/email-relay/config.json` |
| Chave dos segredos | `/etc/email-relay/secret.key` | ao lado do config |
| Fila (spool) | `/etc/email-relay/spool/{new,cur,dead}` | ao lado do config |
| Traduções ajustadas | `/etc/email-relay/locales/<idioma>.json` | `<pasta do config>/locales/` |

O caminho do config pode ser definido com a variável de ambiente
`EMAIL_RELAY_CONFIG`. O spool e a chave sempre ficam **ao lado** do config.

## `config.json`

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

| Campo | Padrão | Efeito |
|---|---|---|
| `listen_host` | `0.0.0.0` | Endereço de escuta SMTP. `0.0.0.0` = localhost **e** rede local; `127.0.0.1` = somente esta máquina (ver seção 06) |
| `listen_port` | `25` | Porta local (a do Postfix). Exige capability/root abaixo de 1024 |
| `web_listen_host` | `0.0.0.0` | Endereço de escuta da interface web (8501). Mesma regra do `listen_host` |
| `web_listen_port` | `8501` | Porta da interface web |
| `max_message_size_mb` | `25` | Tamanho máximo aceito por mensagem (`552` acima disso) |
| `max_attempts` | `8` | Tentativas de entrega antes de mover para `spool/dead/` |
| `language` | `pt-BR` | Idioma da tela web e da TUI: `pt-BR`, `en`, `es`, `zh-Hans` (aceita `pt`, `en-US`, `zh_CN`...). Mude pelo seletor da web, pela aba **Idiomas** ou por `email-relay language en` |
| `accounts` | `[]` | Contas de envio (gerencie pela tela ou pelo `.txt`) |

## Idiomas (tradução da interface)

O português do Brasil é o idioma de origem: no código, a chave de cada
frase é o próprio texto em português (`_("Salvar")`), então uma frase sem
tradução aparece em português, nunca em branco.

| Arquivo | O quê |
|---|---|
| `/opt/email-relay/locales/pt-BR.json` | Lista das frases do código (gerada por `tools/extract_strings.py`) |
| `/opt/email-relay/locales/en.json`, `es.json`, `zh-Hans.json` | Traduções padrão (`{"texto pt": "translation"}`) |
| `/etc/email-relay/locales/<idioma>.json` | Ajustes do administrador; prevalecem sobre o padrão. Gravado pela aba **Idiomas** com permissão 0600 |

Pela tela web, a aba **Idiomas** mostra cada frase com a situação
*Padrão*, *Personalizado*, *Falta tradução* ou *Conflito de campos* (a
tradução precisa ter os mesmos campos `{nome}` do original), permite
filtrar, salvar, restaurar o padrão, baixar o `.json` e enviar um `.json`
revisado (com confirmação antes de aplicar). Para manter um ajuste no
repositório, copie o conteúdo de `<pasta do config>/locales/<idioma>.json`
para `locales/<idioma>.json` do projeto.

Mudanças em `accounts` são relidas pelo serviço em execução; mudanças em
`listen_*`/`web_listen_*` exigem reiniciar os serviços
(`systemctl restart email-relay email-relay-web`) — ou use a aba **Configurações**
da interface web, que grava esses campos e reinicia tudo pela tela.

## Estrutura de uma conta

```json
{
  "id": "uuid-gerado-na-criacao",
  "name": "Financeiro M365",
  "provider": "microsoft365",
  "host": "smtp.office365.com",
  "port": 587,
  "security": "starttls",
  "username": "financeiro@empresa.com.br",
  "from_address": "financeiro@empresa.com.br",
  "auth_method": "oauth2",
  "password": "enc:v1:...",
  "client_id": "...",
  "client_secret": "enc:v1:...",
  "tenant": "empresa.com.br",
  "refresh_token": "enc:v1:...",
  "enabled": true,
  "is_default": true,
  "verify_tls": true,
  "timeout": 20
}
```

Campos gravados com o prefixo `enc:v1:` são segredos criptografados com
Fernet (chave em `secret.key`, permissão `0600`): `password`, `client_secret`
e `refresh_token`. Editar o JSON manualmente é possível, mas prefira a tela ou
a importação `.txt` para não gravar segredo em texto puro por engano (o relay
lê texto puro legado, mas o correto é criptografado).

## Provedores e autenticação

| Provedor | Host padrão | Porta | Segurança | Senha | OAuth2 |
|---|---|---|---|---|---|
| Microsoft 365 | `smtp.office365.com` | 587 | STARTTLS | Só com **SMTP AUTH habilitado no tenant** e na caixa (a Microsoft bloqueia Basic Auth na maioria dos tenants) | **Recomendado**: app no Azure AD com `SMTP.Send` |
| Google | `smtp.gmail.com` | 587 | STARTTLS | **Senha de app** (requer verificação em 2 etapas) | Client ID/Secret do Google Cloud Console |
| Personalizado | o que você informar | 587/465/25 | STARTTLS/SSL/nenhuma | senha do servidor | manual (cole o refresh token no `.txt`) |

### Microsoft 365 / OAuth2 (passo a passo)

1. No Azure Portal (App registrations), registre um aplicativo e adicione a
   permissão de API **Office 365 Exchange Online → SMTP.Send** (delegada). Se
   o app for confidencial, crie um client secret.
2. Na tela, crie a conta: provedor *Microsoft 365*, autenticação *oauth2*,
   usuário = e-mail da caixa, Tenant = `common` (ou o domínio do tenant),
   Client ID (e Secret, se houver).
3. Pressione **Obter token** (F11): a tela mostra um código de ativação. Abra
   `https://microsoft.com/devicelogin`, informe o código e autorize com a
   conta da caixa. O refresh token é preenchido — pressione **Salvar** (F7).
   Alternativa: preencher o `.txt` e importar (seção 03).

### Google / OAuth2 (passo a passo)

1. No Google Cloud Console, crie um projeto, habilite a **API do Gmail** e
   crie credenciais OAuth 2.0 do tipo *Web application*, com
   `http://localhost:53682/` como URI de redirecionamento autorizado.
2. Na tela: provedor *Google*, autenticação *oauth2*, usuário = e-mail,
   Client ID e Client Secret.
3. **Obter token** (F11): abra a URL exibida, autorize, copie o parâmetro
   `code` da URL final (o navegador tentará abrir `localhost:53682` — página
   vazia é normal) e cole na tela. Salve com F7. Alternativa: `.txt` (seção 03).

## Seleção de conta por mensagem

Para cada mensagem, a ordem de tentativa é: conta cujo usuário/`from_address`
bate com o remetente → conta padrão (`is_default`) → demais contas ativas.
Desativar uma conta (`enabled=false`) a tira da rotação sem apagar seus dados.

## Conexão com o provedor (IPv4 preferencial)

Ao conectar no provedor, o relay resolve o host **filtrando endereços IPv4
(`AF_INET`) primeiro** e só usa IPv6 se não houver IPv4. Isso é deliberado:
em redes com IPv6 quebrado/mal configurado, a conexão IPv6 para
`smtp.gmail.com`/`smtp.office365.com` falhava com erros confusos (timeout ou
“STARTTLS não anunciado”), e a mensagem nunca saía da máquina. Com a
preferência IPv4, a entrega funciona nas redes típicas de servidor Linux.
