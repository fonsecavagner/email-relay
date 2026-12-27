#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Servidor SMTP local + fila em disco (spool) + envio upstream.

- So aceita clientes das redes em `allowed_networks`, com limites de taxa,
  conexoes, destinatarios e tamanho.
- Cada mensagem e gravada de forma atomica antes do "250 Ok".
- Workers entregam com retry; destinatarios ja entregues nunca sao reenviados.
"""
from __future__ import annotations

import email.utils
import errno
import ipaddress
import json
import logging
import os
import re
import signal
import smtplib
import socket
import socketserver
import stat
import threading
import time
import uuid
from collections import deque
from email import policy
from email.headerregistry import Address
from email.parser import BytesHeaderParser, BytesParser
from pathlib import Path

from config import (ConfigStore, OAuthError, account_from, account_problems, atomic_write,
                    dir_lock, inherit_owner, normalize_listen_host, open_upstream, spool_dir_for)

log = logging.getLogger("email-relay")

BACKOFF_SECONDS = [30, 120, 600, 1800, 3600, 7200, 14400]
WORKER_ERROR_BACKOFF_MAX = 30   # s: espera quando o worker erra seguido
SHUTDOWN_GRACE_SECONDS = 30     # s: espera o envio em andamento ao desligar
ADDR_RE = re.compile(r"<([^>]*)>")
HISTORY_KEEP = 500
# Falha da CONTA (token vencido, senha trocada): a mensagem espera a correcao
ACCOUNT_HOLD_SECONDS = 5 * 86400   # depois disso vai para dead/
ACCOUNT_RETRY_MAX = 3600           # intervalo maximo entre tentativas


def split_recipients(rcpts) -> list[str]:
    """Normaliza a lista de destinatarios do envelope.

    Um unico item pode trazer varios enderecos separados por virgula ou
    ponto-e-virgula (ex.: `mail -s x "a@ex.com,b@ex.com"`, um header To
    colado num argumento posicional, ou um `RCPT TO:<a@ex.com,b@ex.com>`
    malformado de algum cliente). Isso NAO e um endereco valido: o
    provedor responde `501 5.1.3 Invalid address` para
    `a@ex.com,b@ex.com` como um destinatario so. Aqui separamos em
    enderecos individuais, removemos espacos e duplicados preservando a
    ordem. Enderecos com virgula dentro de aspas/angulo (display name)
    nao sao desmontados: so cortamos onde ha separador fora de <>.
    """
    if rcpts is None:
        return []
    if isinstance(rcpts, str):
        rcpts = [rcpts]
    out: list[str] = []
    seen: set[str] = set()
    for item in rcpts:
        text = str(item or "")
        # Corta em ',' e ';' que estao fora de <...> (display names com
        # virgula dentro do angulo ficam intactos).
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        for ch in text:
            if ch == "<":
                depth += 1
            elif ch == ">" and depth:
                depth -= 1
            if ch in ",;" and depth == 0:
                parts.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        parts.append("".join(buf))
        for part in parts:
            addr = part.strip().strip("<>").strip()
            # Se sobrou "Nome <email>", fica so o email do envelope.
            m = ADDR_RE.search(part)
            if m:
                addr = m.group(1).strip()
            if not addr:
                continue
            key = addr.lower()
            if key not in seen:
                seen.add(key)
                out.append(addr)
    return out


# ---------------------------------------------------------------------------
# Fila em disco: spool/new (aguardando), spool/cur (em envio), spool/dead
# O .json e o marcador: so existe depois que o .eml esta completo.
# ---------------------------------------------------------------------------
def subject_of(raw: bytes) -> str:
    try:
        return str(BytesHeaderParser(policy=policy.default).parsebytes(raw)["Subject"] or "")[:200]
    except Exception:
        return ""


class Spool:
    def __init__(self, base: Path):
        self._drop_warned: set = set()   # avisos ja dados na pasta de queda
        self.base = Path(base)
        for sub in ("", "new", "cur", "dead"):
            folder = self.base / sub
            if not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)
                inherit_owner(folder)

    def lock(self):
        return dir_lock(self.base)

    def _paths(self, sub, qid):
        return self.base / sub / f"{qid}.eml", self.base / sub / f"{qid}.json"

    def _write_meta(self, sub, meta):
        atomic_write(self._paths(sub, meta["id"])[1],
                     json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))

    def _move(self, qid, src, dest):
        for old, new in zip(self._paths(src, qid), self._paths(dest, qid)):
            if old.exists():
                old.rename(new)

    def enqueue(self, envelope_from, rcpts, raw: bytes, hint_from="", sub="new", error="") -> str:
        qid = uuid.uuid4().hex
        meta = {"id": qid, "envelope_from": envelope_from, "rcpts": split_recipients(rcpts),
                "hint_from": hint_from or envelope_from, "attempts": 0, "next_retry": 0,
                "created": time.time(), "last_error": error, "size": len(raw),
                "subject": subject_of(raw)}
        eml = self._paths(sub, qid)[0]
        atomic_write(eml, raw)
        try:
            self._write_meta(sub, meta)
        except OSError:
            eml.unlink(missing_ok=True)
            raise
        return qid

    def items(self, sub):
        out = []
        for jf in (self.base / sub).glob("*.json"):
            try:
                out.append(json.loads(jf.read_text(encoding="utf-8")))
            except Exception:
                continue
        return sorted(out, key=lambda m: m.get("created", 0))

    def recover(self) -> int:
        """Devolve para new/ o que ficou em cur/ por uma queda do processo."""
        moved = 0
        with self.lock():
            for eml in (self.base / "cur").glob("*.eml"):
                self._move(eml.stem, "cur", "new")
                moved += 1
        return moved

    def due_items(self):
        now = time.time()
        return [m for m in self.items("new") if float(m.get("next_retry", 0)) <= now]

    def claim(self, qid) -> bool:
        """Reserva a mensagem para um worker. False se outro ja pegou."""
        with self.lock():
            if not all(p.exists() for p in self._paths("new", qid)):
                return False
            self._move(qid, "new", "cur")
            return True

    def read_meta(self, qid, sub="cur"):
        try:
            return json.loads(self._paths(sub, qid)[1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def unclaim(self, qid):
        with self.lock():
            self._move(qid, "cur", "new")

    def read_raw(self, qid, sub="cur") -> bytes:
        return self._paths(sub, qid)[0].read_bytes()

    def discard(self, qid, sub="cur"):
        with self.lock():
            for path in self._paths(sub, qid):
                path.unlink(missing_ok=True)

    delete = discard

    def flush_due(self):
        """Torna todas as mensagens pendentes devidas agora."""
        with self.lock():
            items = self.items("new")
            for meta in items:
                meta["next_retry"] = time.time()
                self._write_meta("new", meta)
        return len(items)

    def retry_now(self, qid):
        with self.lock():
            for sub in ("new", "dead"):
                eml, jf = self._paths(sub, qid)
                if not (eml.exists() and jf.exists()):
                    continue
                try:
                    meta = json.loads(jf.read_text(encoding="utf-8"))
                except Exception:
                    return False
                meta.update(next_retry=time.time(), attempts=0)
                meta.pop("account_since", None)
                meta.pop("account_failures", None)
                self._write_meta(sub, meta)
                if sub == "dead":
                    self._move(qid, "dead", "new")
                return True
        return False

    def purge(self, which=("new", "dead")):
        """Apaga mensagens (inclusive restos sem par). Retorna quantas foram."""
        removed = 0
        with self.lock():
            for sub in which:
                folder = self.base / sub
                qids = {p.stem for p in folder.glob("*.eml")} | {p.stem for p in folder.glob("*.json")}
                for qid in qids:
                    for path in self._paths(sub, qid):
                        path.unlink(missing_ok=True)
                removed += len(qids)
        return removed

    def release(self, meta, error, max_attempts, force_dead=False):
        meta["attempts"] = int(meta.get("attempts", 0)) + 1
        meta["last_error"] = str(error)[:2000]
        delay = BACKOFF_SECONDS[min(meta["attempts"] - 1, len(BACKOFF_SECONDS) - 1)]
        meta["next_retry"] = time.time() + delay
        dest = "dead" if (force_dead or meta["attempts"] >= int(max_attempts)) else "new"
        with self.lock():
            self._write_meta("cur", meta)
            self._move(meta["id"], "cur", dest)
        if dest == "dead":
            log.error("[%s] movido para dead/ (tentativas: %d): %s",
                      meta["id"], meta["attempts"], meta["last_error"])
        else:
            log.info("[%s] nova tentativa em %ds: %s", meta["id"], delay, meta["last_error"])

    def hold(self, meta, error):
        """Falha de conta: espera a correcao sem gastar as tentativas."""
        now = time.time()
        since = float(meta.setdefault("account_since", now))
        meta["account_failures"] = int(meta.get("account_failures", 0)) + 1
        meta["last_error"] = str(error)[:2000]
        delay = BACKOFF_SECONDS[min(meta["account_failures"] - 1, len(BACKOFF_SECONDS) - 1)]
        delay = min(delay, ACCOUNT_RETRY_MAX)
        meta["next_retry"] = now + delay
        dest = "dead" if now - since >= ACCOUNT_HOLD_SECONDS else "new"
        with self.lock():
            self._write_meta("cur", meta)
            self._move(meta["id"], "cur", dest)
        log.error("[%s] problema na conta de envio; %s: %s", meta["id"],
                  "movido para dead/" if dest == "dead" else f"nova tentativa em {delay}s",
                  meta["last_error"])

    # -- historico de envios ----------------------------------------------
    def record(self, meta, rcpts, account: str):
        entry = {"when": time.time(), "from": meta.get("envelope_from"), "to": rcpts,
                 "subject": meta.get("subject", ""), "account": account, "id": meta.get("id")}
        path = self.base / "history.jsonl"
        with self.lock():
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            lines.append(json.dumps(entry, ensure_ascii=False))
            atomic_write(path, ("\n".join(lines[-HISTORY_KEEP:]) + "\n").encode("utf-8"))

    def history(self):
        path = self.base / "history.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out[::-1]


# ---------------------------------------------------------------------------
# Destinatarios locais (root, cron) -> /etc/aliases -> admin_address
# ---------------------------------------------------------------------------
def load_aliases(path) -> dict:
    out = {}
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        if line.strip() and not line.lstrip().startswith("#") and ":" in line:
            name, targets = line.split(":", 1)
            out[name.strip().lower()] = [t.strip().strip('"') for t in targets.split(",") if t.strip()]
    return out


def _local_name(addr: str):
    name, _, domain = addr.partition("@")
    local = {"", "localhost", "localhost.localdomain",
             socket.gethostname().lower(), socket.getfqdn().lower()}
    return name.lower() if domain.lower() in local else None


def resolve_recipients(rcpts, aliases: dict, admin: str):
    """Retorna (enderecos_externos, locais_sem_destino)."""
    out, unresolved = [], []

    def walk(addr, depth):
        name = _local_name(addr)
        if name is None:
            out.append(addr)
            return True
        found = False
        if depth < 5:
            for target in aliases.get(name, []):
                if not target.startswith(("|", "/", ":include:")) and target.lower() != name:
                    found = walk(target, depth + 1) or found
        return found

    for addr in rcpts:
        if not walk(addr, 0):
            if admin:
                out.append(admin)
            else:
                unresolved.append(addr)
    return split_recipients(out), unresolved


# ---------------------------------------------------------------------------
# Envio upstream
# ---------------------------------------------------------------------------
def candidate_accounts(store: ConfigStore, meta: dict):
    """Conta do remetente, depois a padrao, depois as demais (se failover)."""
    accounts = []
    for stored in store.enabled_accounts():
        try:
            accounts.append(store.decrypted(stored))
        except Exception as exc:
            log.error("Conta '%s' ignorada: segredo ilegível (%s)",
                      stored.get("name") or stored.get("username"), type(exc).__name__)
    accounts = [a for a in accounts if not account_problems(a)]
    hint = (meta.get("hint_from") or meta.get("envelope_from") or "").strip().lower()

    def rank(acc):
        if hint and hint in ((acc.get("from_address") or "").lower(), (acc.get("username") or "").lower()):
            return 0
        return 1 if acc.get("is_default") else 2

    ordered = sorted(accounts, key=rank)
    return ordered if store.data.get("failover", True) else ordered[:1]


def rewrite_from(raw: bytes, target_from: str) -> bytes:
    """Troca o endereco do From pelo da conta, mantendo o nome do remetente."""
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        current = msg["From"]
        name, addr = email.utils.parseaddr(str(current)) if current else ("", "")
        same = addr.strip().lower() == target_from.strip().lower()
        if same and "Date" in msg and "Message-ID" in msg:
            return raw
        if not same:
            user, _, domain = target_from.partition("@")
            del msg["From"]
            msg["From"] = Address(display_name=name, username=user, domain=domain)
        if "Date" not in msg:
            msg["Date"] = email.utils.formatdate(localtime=True)
        if "Message-ID" not in msg:
            domain = re.sub(r"[^A-Za-z0-9.\-]", "-", target_from.rsplit("@", 1)[-1]) or "localhost"
            msg["Message-ID"] = email.utils.make_msgid(domain=domain)
        return msg.as_bytes(policy=policy.SMTP)
    except Exception:
        log.warning("Não foi possível reescrever o From; enviando a mensagem original.")
        return raw


def classify_error(exc: Exception) -> str:
    """'account' (trocar de conta), 'message' (nao adianta repetir) ou 'temporary'."""
    if isinstance(exc, OAuthError):
        return "account" if exc.permanent else "temporary"
    code = int(getattr(exc, "smtp_code", 0) or 0)
    if isinstance(exc, (smtplib.SMTPAuthenticationError, smtplib.SMTPSenderRefused)):
        return "account" if code >= 500 else "temporary"
    if isinstance(exc, smtplib.SMTPDataError) and code >= 500:
        detail = str(exc).lower()
        return "account" if ("sendasdenied" in detail or "5.7.60" in detail) else "message"
    return "temporary"


def short_error(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    for sep in (" Trace ID:", " Correlation ID:", " Timestamp:"):
        if sep in text:
            text = text.split(sep)[0]
    return text[:300]


class Connections:
    """Reaproveita a sessao SMTP autenticada de cada conta (uma por worker)."""
    IDLE = 30

    def __init__(self):
        self.open = {}

    def get(self, acc, on_token_refreshed=None):
        key = tuple(str(acc.get(k)) for k in
                    ("id", "host", "port", "security", "username", "password",
                     "refresh_token", "client_id", "verify_tls"))
        smtp, _ = self.open.pop(key, (None, 0))
        if smtp is not None:
            try:
                if smtp.noop()[0] == 250:
                    return key, smtp
            except Exception:
                pass
            self._quit(smtp)
        return key, open_upstream(acc, on_token_refreshed=on_token_refreshed)

    def put(self, key, smtp):
        self.open[key] = (smtp, time.time())

    @staticmethod
    def _quit(smtp):
        try:
            smtp.quit()
        except Exception:
            pass

    def close(self, idle_only=False):
        for key, (smtp, used) in list(self.open.items()):
            if not idle_only or time.time() - used > self.IDLE:
                self._quit(smtp)
                del self.open[key]


def send_via_account(acc, meta, raw, rcpts, conns, on_token_refreshed=None) -> dict:
    """Envia e devolve {destinatario_recusado: (codigo, motivo)}."""
    frm = account_from(acc)
    payload = rewrite_from(raw, frm)
    key, smtp = conns.get(acc, on_token_refreshed)
    try:
        refused = smtp.sendmail(frm, rcpts, payload)
    except smtplib.SMTPRecipientsRefused as exc:
        refused = exc.recipients
    except Exception:
        conns._quit(smtp)
        raise
    conns.put(key, smtp)
    return refused


def _drop_key(path: Path) -> tuple:
    try:
        st = path.lstat()
        return (path.name, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path.name, 0, 0)


def _drop_remove(path: Path, warned: set | None = None) -> None:
    """Remove uma entrada do drop sem nunca derrubar o worker.

    O que nao sai (pasta nao vazia...) avisa uma vez so: `warned` guarda as
    entradas ja avisadas para nao encher o mail.log a cada ciclo (~1 s).
    """
    key = _drop_key(path)
    try:
        if path.is_dir() and not path.is_symlink():
            path.rmdir()          # so sai se estiver vazio
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        if warned is None or key not in warned:
            log.warning("Não foi possível remover %s: %s", path.name, exc)
    finally:
        if warned is not None:
            if key in warned and not path.exists():
                warned.discard(key)
            elif path.exists():
                warned.add(key)
            warned.intersection_update(k for k in warned if (path.parent / k[0]).exists())


def ingest_drop(folder, spool: Spool, max_bytes: int, limit=100) -> int:
    """Recolhe o que o sendmail guardou enquanto o daemon estava parado.

    Qualquer usuario local escreve nesta pasta. O arquivo so e apagado depois
    de gravado na fila, ou se for invalido.
    """
    folder = Path(folder)
    if not folder.is_dir():
        return 0
    warned = getattr(spool, "_drop_warned", None)
    files = []
    for path in sorted(folder.glob("*.msg")):
        try:
            mode = path.lstat().st_mode
        except OSError:
            continue
        if stat.S_ISREG(mode):
            files.append(path)
        else:
            _drop_remove(path, warned)    # diretorio, link ou FIFO: nao ocupa a cota
    count = 0
    for path in files[:limit]:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as fh:
                info = os.fstat(fh.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                    raise ValueError("arquivo invalido ou grande demais")
                envelope = json.loads(fh.readline())
                sender = str(envelope["from"])
                rcpts = [str(r) for r in envelope["rcpts"]]
                raw = fh.read()
        except OSError as exc:
            log.error("Entrega local ilegível (%s): %s", path.name, exc)
            if exc.errno in (errno.ELOOP, errno.EACCES, errno.EPERM):
                _drop_remove(path, warned)
            continue
        except Exception as exc:
            log.error("Entrega local descartada (%s): %s", path.name, exc)
            _drop_remove(path, warned)
            continue
        try:
            spool.enqueue(sender, rcpts, raw)
        except OSError as exc:
            log.error("Fila indisponível, %s fica para depois: %s", path.name, exc)
            continue
        except Exception as exc:
            log.error("Entrega local descartada (%s): %s", path.name, exc)
        else:
            count += 1
        _drop_remove(path, warned)
    return count


class Worker(threading.Thread):
    def __init__(self, store: ConfigStore, spool: Spool, flush_event=None, number=1):
        super().__init__(daemon=True, name=f"spool-worker-{number}")
        self.store, self.spool, self.flush_event = store, spool, flush_event
        self.number = number
        self.conns = Connections()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        log.info("%s iniciado", self.name)
        errors = 0
        while not self._stop_event.is_set():
            try:
                self._cycle()
            except Exception:
                errors += 1
                log.exception("Erro inesperado no worker (seguidos: %d)", errors)
            else:
                errors = 0
            self.conns.close(idle_only=True)
            # Spool com problema (disco cheio, permissao): nao gira em fio
            # quente enchendo o journal; a espera cresce ate 30 s.
            self._stop_event.wait(1 if errors == 0 else min(2 ** errors, WORKER_ERROR_BACKOFF_MAX))
        self.conns.close()

    def _cycle(self):
        self.store.reload_if_changed()
        if self.number == 1:
            ingest_drop(self.store.data.get("drop_dir", ""), self.spool,
                        int(self.store.data.get("max_message_size_mb", 25)) * 1024 * 1024 + 65536)
        if self.flush_event is not None and self.flush_event.is_set():
            self.flush_event.clear()
            log.info("Flush: %d mensagem(ns)", self.spool.flush_due())
        for meta in self.spool.due_items():
            if self._stop_event.is_set():
                break
            if meta.get("id") and self.spool.claim(meta["id"]):
                self._handle(meta["id"])

    def _handle(self, qid):
        # A lista de due_items() pode estar velha: outro worker pode ter
        # processado e devolvido a mensagem. Vale o que esta no disco agora.
        meta = self.spool.read_meta(qid)
        if meta is None or float(meta.get("next_retry", 0)) > time.time():
            self.spool.unclaim(qid)
            return
        try:
            self._process(meta)
        except Exception as exc:
            # 4: nenhum erro pode deixar a mensagem presa em cur/
            log.exception("[%s] erro inesperado ao processar", qid)
            if self.spool.read_meta(qid) is None:
                return
            if meta.get("rcpts"):
                self.spool.release(meta, f"erro interno: {exc}",
                                   int(self.store.data.get("max_attempts", 8)))
            else:
                self.spool.discard(qid)   # ja entregue a todos

    def _process(self, meta):
        qid = meta["id"]
        data = self.store.data
        max_attempts = int(data.get("max_attempts", 8))
        try:
            raw = self.spool.read_raw(qid)
        except OSError as exc:
            self.spool.release(meta, f"mensagem ilegível: {exc}", 1)
            return
        rcpts, unresolved = resolve_recipients(
            split_recipients(meta.get("rcpts") or []),
            load_aliases(data.get("aliases_file", "/etc/aliases")), data.get("admin_address", ""))
        if unresolved:
            self.spool.enqueue(meta.get("envelope_from"), unresolved, raw, sub="dead",
                               error="Destinatário local sem alias. Defina o e-mail do administrador "
                                     "em Configurações (ou /etc/aliases) e tente de novo.")
        if not rcpts:
            self.spool.discard(qid)
            return
        meta["rcpts"] = rcpts
        candidates = candidate_accounts(self.store, meta)
        if not candidates:
            self.spool.hold(meta, "Nenhuma conta de envio ativa e legível.")
            return

        errors, kinds = [], []
        for acc in candidates:
            label = acc.get("name") or acc.get("username")
            try:
                refused = send_via_account(
                    acc, meta, raw, rcpts, self.conns,
                    on_token_refreshed=lambda tok, aid=acc.get("id"): self.store.update_refresh_token(aid, tok))
            except Exception as exc:
                kind = classify_error(exc)
                kinds.append(kind)
                errors.append(f"{label}: {short_error(exc)}")
                log.warning("[%s] falha (%s) via '%s': %s", qid, kind, label, short_error(exc))
                if kind == "message":
                    break
                continue
            self._finish(meta, raw, rcpts, refused, label, max_attempts)
            return
        if all(k == "account" for k in kinds):
            self.spool.hold(meta, " | ".join(errors))
        else:
            meta.pop("account_since", None)
            meta.pop("account_failures", None)
            self.spool.release(meta, " | ".join(errors), max_attempts,
                               force_dead="message" in kinds)

    def _finish(self, meta, raw, rcpts, refused, label, max_attempts):
        """Destinatarios entregues saem da mensagem: nunca ha reenvio a eles."""
        qid = meta["id"]
        delivered = [r for r in rcpts if r not in refused]
        meta["rcpts"] = [r for r in rcpts if r in refused]
        meta.pop("account_since", None)
        meta.pop("account_failures", None)
        if delivered:
            log.info("[%s] entregue via '%s' para %s", qid, label, ", ".join(delivered))
            try:
                self.spool.record(meta, delivered, label)
            except OSError as exc:
                log.error("[%s] entregue, mas o histórico não foi gravado: %s", qid, exc)
        later = [r for r in refused if int(refused[r][0]) < 500]
        never = [r for r in refused if r not in later]
        reason = "; ".join(f"{r}: {refused[r][0]}" for r in refused)
        if never:
            self.spool.enqueue(meta.get("envelope_from"), never, raw, meta.get("hint_from", ""),
                               sub="dead", error=f"Recusado pelo provedor: {reason}")
        if later:
            meta["rcpts"] = later
            self.spool.release(meta, f"Adiado pelo provedor: {reason}", max_attempts)
        else:
            self.spool.discard(qid)


# ---------------------------------------------------------------------------
# Servidor SMTP local
# ---------------------------------------------------------------------------
def client_allowed(ip: str, networks) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for net in networks:
        try:
            if addr in ipaddress.ip_network(str(net).strip(), strict=False):
                return True
        except ValueError:
            log.warning("Rede inválida em allowed_networks: %s", net)
    return False


class _Handler(socketserver.StreamRequestHandler):
    timeout = 300

    def _send(self, line: str):
        self.wfile.write((line + "\r\n").encode("utf-8", "replace"))
        self.wfile.flush()

    def handle(self):
        try:
            self._session()
        except (TimeoutError, ConnectionError):
            log.info("Conexão de %s encerrada", self.client_address[0])

    def _read_data(self):
        """Devolve (bytes, grande_demais). None se a conexao caiu no meio."""
        chunks, size, too_big = [], 0, False
        line_start, saw_crlf = True, False
        while True:
            line = self.rfile.readline(65536)
            if not line:
                return None, False
            if line_start and (line == b".\r\n" or (line == b".\n" and not saw_crlf)):
                return b"".join(chunks), too_big
            if line_start and line.startswith(b"."):
                line = line[1:]
            line_start = line.endswith(b"\n")
            if line.endswith(b"\r\n"):
                saw_crlf = True
            elif line_start:
                line = line[:-1] + b"\r\n"
            size += len(line)
            if size > self.server.max_bytes:
                too_big, chunks = True, []
            elif not too_big:
                chunks.append(line)

    def _session(self):
        srv, send = self.server, self._send
        srv.store.reload_if_changed()
        ip = self.client_address[0]
        if not client_allowed(ip, srv.store.data.get("allowed_networks", [])):
            log.warning("Conexão recusada de %s (fora de allowed_networks)", ip)
            send("554 5.7.1 Este cliente não pode usar o relay")
            return
        send(f"220 {socket.gethostname()} Email Relay local pronto")
        mail_from, rcpts = None, []

        while True:
            line = self.rfile.readline(4097)
            if not line:
                break
            if len(line) > 4096:
                send("500 5.5.6 Linha de comando longa demais")
                break
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                continue
            cmd = text.split(None, 1)[0].upper()
            arg = text[len(cmd):].strip()

            if cmd in ("EHLO", "HELO"):
                mail_from, rcpts = None, []
                if cmd == "HELO":
                    send(f"250 {socket.gethostname()}")
                else:
                    send(f"250-{socket.gethostname()}")
                    send(f"250-SIZE {srv.max_bytes}")
                    send("250 8BITMIME")
            elif cmd == "MAIL":
                if not srv.within_rate(ip):
                    send("450 4.7.1 Limite de envio atingido; tente em um minuto")
                    continue
                size = re.search(r"\bSIZE=(\d+)", arg, re.I)
                if size and int(size.group(1)) > srv.max_bytes:
                    send("552 5.3.4 Mensagem excede o tamanho máximo aceito")
                    continue
                match = ADDR_RE.search(arg)
                mail_from, rcpts = (match.group(1).strip() if match else ""), []
                send("250 2.1.0 OK")
            elif cmd == "RCPT":
                if mail_from is None:
                    send("503 5.5.1 Envie MAIL FROM primeiro")
                    continue
                found = split_recipients([re.sub(r"^TO:\s*", "", arg, flags=re.I)])
                if not found:
                    send("501 5.1.7 Endereço inválido")
                    continue
                merged = split_recipients(rcpts + found)
                if len(merged) > 100:
                    send("452 4.5.3 Destinatários demais nesta mensagem")
                    continue
                rcpts = merged
                send("250 2.1.5 OK")
            elif cmd == "DATA":
                if mail_from is None or not rcpts:
                    send("503 5.5.1 Envie MAIL FROM e RCPT TO primeiro")
                    continue
                send("354 Termine com <CR><LF>.<CR><LF>")
                raw, too_big = self._read_data()
                if raw is None:
                    log.warning("Conexão de %s caiu durante DATA; nada enfileirado", ip)
                    return
                if too_big:
                    send("552 5.3.4 Mensagem excede o tamanho máximo aceito")
                else:
                    try:
                        qid = srv.spool.enqueue(mail_from, rcpts, raw, hint_from=mail_from)
                    except OSError as exc:
                        log.error("Falha ao gravar no spool: %s", exc)
                        send("451 4.3.0 Fila indisponível; tente de novo")
                    else:
                        log.info("Aceito %s de %s para %s (%d bytes)", qid, mail_from, rcpts, len(raw))
                        send(f"250 2.0.0 Ok: enfileirado como {qid}")
                mail_from, rcpts = None, []
            elif cmd == "RSET":
                mail_from, rcpts = None, []
                send("250 2.0.0 OK")
            elif cmd == "NOOP":
                send("250 2.0.0 OK")
            elif cmd == "QUIT":
                send("221 2.0.0 Tchau")
                break
            elif cmd == "VRFY":
                send("252 2.1.5 Endereço será aceito")
            else:
                send("502 5.5.2 Comando não reconhecido")


class RelayTCPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128   # fila de conexoes pendentes do listen()

    def __init__(self, address, store: ConfigStore, spool: Spool):
        self.store, self.spool = store, spool
        self.max_bytes = int(store.data.get("max_message_size_mb", 25)) * 1024 * 1024
        self.slots = threading.BoundedSemaphore(int(store.data.get("max_connections", 50)))
        self._rate, self._rate_lock = {}, threading.Lock()
        self._rate_pruned = 0.0
        super().__init__(address, _Handler)

    def within_rate(self, ip: str) -> bool:
        limit = int(self.store.data.get("rate_limit_per_minute", 60))
        if not limit or ip.startswith("127.") or ip == "::1":
            return True
        with self._rate_lock:
            now = time.time()
            if now - self._rate_pruned > 60:
                # IPs sem uso ha mais de um minuto nao ficam acumulando na memoria
                for stale in [k for k, q in self._rate.items() if not q or now - q[-1] > 60]:
                    del self._rate[stale]
                self._rate_pruned = now
            seen = self._rate.setdefault(ip, deque())
            while seen and now - seen[0] > 60:
                seen.popleft()
            if len(seen) >= limit:
                return False
            seen.append(now)
            return True

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"421 4.7.0 Muitas conexoes; tente de novo\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def serve(store: ConfigStore, flush_event=None):
    spool = Spool(spool_dir_for(store.path))
    recovered = spool.recover()
    if recovered:
        log.info("Recuperadas %d mensagens interrompidas", recovered)

    host = normalize_listen_host(store.data.get("listen_host", "0.0.0.0"))
    port = int(store.data.get("listen_port", 25))
    try:
        server = RelayTCPServer((host, port), store, spool)
    except OSError as exc:
        log.error("Não foi possível escutar em %s:%s: %s", host, port, exc)
        raise SystemExit(1)

    # Workers so depois da porta aberta: se o bind falhar, nada fica rodando.
    workers = [Worker(store, spool, flush_event, n + 1)
               for n in range(max(1, min(int(store.data.get("workers", 2)), 8)))]
    for worker in workers:
        worker.start()
    log.info("Escutando em %s:%d (redes permitidas: %s)", host, port,
             ", ".join(store.data.get("allowed_networks", [])))

    previous_handlers = {}

    def _stop(signum, _frame):
        # systemctl stop/restart manda SIGTERM. shutdown() so pode ser chamado
        # de outra thread, entao ele roda em uma thread auxiliar.
        log.info("Sinal %s recebido; encerrando...", signal.Signals(signum).name)
        threading.Thread(target=server.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[sig] = signal.signal(sig, _stop)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        for worker in workers:
            worker.stop()
        # Espera o envio em andamento terminar (o que sobrar em cur/ volta
        # para new/ na proxima inicializacao; nada se perde).
        deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
        for worker in workers:
            worker.join(timeout=max(0.1, deadline - time.monotonic()))
        server.server_close()
        log.info("Servidor encerrado.")
