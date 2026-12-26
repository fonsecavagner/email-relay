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
   `i18n.js`, `i18n/*.json`, `404.html`, `favicon.svg`, `robots.txt`).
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

## Idiomas do site

O site fala português do Brasil (padrão), inglês, espanhol e chinês
simplificado. O seletor fica no cabeçalho (e no canto da página 404) e a
escolha fica no `localStorage` do navegador; também dá para forçar pela URL:
`?lang=en`, `?lang=es`, `?lang=zh-Hans`. Sem escolha, vale o idioma do
navegador; se ele não for um dos quatro, o site abre em português.

O HTML continua escrito em português, e cada texto traz `data-i18n="chave"`
(atributos como `alt`/`aria-label`/`content` usam `data-i18n-attr`). O
`i18n.js` carrega `i18n/<idioma>.json` e troca os textos no lugar; chave sem
tradução fica em português. Para mudar um texto:

```bash
python3 tools/site_i18n.py --extract   # regrava site/i18n/pt-BR.json a partir do HTML
python3 tools/site_i18n.py             # completa en/es/zh-Hans (OpenAI; preserva o que já existe)
python3 tools/site_i18n.py --check     # faltas, tags HTML ou campos {x} diferentes
```

A frase do Pix (*Se você gostou do projeto, me pague uma pizza.* e
`pix@vagnerfonseca.com.br`) fica igual em todos os idiomas.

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
