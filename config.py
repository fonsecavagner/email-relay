#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Configuração, contas, presets e envio upstream do Email Relay.

As contas ficam em JSON (padrão: ~/.config/email-relay/config.json ou o caminho
em $EMAIL_RELAY_CONFIG). Senhas, client secrets e refresh tokens são gravados
criptografados com Fernet; a chave fica em `secret.key` ao lado do config
(permissão 0600). Sem a biblioteca `cryptography` nada é gravado em texto puro.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import smtplib
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

APP_NAME = "email-relay"
ENC_PREFIX = "enc:v1:"
SECRET_FIELDS = ("password", "client_secret", "refresh_token")

PROVIDER_ORDER = ["microsoft365", "google", "custom"]
PROVIDER_SHORT = {
    "microsoft365": "Microsoft 365",
    "google": "Google",
    "custom": "Personalizado",
}

PRESETS = {
    "microsoft365": {
        "label": "Microsoft 365",
        "host": "smtp.office365.com",
        "port": 587,
        "security": "starttls",
        "token_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "scope": "https://outlook.office365.com/SMTP.Send offline_access",
    },
    "google": {
        "label": "Google (Gmail / Workspace)",
        "host": "smtp.gmail.com",
        "port": 587,
        "security": "starttls",
        "token_url": "https://oauth2.googleapis.com/token",
        "scope": "https://mail.google.com/",
    },
    "custom": {
        "label": "Servidor personalizado",
        "host": "",
        "port": 587,
        "security": "starttls",
        "token_url": "",
        "scope": "",
    },
}

DEFAULT_DATA = {
    # Padrao: escutar em todas as interfaces (localhost + IP da rede local).
    # Para restringir so a esta maquina, use 127.0.0.1 (aba Rede da web,
    # --host/--web-host do instalador, ou edite o config e reinicie).
    "listen_host": "0.0.0.0",
    "listen_port": 25,
    "web_listen_host": "0.0.0.0",
    "web_listen_port": 8501,
    "max_message_size_mb": 25,
    "max_attempts": 8,
    # Quem pode entregar na porta SMTP: esta maquina e redes privadas.
    "allowed_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8",
                         "172.16.0.0/12", "192.168.0.0/16", "fd00::/8"],
    "rate_limit_per_minute": 60,   # por IP remoto; 0 = sem limite
    "max_connections": 50,
    "workers": 2,
    "failover": True,              # tentar outras contas se uma falhar
    "admin_address": "",           # destino de root/cron sem alias
    "aliases_file": "/etc/aliases",
    "drop_dir": "/var/spool/email-relay-drop",
    "web_password": "",            # hash scrypt (main.py web password)
    "web_idle_minutes": 10,        # logout por inatividade na web
    "web_https": True,             # usa web.crt/web.key se existirem
    "web_theme": "dark",           # tema da interface web: dark | light
    "language": "pt-BR",           # idioma da interface: pt-BR | en | es | zh-Hans
    "accounts": [],
}

SERVICE_CONFIG = Path("/etc/email-relay/config.json")

LISTEN_ALL = "0.0.0.0"
LISTEN_LOCAL = "127.0.0.1"
_LISTEN_ALL_ALIASES = {"", "lan", "rede", "externo", "external", "all", "todas", "*", "0.0.0.0", "::"}
_LISTEN_LOCAL_ALIASES = {"localhost", "local", "loopback", "127.0.0.1"}

WEB_THEMES = {"dark": "Escuro", "light": "Claro"}
_THEME_ALIASES = {"": "dark", "dark": "dark", "escuro": "dark", "auto": "dark", "automático": "dark",
                  "automatico": "dark", "light": "light", "claro": "light"}


def normalize_web_theme(value) -> str:
    """Normaliza o tema da web ('escuro'/'dark'/vazio -> 'dark'; 'claro' -> 'light')."""
    return _THEME_ALIASES.get(str(value or "").strip().lower(), "dark")


def normalize_listen_host(value) -> str:
    """Normaliza um endereco de escuta ('lan'/'rede'/vazio -> 0.0.0.0 etc.)."""
    raw = str(value or "").strip()
    lowered = raw.lower()
    if lowered in _LISTEN_ALL_ALIASES:
        return LISTEN_ALL
    if lowered in _LISTEN_LOCAL_ALIASES:
        return LISTEN_LOCAL
    return raw


def listen_scope(value) -> str:
    """Classifica a escuta: 'localhost' (127.0.0.1), 'rede' (0.0.0.0) ou 'ip'."""
    host = normalize_listen_host(value)
    if host == LISTEN_LOCAL:
        return "localhost"
    if host == LISTEN_ALL:
        return "rede"
    return "ip"


def local_ipv4_addresses() -> list:
    """IPs IPv4 nao-loopback desta maquina (para mostrar os enderecos de acesso)."""
    found = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip = str(sockaddr[0])
        if ip and not ip.startswith("127."):
            found.add(ip)
    return sorted(found)


def resolve_config_path() -> Path:
    env = os.environ.get("EMAIL_RELAY_CONFIG")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    user_cfg = base / APP_NAME / "config.json"
    try:
        if not user_cfg.exists() and SERVICE_CONFIG.is_file():
            return SERVICE_CONFIG
    except PermissionError:
        return SERVICE_CONFIG
    return user_cfg


def inherit_owner(path: Path) -> None:
    """Rodando como root, o arquivo novo fica com o dono da pasta (servico)."""
    if os.geteuid() == 0:
        st = os.stat(Path(path).parent)
        os.chown(path, st.st_uid, st.st_gid)


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Grava por arquivo temporario + fsync + rename (tudo ou nada)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        inherit_owner(Path(tmp))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def dir_lock(folder: Path):
    """Trava entre processos (daemon, web, CLI) usando a propria pasta."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# -- senha da tela web ------------------------------------------------------
# Formato atual:  scrypt$<n>$<salt_hex>$<digest_hex>
# Formato legado: scrypt$<salt_hex>$<digest_hex>   (n = 2**14)
# Limites de `n` no hash lido: um config adulterado nao pode forcar o servidor
# a gastar memoria/CPU absurdas no login (DoS por configuracao).
SCRYPT_R, SCRYPT_P = 8, 1
SCRYPT_N_NEW = 2**15                 # 32 MiB por verificacao
SCRYPT_N_LEGACY = 2**14              # 16 MiB (hashes gravados ate a 1.4)
SCRYPT_N_MIN, SCRYPT_N_MAX = 2**12, 2**17          # 4 KiB .. 128 MiB por verificacao
_SCRYPT_MAXMEM = 2 * 128 * SCRYPT_R * SCRYPT_N_MAX  # ~256 MiB (limite do OpenSSL: 2 GiB)
_DUMMY_SALT = bytes.fromhex("6c6f67696e2d74696d696e672d73616c74")  # "login-timing-salt"
MIN_PASSWORD_LENGTH = 8


def _scrypt(password: str, salt: bytes, n: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=SCRYPT_R,
                          p=SCRYPT_P, maxmem=_SCRYPT_MAXMEM)


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"A senha precisa de pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
    salt = os.urandom(16)
    digest = _scrypt(password, salt, SCRYPT_N_NEW)
    return f"scrypt${SCRYPT_N_NEW}${salt.hex()}${digest.hex()}"


def parse_password_hash(stored: str):
    """(n, salt, digest_hex) do hash gravado; ValueError se invalido/fora do limite."""
    parts = str(stored or "").split("$")
    if len(parts) == 3 and parts[0] == "scrypt":
        n, (salt, digest) = SCRYPT_N_LEGACY, parts[1:]
    elif len(parts) == 4 and parts[0] == "scrypt":
        n, salt, digest = int(parts[1]), parts[2], parts[3]
    else:
        raise ValueError("formato de hash desconhecido")
    if n < SCRYPT_N_MIN or n > SCRYPT_N_MAX or (n & (n - 1)):
        raise ValueError("custo scrypt fora do limite")
    return n, bytes.fromhex(salt), digest.lower()


def verify_password(password: str, stored: str) -> bool:
    """Confere a senha em tempo praticamente uniforme.

    Mesmo com hash ausente/corrompido, uma verificacao scrypt completa e feita
    (salt fixo), para nao revelar pelo tempo de resposta se o hash existe.
    """
    try:
        n, salt, digest = parse_password_hash(stored)
    except (ValueError, TypeError):
        n, salt, digest = SCRYPT_N_LEGACY, _DUMMY_SALT, ""
    test = _scrypt(str(password or ""), salt, n).hex()
    return bool(digest) and hmac.compare_digest(test, digest)


def password_needs_rehash(stored: str) -> bool:
    """True se o hash gravado e legado ou mais fraco que o atual."""
    try:
        n, _salt, _digest = parse_password_hash(stored)
    except (ValueError, TypeError):
        return True
    return n < SCRYPT_N_NEW


def validate_tenant(tenant) -> str:
    """Tenant Microsoft valido: common | consumers | organizacoes | dominio | GUID.

    Fica no meio de uma URL; qualquer outra coisa (barras, @, #, espacos) e
    recusada para nao montar um endpoint inesperado.
    """
    value = str(tenant or "").strip() or "common"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,126}", value) or ".." in value:
        raise ValueError(f"tenant inválido: {value!r} (use o domínio ou o ID do tenant)")
    return value


IDLE_CHOICES = (2, 5, 10, 15, 20)


def idle_minutes(data: dict) -> int:
    """Tempo de logout configurado; valor invalido cai no padrao (10)."""
    value = data.get("web_idle_minutes")
    return value if value in IDLE_CHOICES else 10


def session_expired(last_seen: float, now: float, minutes: int) -> bool:
    # 15 s de folga: o navegador avisa a atividade no maximo a cada 10 s
    return now - last_seen > minutes * 60 + 15


def merge_secrets(stored: dict, edited: dict) -> dict:
    """Campo secreto vazio mantem o salvo, SEM deixar o segredo mudar de destino.

    Se o destino (host, usuario, provedor) mudar ou a protecao TLS for
    reduzida, o segredo precisa ser digitado de novo.
    """
    out = dict(edited)
    oauth = out.get("auth_method") == "oauth2"
    needed = ("refresh_token", "client_secret") if oauth else ("password",)
    risky = any(str(stored.get(k) or "").strip().lower() != str(out.get(k) or "").strip().lower()
                for k in ("host", "username", "provider"))
    risky = risky or (stored.get("verify_tls", True) and not out.get("verify_tls", True))
    risky = risky or (stored.get("security") != "none" and out.get("security") == "none")
    for field in SECRET_FIELDS:
        if out.get(field):
            continue
        if risky and field in needed and stored.get(field):
            raise ValueError("Você mudou o servidor, o usuário ou a segurança: "
                             "digite a senha/segredo de novo para confirmar.")
        out[field] = stored.get(field) or ""
    return out


def spool_dir_for(config_path: Path) -> Path:
    return Path(config_path).parent / "spool"


def key_path_for(config_path: Path) -> Path:
    return Path(config_path).parent / "secret.key"


def new_account() -> dict:
    """Nova conta em branco (valores 'plain', segredos ainda não criptografados)."""
    return {
        "id": str(uuid.uuid4()),
        "name": "",
        "provider": "custom",
        "host": "",
        "port": 587,
        "security": "starttls",
        "username": "",
        "from_address": "",
        "auth_method": "password",
        "password": "",
        "client_id": "",
        "client_secret": "",
        "tenant": "common",
        "refresh_token": "",
        "enabled": True,
        "is_default": False,
        "verify_tls": True,
        "timeout": 20,
    }


def account_from(acc: dict) -> str:
    """Endereço de remetente efetivo da conta (From vazio = usuário)."""
    return (acc.get("from_address") or acc.get("username") or "").strip()


# ---------------------------------------------------------------------------
# Criptografia dos segredos em repouso
# ---------------------------------------------------------------------------
class SecretStore:
    def __init__(self, key_path: Path):
        self.key_path = Path(key_path)
        self._fernet = None

    def _get(self):
        if self._fernet is None:
            try:
                from cryptography.fernet import Fernet
            except ImportError as exc:
                raise RuntimeError(
                    "Biblioteca 'cryptography' não instalada. "
                    "Rode: pip install -r requirements.txt"
                ) from exc
            if self.key_path.exists():
                key = self._read_key_settled()
            else:
                key = self._create_key(Fernet.generate_key())
            self._fernet = Fernet(key)
        return self._fernet

    def _read_key_settled(self, timeout=5.0) -> bytes:
        """Le a chave, esperando ela terminar de ser gravada por outro processo.

        Daemon, web e CLI podem criar a chave ao mesmo tempo. A publicação é
        atômica (hard link), mas em sistemas de arquivo sem hard link há uma
        janela em que o arquivo existe vazio; aqui ela é absorvida.
        """
        deadline = time.monotonic() + timeout
        while True:
            key = self.key_path.read_bytes().strip()
            if len(key) >= 32:
                return key
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Chave inválida em {self.key_path} (esperado Fernet de 44 bytes).")
            time.sleep(0.02)

    def _create_key(self, key: bytes) -> bytes:
        """Cria a chave sem nunca deixar um arquivo meio-gravado no destino."""
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.key_path.with_name(f".{self.key_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            try:
                os.write(fd, key)
                os.fsync(fd)
            finally:
                os.close(fd)
            inherit_owner(tmp)
            try:
                os.link(tmp, self.key_path)  # atômico; FileExistsError = outro ganhou
            except FileExistsError:
                return self._read_key_settled()
            except OSError:
                # FS sem hard link: O_EXCL + gravação direta; quem perder a
                # corrida espera o outro terminar de gravar (_read_key_settled).
                try:
                    fd2 = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    return self._read_key_settled()
                try:
                    os.write(fd2, key)
                    os.fsync(fd2)
                finally:
                    os.close(fd2)
                inherit_owner(self.key_path)
            return key
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def encrypt(self, plain: str) -> str:
        if not plain:
            return ""
        if plain.startswith(ENC_PREFIX):
            return plain
        return ENC_PREFIX + self._get().encrypt(plain.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> str:
        if not value:
            return ""
        if not value.startswith(ENC_PREFIX):
            return value  # texto puro legado (só para leitura)
        return self._get().decrypt(value[len(ENC_PREFIX):].encode("ascii")).decode("utf-8")


# ---------------------------------------------------------------------------
# Persistência
# ---------------------------------------------------------------------------
class ConfigStore:
    def __init__(self, path=None):
        self.path = Path(path).expanduser() if path else resolve_config_path()
        self.secrets = SecretStore(key_path_for(self.path))
        self._lock = threading.RLock()
        self._depth = 0
        self.data = copy.deepcopy(DEFAULT_DATA)
        self._stamp = None  # (mtime_ns, tamanho) do arquivo quando foi lido/gravado
        self.load()

    # -- recarga quando outro processo (ex.: a tela `ui`) altera o config ----
    def _current_stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def reload_if_changed(self):
        """Relê o config.json se ele mudou no disco desde a última leitura.

        Permite salvar contas pela tela (outro processo) sem reiniciar o
        servidor. Se a releitura falhar (arquivo sendo escrito, JSON inválido),
        mantém os dados atuais em memória.
        """
        stamp = self._current_stamp()
        if stamp is None or stamp == self._stamp:
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        with self._lock:
            merged = copy.deepcopy(DEFAULT_DATA)
            merged.update(loaded)
            if not isinstance(merged.get("accounts"), list):
                merged["accounts"] = []
            self.data = merged
            self._stamp = stamp

    # -- arquivo -----------------------------------------------------------
    def load(self):
        with self._lock:
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    merged = copy.deepcopy(DEFAULT_DATA)
                    merged.update(loaded)
                    if not isinstance(merged.get("accounts"), list):
                        merged["accounts"] = []
                    self.data = merged
                except Exception:
                    # Não sobrescreve um config corrompido silenciosamente.
                    raise RuntimeError(f"Não foi possível ler {self.path} (JSON inválido?)")
            else:
                self.data = copy.deepcopy(DEFAULT_DATA)
            self._stamp = self._current_stamp()

    @contextlib.contextmanager
    def transaction(self):
        """Ler-alterar-gravar sem perder o que outro processo salvou."""
        with self._lock:
            if self._depth:
                yield
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with dir_lock(self.path.parent):
                self._depth += 1
                try:
                    self._stamp = None
                    self.reload_if_changed()
                    yield
                finally:
                    self._depth -= 1

    def save(self):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(self.data, ensure_ascii=False, indent=2).encode("utf-8"))
            self._stamp = self._current_stamp()

    def update_settings(self, **kwargs):
        """Atualiza chaves do config (ex.: listen_host) e grava na hora."""
        with self.transaction():
            self.data.update(kwargs)
            self.save()

    # -- contas ------------------------------------------------------------
    @property
    def accounts(self):
        return self.data.get("accounts", [])

    def get(self, account_id):
        for acc in self.accounts:
            if acc.get("id") == account_id:
                return acc
        return None

    def find(self, name_or_id):
        """Busca por id, nome ou usuário (sem diferenciar maiúsculas)."""
        if not name_or_id:
            return None
        needle = str(name_or_id).strip().lower()
        for acc in self.accounts:
            if str(acc.get("id", "")).lower() == needle:
                return acc
        for acc in self.accounts:
            if (acc.get("name") or "").strip().lower() == needle:
                return acc
        for acc in self.accounts:
            if (acc.get("username") or "").strip().lower() == needle:
                return acc
        return None

    def decrypted(self, acc_stored) -> dict:
        acc = dict(acc_stored)
        for field in SECRET_FIELDS:
            acc[field] = self.secrets.decrypt(acc.get(field) or "")
        return acc

    def safe_decrypted(self, acc_stored) -> tuple[dict, str]:
        """decrypted() sem levantar: (conta, "") ou (cópia com segredos vazios, erro).

        Segredo ilegível (secret.key trocada, backup sem a chave) não pode
        derrubar as telas: a conta aparece marcada para regravar a senha/token.
        """
        try:
            return self.decrypted(acc_stored), ""
        except Exception as exc:  # noqa: BLE001
            blank = dict(acc_stored)
            for field in SECRET_FIELDS:
                blank[field] = ""
            return blank, type(exc).__name__

    def persist_account(self, acc_plain) -> dict:
        """Grava a conta criptografando os segredos. Retorna a cópia gravada."""
        with self.transaction():
            acc = dict(acc_plain)
            for field in SECRET_FIELDS:
                acc[field] = self.secrets.encrypt(acc.get(field) or "")
            if acc.get("is_default"):
                for other in self.accounts:
                    if other.get("id") != acc.get("id"):
                        other["is_default"] = False
            for idx, existing in enumerate(self.accounts):
                if existing.get("id") == acc.get("id"):
                    self.accounts[idx] = acc
                    break
            else:
                self.accounts.append(acc)
            self.save()
            return dict(acc)

    def delete_account(self, account_id):
        with self.transaction():
            self.data["accounts"] = [a for a in self.accounts if a.get("id") != account_id]
            self.save()

    def enabled_accounts(self):
        return [a for a in self.accounts if a.get("enabled", True)]

    def update_refresh_token(self, account_id, new_token):
        """Persiste um refresh token rotacionado pelo provedor (OAuth2)."""
        with self.transaction():
            acc = self.get(account_id)
            if acc is None or not new_token:
                return
            if self.secrets.decrypt(acc.get("refresh_token") or "") == new_token:
                return
            acc["refresh_token"] = self.secrets.encrypt(new_token)
            self.save()


# ---------------------------------------------------------------------------
# OAuth2 (refresh token -> access token) e fluxos de obtenção de token
# ---------------------------------------------------------------------------
class OAuthError(RuntimeError):
    def __init__(self, message, error="", status=0):
        super().__init__(message)
        self.error, self.status = error, status

    @property
    def permanent(self) -> bool:
        return self.error in ("invalid_grant", "invalid_client", "unauthorized_client",
                              "invalid_scope", "interaction_required", "consent_required")


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        sock, _ = _ipv4_socket(self.host, self.port, self.timeout)
        self.sock = sock
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self._tunnel_host or self.host)


class _IPv4Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4HTTPSConnection, req, context=ssl.create_default_context())


OAUTH_MAX_RESPONSE = 256 * 1024  # resposta OAuth2 real tem poucos KB


def _read_limited(resp) -> str:
    """Le no maximo OAUTH_MAX_RESPONSE bytes (resposta anomala nao enche a RAM)."""
    return resp.read(OAUTH_MAX_RESPONSE + 1)[:OAUTH_MAX_RESPONSE].decode("utf-8", "replace")


def _post_form(url, data: dict, timeout=30) -> dict:
    if not str(url).startswith("https://"):
        raise OAuthError("Endpoint OAuth2 precisa ser HTTPS.", "invalid_client")
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_IPv4Handler()).open(req, timeout=timeout) as resp:
            raw = _read_limited(resp)
            try:
                return json.loads(raw)
            except ValueError as exc:
                raise OAuthError("Resposta OAuth2 inválida (não é JSON).") from exc
    except urllib.error.HTTPError as exc:
        raw = _read_limited(exc)
        try:
            err = json.loads(raw)
        except Exception:
            err = {"error": raw}
        desc = err.get("error_description") or err.get("error") or raw
        raise OAuthError(f"OAuth2 falhou ({exc.code}) [{err.get('error', '')}]: {desc}",
                         str(err.get("error", "")), exc.code) from exc


_TOKEN_CACHE: dict = {}
_TOKEN_CACHE_MAX = 64


def _cache_put(key, entry) -> None:
    """Grava no cache sem crescer sem limite (conta removida nao deixa resto)."""
    now = time.time()
    for old in [k for k, (_tok, exp) in _TOKEN_CACHE.items() if exp <= now]:
        _TOKEN_CACHE.pop(old, None)
    if len(_TOKEN_CACHE) >= _TOKEN_CACHE_MAX:
        oldest = min(_TOKEN_CACHE, key=lambda k: _TOKEN_CACHE[k][1])
        _TOKEN_CACHE.pop(oldest, None)
    _TOKEN_CACHE[key] = entry


def _token_key(acc: dict, refresh_token: str):
    return (acc.get("provider"), acc.get("client_id"), acc.get("tenant"),
            hashlib.sha256(refresh_token.encode()).hexdigest())


def get_access_token(acc: dict, on_token_refreshed=None, use_cache=True) -> str:
    provider = acc.get("provider") or "custom"
    preset = PRESETS.get(provider, PRESETS["custom"])
    if not preset.get("token_url"):
        raise OAuthError(f"Provedor '{provider}' não tem endpoint OAuth2; use senha.", "invalid_client")
    refresh_token = (acc.get("refresh_token") or "").strip()
    client_id = (acc.get("client_id") or "").strip()
    if not refresh_token or not client_id:
        raise OAuthError("Client ID ou refresh token não configurado.", "invalid_grant")
    cached = _TOKEN_CACHE.get(_token_key(acc, refresh_token))
    if use_cache and cached and cached[1] > time.time():
        return cached[0]
    data = {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id}
    if acc.get("client_secret"):
        data["client_secret"] = acc["client_secret"]
    url = preset["token_url"]
    if provider == "microsoft365":
        try:
            url = url.format(tenant=validate_tenant(acc.get("tenant")))
        except ValueError as exc:
            raise OAuthError(str(exc), "invalid_client") from exc
        data["scope"] = preset["scope"]
    if provider == "google" and not data.get("client_secret"):
        raise OAuthError("O Google exige o client secret para renovar o token.", "invalid_client")
    resp = _post_form(url, data)
    token = resp.get("access_token")
    if not token:
        raise OAuthError("Resposta OAuth2 sem access_token.")
    new_refresh = resp.get("refresh_token") or refresh_token
    if new_refresh != refresh_token and on_token_refreshed:
        on_token_refreshed(new_refresh)
    entry = (token, time.time() + max(int(resp.get("expires_in") or 3600) - 300, 0))
    _cache_put(_token_key(acc, refresh_token), entry)
    _cache_put(_token_key(acc, new_refresh), entry)
    return token


def microsoft_device_check(client_id, device_code, tenant="common"):
    """Uma consulta: None enquanto o usuario nao autorizou."""
    url = f"https://login.microsoftonline.com/{validate_tenant(tenant)}/oauth2/v2.0/token"
    try:
        return _post_form(url, {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                "client_id": client_id, "device_code": device_code})
    except OAuthError as exc:
        if exc.error in ("authorization_pending", "slow_down"):
            return None
        raise


def microsoft_device_start(client_id, tenant="common", scope=None) -> dict:
    url = f"https://login.microsoftonline.com/{validate_tenant(tenant)}/oauth2/v2.0/devicecode"
    return _post_form(
        url,
        {"client_id": client_id, "scope": scope or PRESETS["microsoft365"]["scope"]},
    )


def microsoft_device_poll(client_id, device_code, tenant="common", interval=5,
                          timeout_s=900, on_wait=None) -> dict:
    url = f"https://login.microsoftonline.com/{validate_tenant(tenant)}/oauth2/v2.0/token"
    wait = max(int(interval or 5), 1)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            return _post_form(
                url,
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": client_id,
                    "device_code": device_code,
                },
            )
        except RuntimeError as exc:
            msg = str(exc)
            if "authorization_pending" in msg or "slow_down" in msg:
                if "slow_down" in msg:
                    wait += 5
                if on_wait:
                    on_wait(wait)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("Tempo esgotado aguardando a autorização no navegador.")


def google_auth_url(client_id, redirect_uri, scope=None) -> str:
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope or PRESETS["google"]["scope"],
        "access_type": "offline",
        "prompt": "consent",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(query)


def google_exchange_code(client_id, client_secret, code, redirect_uri) -> dict:
    return _post_form(
        PRESETS["google"]["token_url"],
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )


# ---------------------------------------------------------------------------
# Importação de contas OAuth2 a partir de arquivo .txt
# ---------------------------------------------------------------------------
# Modelo do arquivo (uma conta por arquivo; linhas "chave=valor"; comentários
# comecam com #; linhas em branco sao ignoradas). Exemplo completo:
#
#   # Conta Microsoft 365 (OAuth2)
#   provider=microsoft365
#   name=Financeiro M365
#   username=financeiro@empresa.com.br
#   from_address=financeiro@empresa.com.br
#   client_id=00000000-0000-0000-0000-000000000000
#   client_secret=
#   tenant=empresa.com.br
#   refresh_token=M.C517_...
#   enabled=true
#   is_default=false
#
#   # Conta Google (OAuth2)
#   provider=google
#   name=Suporte Google
#   username=suporte@gmail.com
#   client_id=123456789012-abc.apps.googleusercontent.com
#   client_secret=GOCSPX-...
#   refresh_token=1//0g...
#   enabled=true
#
# Chaves aceitas:
#   provider        microsoft365 | microsoft | office365 | google | gmail |
#                   custom        (obrigatorio; define host/porta/seguranca)
#   name            nome da conta (padrao: o usuario)
#   username        e-mail da caixa (obrigatorio)
#   from_address    remetente (padrao: o usuario)
#   client_id       ID do app OAuth2 (obrigatorio)
#   client_secret   segredo do app (obrigatorio no Google; opcional no M365)
#   tenant          tenant Microsoft (padrao: common; ignorado no Google)
#   refresh_token   refresh token OAuth2 (obrigatorio)
#   host, port, security, timeout, verify_tls, enabled, is_default
#                   opcionais (sobrescrevem o preset do provedor)
#   password        so para contas com auth_method=password
#   auth_method     oauth2 (padrao) | password
#
# Apos importar, a conta e gravada no config.json com os segredos
# criptografados; o .txt continua sendo apenas a fonte de entrada.
OAUTH_TXT_PROVIDERS = {
    "microsoft365": "microsoft365",
    "microsoft": "microsoft365",
    "office365": "microsoft365",
    "m365": "microsoft365",
    "google": "google",
    "gmail": "google",
    "custom": "custom",
}

OAUTH_TXT_TEMPLATE = r"""# ============================================================
#  Email Relay - modelo de conta OAuth2 (Microsoft 365 / Google)
#  Copie este arquivo, preencha os valores e importe com:
#     python3 main.py import-oauth2 caminho\do\arquivo.txt
#  Linhas comecando com # sao comentarios. Uma conta por arquivo.
# ============================================================

# Provedor: microsoft365 | google | custom   (obrigatorio)
provider=microsoft365

# Nome da conta (opcional; padrao = usuario)
name=

# E-mail da caixa / usuario SMTP (obrigatorio)
username=usuario@empresa.com.br

# Remetente (From). Opcional: padrao = usuario.
from_address=

# --- OAuth2 ---
# Client ID do app registrado (obrigatorio)
client_id=
# Client Secret: obrigatorio no Google; no Microsoft 365 so se o app tiver segredo.
client_secret=
# Tenant Microsoft: common | consumers | <dominio>.onmicrosoft.com (padrao: common)
tenant=common
# Refresh token obtido no fluxo OAuth2 (obrigatorio)
refresh_token=

# --- Opcionais (padroes do provedor quando vazios) ---
# host=
# port=
# security=starttls   (starttls | ssl | none)
# timeout=20
# verify_tls=true
enabled=true
is_default=false
"""


def _parse_bool_text(value, default=True):
    v = str(value).strip().lower()
    if v in ("true", "1", "yes", "sim", "y", "s"):
        return True
    if v in ("false", "0", "no", "nao", "não", "n"):
        return False
    return default


def parse_oauth2_txt(text: str) -> dict:
    """Analisa o conteudo de um .txt de conta OAuth2 e devolve a conta (plain).

    Levanta ValueError com todas as inconsistencias encontradas.
    """
    fields = {}
    for lineno, raw_line in enumerate(str(text).splitlines(), start=1):
        line = raw_line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"linha {lineno}: esperado 'chave=valor' -> {raw_line!r}")
        key, value = line.split("=", 1)
        key = key.strip().lower()
        value = value.strip().strip('"').strip("'")
        fields[key] = value

    errors = []
    provider_raw = (fields.get("provider") or "").strip().lower()
    provider = OAUTH_TXT_PROVIDERS.get(provider_raw)
    if provider is None:
        errors.append(
            "provider invalido ou ausente (use microsoft365, google ou custom)"
        )
        provider = "custom"
    preset = PRESETS.get(provider, PRESETS["custom"])

    acc = new_account()
    acc["provider"] = provider
    acc["host"] = preset["host"]
    acc["port"] = preset["port"]
    acc["security"] = preset["security"]

    # autenticacao: padrao oauth2; password somente se pedido explicitamente
    auth_method = (fields.get("auth_method") or "oauth2").strip().lower()
    if auth_method in ("password", "senha"):
        acc["auth_method"] = "password"
    elif auth_method == "oauth2":
        acc["auth_method"] = "oauth2"
    else:
        errors.append(f"auth_method invalido: {auth_method!r} (use oauth2 ou password)")
        acc["auth_method"] = "oauth2"

    acc["username"] = fields.get("username", "")
    acc["from_address"] = fields.get("from_address", "")
    acc["name"] = fields.get("name", "") or acc["username"]
    acc["client_id"] = fields.get("client_id", "")
    acc["client_secret"] = fields.get("client_secret", "")
    acc["tenant"] = fields.get("tenant", "") or "common"
    acc["refresh_token"] = fields.get("refresh_token", "")
    acc["password"] = fields.get("password", "")

    if fields.get("host"):
        acc["host"] = fields["host"]
    if fields.get("port"):
        try:
            acc["port"] = int(fields["port"])
        except ValueError:
            errors.append(f"port invalida: {fields['port']!r}")
    if fields.get("security"):
        sec = fields["security"].strip().lower()
        if sec in SECURITY_CHOICES_TXT:
            acc["security"] = sec
        else:
            errors.append(f"security invalida: {sec!r} (use starttls, ssl ou none)")
    if fields.get("timeout"):
        try:
            acc["timeout"] = int(fields["timeout"])
        except ValueError:
            errors.append(f"timeout invalido: {fields['timeout']!r}")
    if "verify_tls" in fields:
        acc["verify_tls"] = _parse_bool_text(fields["verify_tls"], True)
    if "enabled" in fields:
        acc["enabled"] = _parse_bool_text(fields["enabled"], True)
    if "is_default" in fields:
        acc["is_default"] = _parse_bool_text(fields["is_default"], False)

    if not acc["username"]:
        errors.append("username (e-mail da caixa) e obrigatorio")
    if acc["auth_method"] == "oauth2":
        if not acc["client_id"]:
            errors.append("client_id e obrigatorio para OAuth2")
        if not acc["refresh_token"]:
            errors.append("refresh_token e obrigatorio para OAuth2")
        if provider == "google" and not acc["client_secret"]:
            errors.append("client_secret e obrigatorio para o Google")
        if provider == "custom" and not acc["host"]:
            errors.append("host e obrigatorio para provider=custom")
    else:
        if not acc["password"]:
            errors.append("password e obrigatorio quando auth_method=password")

    if errors:
        raise ValueError("; ".join(errors))
    return acc


SECURITY_CHOICES_TXT = ("starttls", "ssl", "none")


def load_oauth2_txt(path) -> dict:
    """Le um arquivo .txt de conta OAuth2 e devolve a conta (plain)."""
    txt_path = Path(path).expanduser()
    if not txt_path.is_file():
        raise FileNotFoundError(f"arquivo nao encontrado: {txt_path}")
    return parse_oauth2_txt(txt_path.read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------
# Conexão upstream (provedor) + validação
# ---------------------------------------------------------------------------
def _ssl_context(verify: bool):
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_xoauth2(smtp, user, token):
    initial = f"user={user}\x01auth=Bearer {token}\x01\x01".encode("utf-8")
    code, resp = smtp.docmd("AUTH XOAUTH2 " + base64.b64encode(initial).decode("ascii"))
    if code == 334:  # servidor pediu a linha vazia de resposta
        code, resp = smtp.docmd(base64.b64encode(b"").decode("ascii"))
    if code != 235:
        raise smtplib.SMTPAuthenticationError(code, resp)


MAX_RESOLVED_ADDRESSES = 8  # enderecos tentados por conexao (IPv4 primeiro)


def _ipv4_socket(host, port, timeout, source_address=None):
    """Abre um socket TCP **IPv4** para host:porta (preferencial).

    O smtplib resolve o hostname e usa o primeiro resultado, que em muitas
    redes e IPv6 - e IPv6 sem rota/quebrado vira timeout em Google/Microsoft
    365. Aqui resolvemos filtrando AF_INET (com fallback para qualquer
    familia se nao houver IPv4). Retorna (socket, endereco_resolvido).
    """
    infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"host nao resolveu: {host}")
    ordered = ([i for i in infos if i[0] == socket.AF_INET]
               + [i for i in infos if i[0] != socket.AF_INET])[:MAX_RESOLVED_ADDRESSES]
    # Prazo total: com N enderecos, N timeouts cheios travariam o worker por
    # minutos. Cada tentativa recebe no maximo o tempo que ainda resta.
    deadline = time.monotonic() + max(float(timeout or 20), 1.0)
    last_exc = None
    for family, socktype, proto, _canon, sockaddr in ordered:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(timeout)  # a sessao em si segue com o timeout da conta
            return sock, sockaddr
        except OSError as exc:
            last_exc = exc
            try:
                sock.close()
            except OSError:
                pass
            continue
    if last_exc is None:
        last_exc = TimeoutError(f"tempo esgotado conectando em {host}:{port}")
    raise last_exc


def open_upstream(acc: dict, on_token_refreshed=None, use_cache=True):
    """Abre conexão com o provedor já autenticada. Retorna smtplib.SMTP."""
    host = (acc.get("host") or "").strip()
    port = int(acc.get("port") or 587)
    security = acc.get("security") or "starttls"
    timeout = int(acc.get("timeout") or 20)
    ctx = _ssl_context(bool(acc.get("verify_tls", True)))

    # Preferencia por IPv4: evita ficar preso a um IPv6 sem rota (comum em
    # Google/Microsoft 365). Criamos o objeto SEM conectar, injetamos o socket
    # IPv4 ja conectado e lemos o banner DELE (o construtor do smtplib, se
    # chamado com host, conectaria sozinho e leria o banner do socket errado).
    sock, _resolved = _ipv4_socket(host, port, timeout)
    if security == "ssl":
        smtp = smtplib.SMTP_SSL(timeout=timeout, context=ctx)
    else:
        smtp = smtplib.SMTP(timeout=timeout)
    smtp._host = host
    smtp.sock = sock
    smtp.file = sock.makefile("rb")
    smtp._host = host
    smtp.welcome = smtp.getreply()[1].decode("utf-8", "replace")
    smtp.ehlo()

    if security == "starttls":
        if not smtp.has_extn("starttls"):
            try:
                smtp.quit()
            except Exception:
                pass
            raise RuntimeError(
                f"O servidor {host}:{port} não anunciou STARTTLS, mas a conta exige. "
                "Confira host, porta e segurança."
            )
        smtp.starttls(context=ctx)
        smtp.ehlo()

    user = (acc.get("username") or "").strip()
    if (acc.get("auth_method") or "password") == "oauth2":
        token = get_access_token(acc, on_token_refreshed=on_token_refreshed, use_cache=use_cache)
        try:
            _auth_xoauth2(smtp, user, token)
        except smtplib.SMTPAuthenticationError:
            _TOKEN_CACHE.clear()
            raise
    else:
        smtp.login(user, acc.get("password") or "")
    return smtp


def account_problems(acc: dict) -> list:
    """Problemas locais de configuração (sem rede). Lista vazia = OK."""
    problems = []
    if not (acc.get("host") or "").strip():
        problems.append("Servidor SMTP (host) vazio.")
    try:
        port = int(acc.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if port <= 0 or port > 65535:
        problems.append("Porta inválida (use 1-65535).")
    if not (acc.get("username") or "").strip():
        problems.append("Usuário vazio.")
    if (acc.get("auth_method") or "password") == "oauth2":
        if not (acc.get("client_id") or "").strip():
            problems.append("Client ID vazio (OAuth2).")
        if not (acc.get("refresh_token") or "").strip():
            problems.append("Refresh token vazio (OAuth2).")
        if acc.get("provider") == "google" and not (acc.get("client_secret") or "").strip():
            problems.append("Client secret vazio (o Google exige).")
    else:
        if not acc.get("password"):
            problems.append("Senha vazia.")
    return problems


def send_test_message(smtp, acc: dict, to_addr: str):
    import datetime
    from email.message import EmailMessage

    frm = account_from(acc)
    msg = EmailMessage()
    msg["From"] = frm
    msg["To"] = to_addr
    msg["Subject"] = "[Email Relay] Teste de configuração"
    msg.set_content(
        "Teste enviado pelo Email Relay local.\n\n"
        f"Conta: {acc.get('name') or frm}\n"
        f"Provedor: {acc.get('provider')}\n"
        f"Data/hora: {datetime.datetime.now().isoformat(timespec='seconds')}\n\n"
        "Se você recebeu isto, a configuração desta conta está funcionando."
    )
    smtp.send_message(msg, from_addr=frm, to_addrs=[to_addr])


def validate_account(acc: dict, test_recipient=None, on_token_refreshed=None):
    """Valida a conta: conecta, autentica e (opcional) envia um e-mail de teste.

    Retorna (ok: bool, linhas_de_log: list[str]).
    """
    lines = []
    problems = account_problems(acc)
    if problems:
        lines.append("Configuração incompleta:")
        lines.extend(f" - {p}" for p in problems)
        return False, lines

    host = (acc.get("host") or "").strip()
    port = int(acc.get("port") or 587)
    lines.append(f"Conectando em {host}:{port} (segurança: {acc.get('security')}) ...")
    smtp = None
    try:
        smtp = open_upstream(acc, on_token_refreshed=on_token_refreshed, use_cache=False)
        lines.append(
            f"Conexão e autenticação OK como {acc.get('username')} "
            f"(método: {acc.get('auth_method') or 'password'})."
        )
        if test_recipient:
            send_test_message(smtp, acc, test_recipient)
            lines.append(f"E-mail de teste enviado para {test_recipient}.")
        return True, lines
    except smtplib.SMTPAuthenticationError as exc:
        lines.append(
            f"ERRO de autenticação ({exc.smtp_code}): {exc.smtp_error!r} — "
            "confira usuário, senha/senha de app ou o refresh token OAuth2."
        )
        return False, lines
    except smtplib.SMTPException as exc:
        lines.append(f"ERRO SMTP: {exc}")
        return False, lines
    except Exception as exc:  # rede, DNS, TLS, OAuth2...
        lines.append(f"ERRO: {type(exc).__name__}: {exc}")
        return False, lines
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                pass
