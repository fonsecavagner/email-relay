# Contribuindo com o Email Relay

Obrigado pelo interesse! Este projeto é mantido por **Vagner Fonseca
<vagner@vagner.net.br>** e licenciado sob a **AGPL-3.0-or-later** — ao
contribuir, você concorda em licenciar sua contribuição nos mesmos termos.

## Antes de começar

- Leia a [documentação](docs/README.md), em especial
  [07 — Desenvolvimento](docs/07-desenvolvimento.md);
- Abra uma issue antes de mudanças grandes, para alinhar o desenho;
- Nunca commite senhas, tokens, `config.json` preenchido ou `.txt` de conta
  (o `.gitignore` já bloqueia esses arquivos — mantenha assim).

## Ambiente

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python test_e2e.py   # deve passar antes e depois da sua mudanca
```

## Fluxo

1. Fork e branch a partir da `main`: `git checkout -b feat/minha-mudanca`;
2. Faça a mudança com testes e documentação atualizados (`README.md`/`docs/`);
3. Mantenha os cabeçalhos SPDX/AGPL nos arquivos novos ou alterados;
4. Abra o Pull Request usando o template — descreva o que muda e como testou.

## Convenções

- Python 3.10+, somente biblioteca padrão além de `cryptography`;
- Mensagens de commit curtas, no imperativo (ex.: `corrige retry do spool`);
- Sem segredos em texto puro: novos campos sensíveis entram em
  `SECRET_FIELDS` (`config.py`) para serem criptografados automaticamente.
