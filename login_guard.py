#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Vagner Fonseca <vagner@vagner.net.br>
"""
Proteção contra força bruta no login da tela web.

Antes (1.4): um contador global de 5 falhas em 5 minutos. Isso barrava o
atacante, mas também o administrador legítimo: qualquer máquina da rede
errada a senha 5 vezes e tranca a tela para todos (negação de serviço).

Agora, em camadas:
- **por origem** (IP): espera exponencial (0,5 s, 1 s, 2 s ... até 30 s)
  antes de cada nova tentativa e bloqueio temporário (10 min) após muitas
  falhas seguidas — o atacante fica lento, o resto da rede não é afetado;
- **global**: teto alto (100 falhas em 10 min) só como freio final contra
  um ataque distribuído; não atrapalha o uso normal;
- tentativas bem-sucedidas zeram a origem e não contam para o freio global.

A senha é sempre conferida com um hash scrypt completo (ver
config.verify_password), mesmo vazia, para o tempo de resposta não revelar
nada.
"""
from __future__ import annotations

import math
import time

WINDOW_SECONDS = 600          # janela de contagem
FREE_ATTEMPTS = 2             # falhas sem espera
BASE_DELAY = 0.5              # s, primeira espera (após FREE_ATTEMPTS)
MAX_DELAY = 30.0              # s, teto da espera
BLOCK_AFTER = 20              # falhas dentro da janela -> bloqueio
BLOCK_SECONDS = 600           # duração do bloqueio
GLOBAL_LIMIT = 100            # falhas de todas as origens na janela
MAX_TRACKED_ORIGINS = 512     # teto de origens guardadas (poda LRU)


def _now() -> float:
    return time.monotonic()


class LoginGuard:
    def __init__(self, clock=_now):
        self._clock = clock
        self._fails: dict[str, list[float]] = {}
        self._blocked_until: dict[str, float] = {}
        self._global: list[float] = []

    # -- internos ----------------------------------------------------------
    def _prune(self, key: str, now: float) -> list[float]:
        seen = [t for t in self._fails.get(key, []) if now - t < WINDOW_SECONDS]
        if seen:
            self._fails[key] = seen
        else:
            self._fails.pop(key, None)
        if self._blocked_until.get(key, 0) <= now:
            self._blocked_until.pop(key, None)
        self._global = [t for t in self._global if now - t < WINDOW_SECONDS]
        if len(self._fails) > MAX_TRACKED_ORIGINS:
            # descarta as origens mais antigas (as primeiras inseridas)
            for old in list(self._fails)[: len(self._fails) - MAX_TRACKED_ORIGINS]:
                self._fails.pop(old, None)
                self._blocked_until.pop(old, None)
        return seen

    # -- API ---------------------------------------------------------------
    def delay_for(self, key: str) -> float:
        """Segundos que a origem ainda deve esperar (0 = pode tentar)."""
        now = self._clock()
        seen = self._prune(key, now)
        wait = 0.0
        until = self._blocked_until.get(key, 0)
        if until > now:
            wait = until - now
        extra = len(seen) - FREE_ATTEMPTS
        if extra > 0:
            wait = max(wait, min(BASE_DELAY * (2 ** (extra - 1)), MAX_DELAY))
        if len(self._global) >= GLOBAL_LIMIT:
            wait = max(wait, min(60.0, float(len(self._global) - GLOBAL_LIMIT + 30)))
        return wait

    def global_exceeded(self) -> bool:
        self._prune("", self._clock())
        return len(self._global) >= GLOBAL_LIMIT

    def record_failure(self, key: str) -> None:
        now = self._clock()
        seen = self._prune(key, now)
        seen.append(now)
        self._fails[key] = seen
        self._global.append(now)
        if len(seen) >= BLOCK_AFTER:
            self._blocked_until[key] = now + BLOCK_SECONDS

    def record_success(self, key: str) -> None:
        self._fails.pop(key, None)
        self._blocked_until.pop(key, None)

    def reset(self) -> None:
        self._fails.clear()
        self._blocked_until.clear()
        self._global.clear()


def human_wait(seconds: float) -> str:
    """'45 s' ou '12 min' para a mensagem na tela."""
    seconds = max(0, int(math.ceil(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    return f"{math.ceil(seconds / 60)} min"
