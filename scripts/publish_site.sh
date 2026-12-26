#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
#
# Publica o site (pasta site/) no branch órfão `gh-pages` deste repositório.
#
# O site NÃO faz parte do branch main: `site/` está no .gitignore e no
# .gitattributes (export-ignore). Quem clona o código, baixa o ZIP ou gera
# um release com `git archive` não recebe o site. O GitHub Pages serve o
# conteúdo do branch `gh-pages` em:
#
#     https://<usuario>.github.io/email-relay/
#
# (página de PROJETO; o site raiz do usuário, servido pelo repositório
# <usuario>.github.io, não é tocado por este script).
#
# Uso:
#   scripts/publish_site.sh                # publica em origin/gh-pages
#   scripts/publish_site.sh --dry-run      # monta e valida, sem enviar
#   scripts/publish_site.sh --repo git@github.com:usuario/email-relay.git
#   scripts/publish_site.sh -m "Nova versão do site"
#
# Depois da 1ª publicação, no GitHub: Settings -> Pages -> Source:
# "Deploy from a branch" -> gh-pages / (root).
set -euo pipefail
umask 022

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SITE_DIR="${ROOT}/site"
REMOTE=""
BRANCH="gh-pages"
DRY_RUN=0
MESSAGE=""

usage() {
  sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

die() { echo "ERRO: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --repo|--remote) [[ $# -ge 2 ]] || die "$1 exige um valor"; REMOTE="$2"; shift 2 ;;
    --branch) [[ $# -ge 2 ]] || die "--branch exige um valor"; BRANCH="$2"; shift 2 ;;
    -m|--message) [[ $# -ge 2 ]] || die "-m exige uma mensagem"; MESSAGE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "opção desconhecida: $1 (use --help)" ;;
  esac
done

[[ "$BRANCH" =~ ^[A-Za-z0-9._/-]+$ && "$BRANCH" != -* ]] || die "nome de branch inválido: ${BRANCH}"
command -v git >/dev/null || die "git não encontrado"

[[ -s "${SITE_DIR}/index.html" ]] || die "site/index.html não encontrado em ${SITE_DIR}"
# Nada que não deva ir para a web (segredos, chaves, certificados, backups).
forbidden="$(find "${SITE_DIR}" \( -name '.env*' -o -name '*.key' -o -name '*.pem' -o -name '*.crt' \
  -o -name '*.enc' -o -name '*.zip' -o -name '.git' -o -name '.DS_Store' -o -name '*.bak' \
  -o -name '*.py' -o -name '*.sh' -o -name 'config.json' -o -name 'secret.key' \) -print -quit)"
[[ -z "$forbidden" ]] || die "arquivo proibido em site/: ${forbidden}"

if [[ -z "$REMOTE" ]]; then
  REMOTE="$(git -C "$ROOT" remote get-url origin 2>/dev/null || true)"
  [[ -n "$REMOTE" ]] || die "sem remote 'origin'; informe --repo <url>"
fi
[[ "$REMOTE" =~ fonsecavagner/fonsecavagner\.github\.io ]] && \
  die "este script publica a página de projeto (gh-pages do próprio repositório); não use o repositório <usuario>.github.io"

if [[ -z "$MESSAGE" ]]; then
  VERSION="$(sed -n 's/.*data-version[^>]*>\(v[0-9][^<]*\)<.*/\1/p' "${SITE_DIR}/index.html" | head -n1)"
  MESSAGE="Publica site ${VERSION:+$VERSION }($(date -u +%Y-%m-%dT%H:%MZ))"
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/email-relay-site.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
cp -R "${SITE_DIR}/." "${WORK}/tree"
[[ -f "${WORK}/tree/.nojekyll" ]] || : >"${WORK}/tree/.nojekyll"

AUTHOR_NAME="${GIT_AUTHOR_NAME:-$(git -C "$ROOT" config user.name 2>/dev/null || echo 'Vagner Fonseca')}"
AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-$(git -C "$ROOT" config user.email 2>/dev/null || echo 'vagner@vagner.net.br')}"

echo "Site:    ${SITE_DIR} -> ${BRANCH}"
echo "Destino: ${REMOTE}"
echo "Arquivos: $(find "${WORK}/tree" -type f | wc -l | tr -d ' ')"
echo "Autor do commit: ${AUTHOR_NAME}"

if [[ "$DRY_RUN" == "1" ]]; then
  find "${WORK}/tree" -type f | sed "s|${WORK}/tree/|  |" | sort
  echo "Simulação concluída (nada foi enviado)."
  exit 0
fi

# Lease do force-push: só substitui o branch remoto se ele estiver na versão
# que lemos agora (não sobrescreve publicação feita de outra máquina).
CURRENT_SHA="$(git ls-remote --heads "$REMOTE" "refs/heads/${BRANCH}" 2>/dev/null | awk '{print $1}' | head -n1 || true)"
if [[ -n "$CURRENT_SHA" ]]; then
  LEASE="--force-with-lease=refs/heads/${BRANCH}:${CURRENT_SHA}"
else
  LEASE="--force-with-lease=refs/heads/${BRANCH}:"
fi

git -C "$WORK/tree" init -q -b "$BRANCH"
git -C "$WORK/tree" config core.autocrlf false
git -C "$WORK/tree" config gc.auto 0
git -C "$WORK/tree" add -A
GIT_AUTHOR_NAME="$AUTHOR_NAME" GIT_AUTHOR_EMAIL="$AUTHOR_EMAIL" \
GIT_COMMITTER_NAME="${GIT_COMMITTER_NAME:-$AUTHOR_NAME}" \
GIT_COMMITTER_EMAIL="${GIT_COMMITTER_EMAIL:-$AUTHOR_EMAIL}" \
  git -C "$WORK/tree" -c commit.gpgsign=false commit -q -m "$MESSAGE" \
    -m "Publicado por scripts/publish_site.sh a partir de site/ (fora do branch main)."
COMMIT="$(git -C "$WORK/tree" rev-parse --short HEAD)"

# LEASE pode ser vazio (sem --force-with-lease); split intencional.
# shellcheck disable=SC2086
git -C "$WORK/tree" push -q $LEASE "$REMOTE" "HEAD:refs/heads/${BRANCH}"
echo "Publicado ${COMMIT} em ${BRANCH}."
echo "GitHub Pages: Settings -> Pages -> Source: 'Deploy from a branch' -> ${BRANCH} / (root)"
