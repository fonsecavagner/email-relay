#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""Teste da interface web (Streamlit AppTest) sem subir servidor.

Cobre o caminho que quebrava a tela: conta cadastrada mas nenhuma marcada
como padrao (is_default=False) — a selecao inicial nao pode lancar
StopIteration. Tambem exercita config vazia, conta padrao explicita e a
traducao (pt-BR, en, es, zh-Hans).

Cada cenario roda num processo filho proprio: o ConfigStore da web e
cacheado por recurso (@st.cache_resource) e a chave de segredos pertence ao
config de cada cenario, entao reaproveitar o processo misturaria lojas.
Uso: .venv/bin/python test_webui.py [cenario] [idioma]
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SCENARIOS = ("sem-padrao", "vazio", "com-padrao", "login", "somente-leitura", "segredo-ilegivel")
LANGUAGES = ("pt-BR", "en", "es", "zh-Hans")
# rotulo do campo de destino do teste em cada idioma (locales/<idioma>.json)
DESTINO = {"pt-BR": "Enviar teste para", "en": "Send test to",
           "es": "Enviar prueba a", "zh-Hans": "发送测试邮件至"}


def _run_scenario(name: str, language: str = "pt-BR") -> int:
    """Roda UM cenario neste processo (filho). Retorna 0 se a tela abriu."""
    cfg = Path(os.environ["WEBUI_TEST_CONFIG"])
    # A webui resolve o config por EMAIL_RELAY_CONFIG: aponta para o
    # temporario do cenario (com a sua propria secret.key) antes de rodar.
    os.environ["EMAIL_RELAY_CONFIG"] = str(cfg)
    from config import ConfigStore, hash_password, new_account

    store = ConfigStore(str(cfg))

    hashed = hash_password("senha-de-teste")
    store.update_settings(web_password=hashed, language=language)

    def add(**overrides):
        acc = new_account()
        acc.update(
            name="Servico Teste",
            provider="microsoft365",
            host="smtp.office365.com",
            port=587,
            security="starttls",
            username="svc@empresa.com.br",
            auth_method="oauth2",
            client_id="abc-123",
            refresh_token="token-falso",
            enabled=True,
            is_default=False,
        )
        acc.update(overrides)
        return store.persist_account(acc)

    if name == "sem-padrao":
        add(is_default=False)
    elif name == "com-padrao":
        add(name="Segunda", username="segunda@empresa.com.br", is_default=False)
        add(name="Padrao", username="padrao@empresa.com.br", is_default=True)
    elif name == "segredo-ilegivel":
        add(name="Boa", is_default=False)
        add(name="Quebrada", username="quebrada@empresa.com.br", is_default=True)
        broken = next(a for a in store.data["accounts"] if a["name"] == "Quebrada")
        broken["refresh_token"] = "enc:v1:lixo"
        store.save()
    elif name in ("vazio", "login", "somente-leitura"):
        pass
    else:
        print(f"cenario desconhecido: {name}")
        return 2

    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(HERE / "webui.py"), default_timeout=60)
    if name == "somente-leitura":
        # Servico com ProtectSystem=strict sem ReadWritePaths: o /etc fica
        # somente leitura (EROFS). Trocar o idioma nao pode dar traceback;
        # vale so nesta tela e um aviso explica como gravar de vez.
        import errno

        import config as _config

        def _readonly(*_a, **_kw):
            raise OSError(errno.EROFS, "Read-only file system")

        _config.atomic_write = _readonly
        at.run(timeout=60)
        if at.exception:
            print(f"[somente-leitura] EXCECAO na tela de login: {[e.value for e in at.exception]}")
            return 1
        picker = [s for s in at.selectbox if s.label == "Idioma"]
        if not picker:
            print(f"[somente-leitura] seletor de idioma ausente: {[s.label for s in at.selectbox]!r}")
            return 1
        picker[0].select("en").run(timeout=60)
        if at.exception:
            print(f"[somente-leitura] EXCECAO ao trocar o idioma: {[e.value for e in at.exception]}")
            return 1
        if not any(t.label == "Admin password" for t in at.text_input):
            print(f"[somente-leitura] idioma nao trocou na sessao: {[t.label for t in at.text_input]!r}")
            return 1
        # o aviso já sai no idioma novo (en)
        if not any("read-only" in w.value or "somente leitura" in w.value for w in at.warning):
            print(f"[somente-leitura] aviso de somente leitura ausente: {[w.value for w in at.warning]!r}")
            return 1
        senha = [t for t in at.text_input if t.label == "Admin password"]
        senha[0].set_value("senha-de-teste")
        at.button[0].click().run(timeout=60)
        if at.exception:
            print(f"[somente-leitura] EXCECAO ao entrar: {[e.value for e in at.exception]}")
            return 1
        tabs = [t.label for t in at.tabs]
        if "Languages" not in tabs:
            print(f"[somente-leitura] nao entrou (abas: {tabs!r})")
            return 1
        print("[ok] cenario 'somente-leitura': troca de idioma sem traceback e com aviso")
        return 0
    if name == "login":
        # sem sessao: a tela de login (seletor de idioma + senha) tem que abrir,
        # trocar de idioma e deixar entrar com a senha
        at.run(timeout=60)
        if at.exception:
            print(f"[login] EXCECAO na tela de login: {[e.value for e in at.exception]}")
            return 1
        picker = [s for s in at.selectbox if s.label in ("Idioma", "Language")]
        if not picker:
            print(f"[login] seletor de idioma ausente: {[s.label for s in at.selectbox]!r}")
            return 1
        picker[0].select("en").run(timeout=60)
        if at.exception:
            print(f"[login/en] EXCECAO: {[e.value for e in at.exception]}")
            return 1
        senha = [t for t in at.text_input if t.label == "Admin password"]
        if not senha:
            print(f"[login/en] campo de senha em ingles nao encontrado: "
                  f"{[t.label for t in at.text_input]!r}")
            return 1
        senha[0].set_value("senha-de-teste")
        at.button[0].click().run(timeout=60)  # formulário: os dois juntos
        if at.exception:
            print(f"[login/en] EXCECAO ao entrar: {[e.value for e in at.exception]}")
            return 1
        tabs = [t.label for t in at.tabs]
        if "Languages" not in tabs:
            print(f"[login/en] nao entrou (abas: {tabs!r})")
            return 1
        print(f"[ok] cenario 'login': tela de login em en, troca e entrada")
        return 0
    at.session_state["auth"] = hashed  # ja autenticado
    at.run(timeout=60)
    if name == "segredo-ilegivel":
        # chave trocada/backup sem secret.key: pagina abre, marca a conta e
        # deixa regravar; as outras contas continuam normais
        labels = [str(e.value) for e in at.error] + [w.value for w in at.warning]
        if not any("segredo ilegível" in v for v in labels):
            print(f"[segredo-ilegivel] aviso ausente: {labels!r}")
            return 1
        radios = [r for r in at.radio if r.label == "Contas"]
        options = [str(o) for o in (radios[0].options if radios else [])]
        if not any("Quebrada" in o and "segredo ilegível" in o for o in options):
            print(f"[segredo-ilegivel] rotulo sem marca: {options!r}")
            return 1
        # trocar de conta no mesmo AppTest quebra no get_widget_states do
        # proprio AppTest (chaves do formulario mudam); abre um por conta.
        for label, index, esperado in (("quebrada", 1, True), ("boa", 0, False)):
            at2 = AppTest.from_file(str(HERE / "webui.py"), default_timeout=60)
            at2.session_state["auth"] = hashed
            at2.session_state["selected"] = store.data["accounts"][index]["id"]
            at2.run(timeout=60)
            if at2.exception:
                print(f"[segredo-ilegivel] EXCECAO na conta {label}: {[e.value for e in at2.exception]}")
                return 1
            aviso = any("Segredo desta conta ilegível" in e.value for e in at2.error)
            if aviso != esperado:
                print(f"[segredo-ilegivel] conta {label}: aviso={aviso} "
                      f"({[e.value for e in at2.error]!r})")
                return 1
        print("[ok] cenario 'segredo-ilegivel': conta quebrada marcada e regravavel, boa normal")
        return 0
    if at.exception:
        print(f"[{name}/{language}] EXCECAO na tela:")
        for exc in at.exception:
            for line in (getattr(exc, "stack_trace", None) or [str(exc)]):
                print("   ", line)
        return 1
    titles = [t.value or "" for t in at.title]
    if not any("Email Relay" in t for t in titles):
        print(f"[{name}/{language}] titulo nao renderizou: {titles!r}")
        return 1
    if language != "pt-BR":
        # os rotulos das abas tem que ser os do catalogo do idioma escolhido
        from i18n import translator_for
        tr = translator_for(store.path, {"language": language})
        expected_tabs = [tr.tr(t) for t in ("Início", "Contas", "Adicionar conta", "Fila",
                                            "Histórico", "Configurações", "Idiomas", "Ajuda")]
        tabs = [t.label for t in at.tabs]
        if tabs != expected_tabs:
            print(f"[{name}/{language}] abas fora do catalogo: {tabs!r} != {expected_tabs!r}")
            return 1
    destinos = [t for t in at.text_input if t.label == DESTINO[language]]
    if not destinos:
        print(f"[{name}/{language}] campo {DESTINO[language]!r} nao encontrado: "
              f"{[t.label for t in at.text_input]!r}")
        return 1
    if name == "com-padrao":
        destinos[0].set_value("outro@exemplo.com").run(timeout=60)
        if at.exception:
            print("[com-padrao] EXCECAO ao trocar o destino do teste")
            return 1
    print(f"[ok] cenario '{name}' ({language}): tela abre sem excecao")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in SCENARIOS:
        return _run_scenario(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "pt-BR")

    failures = []
    runs = [(name, "pt-BR") for name in SCENARIOS] + [("sem-padrao", lang) for lang in LANGUAGES[1:]]
    for name, lang in runs:
        tmp = Path(tempfile.mkdtemp(prefix="webui-test-"))
        cfg = tmp / "config.json"
        env = dict(os.environ, WEBUI_TEST_CONFIG=str(cfg))
        env.pop("EMAIL_RELAY_CONFIG", None)
        proc = subprocess.run(
            [sys.executable, str(HERE / "test_webui.py"), name, lang],
            cwd=str(HERE),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        out = "\n".join(
            line for line in (proc.stdout + proc.stderr).splitlines()
            if "missing ScriptRunContext" not in line
        ).strip()
        print(out[-2000:] if out else f"({name}/{lang}: sem saida, codigo {proc.returncode})")
        if proc.returncode != 0:
            failures.append(f"{name}/{lang}")

    if failures:
        print(f"\nFALHA nos cenarios: {failures}")
        return 1
    print("\nTODOS OS TESTES DA WEB PASSARAM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
