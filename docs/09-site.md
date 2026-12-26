# Site do projeto (GitHub Pages)

O Email Relay tem uma página de apresentação publicada pelo Git, mas **o site
não faz parte do download do código**.

| Onde | O quê |
| --- | --- |
| Branch `main` | Só o código. A pasta `site/` está no `.gitignore` e no `.gitattributes` (`export-ignore`), então `git clone`, "Download ZIP" e `git archive`/releases não trazem o site. |
| Branch `gh-pages` | Só o site (HTML/CSS/JS estáticos, gerados a partir de `site/`). |
| URL | `https://fonsecavagner.github.io/email-relay/` (página **de projeto**, independente do site raiz `fonsecavagner.github.io`). |

## Publicar

1. Edite os arquivos em `site/` (`index.html`, `styles.css`, `theme.js`,
   `404.html`, `favicon.svg`, `robots.txt`).
2. Confira o resultado:

   ```bash
   scripts/publish_site.sh --dry-run
   ```

3. Publique (cria/substitui o branch órfão `gh-pages` com segurança,
   `--force-with-lease`):

   ```bash
   scripts/publish_site.sh
   ```

O script recusa arquivos perigosos em `site/` (`.env`, `*.key`, `*.pem`,
`*.crt`, `*.enc`, `*.zip`, `config.json`, `secret.key`, `*.py`, `*.sh`) e se
recusa a publicar no repositório `<usuario>.github.io` (site raiz).

## Ativar o GitHub Pages (uma vez)

No GitHub: **Settings → Pages → Build and deployment → Source: "Deploy from a
branch"** → Branch **`gh-pages`**, pasta **`/ (root)** → **Save**. Em poucos
minutos o site fica em `https://fonsecavagner.github.io/email-relay/`.

Pela API:

```bash
gh api -X POST repos/fonsecavagner/email-relay/pages \
  -f 'source[branch]=gh-pages' -f 'source[path]=/'
# se já existir: -X PUT, e se a fonte era outra: -f build_type=legacy
```

## Tema claro/escuro

O botão **Tema** do cabeçalho (com o nome do modo atual) alterna **automático →
claro → escuro**; a escolha fica
no `localStorage` do navegador e o "automático" segue o tema do sistema.

## Apoie o projeto

O bloco de apoio aparece no topo do site (e no rodapé) com o texto:

> Se você gostou do projeto, me pague uma pizza.
> O Email Relay é livre e continua evoluindo com contribuições de quem usa. Sua contribuição é bem vinda.
> Pix: pix@vagnerfonseca.com.br

O botão **Copiar chave Pix** usa a API de área de transferência (com
alternativa para navegadores antigos e conexões sem HTTPS).
