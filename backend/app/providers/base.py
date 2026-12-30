"""Infraestrutura comum dos adaptadores: rate limiting, retries, cache e estado."""
from __future__ import annotations

import asyncio
import re
import logging
import time
from datetime import date
from typing import Any

import httpx

from ..db import session_scope
from ..models import ProviderStatus, utcnow

log = logging.getLogger("providers")


class ProviderError(Exception):
    pass


class RateLimitError(ProviderError):
    pass


class RateLimiter:
    """Limitador por janela deslizante (chamadas por período) + teto diário opcional."""

    def __init__(self, calls: int, period_s: float, daily_cap: int | None = None):
        self.calls, self.period, self.daily_cap = calls, period_s, daily_cap
        self._stamps: list[float] = []
        self._lock = asyncio.Lock()
        self._day = date.today()
        self._day_count = 0

    def remaining_today(self) -> int | None:
        if self.daily_cap is None:
            return None
        if date.today() != self._day:
            return self.daily_cap
        return max(0, self.daily_cap - self._day_count)

    async def acquire(self, max_wait_s: float = 20.0) -> None:
        async with self._lock:
            if date.today() != self._day:
                self._day, self._day_count = date.today(), 0
            if self.daily_cap is not None and self._day_count >= self.daily_cap:
                raise RateLimitError("limite diário atingido")
            start = time.monotonic()
            while True:
                now = time.monotonic()
                self._stamps = [t for t in self._stamps if now - t < self.period]
                if len(self._stamps) < self.calls:
                    self._stamps.append(now)
                    self._day_count += 1
                    return
                wait = self.period - (now - self._stamps[0]) + 0.05
                if now - start + wait > max_wait_s:
                    raise RateLimitError("limite por minuto atingido")
                await asyncio.sleep(wait)


class TTLCache:
    def __init__(self):
        self._d: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        v = self._d.get(key)
        if not v:
            return None
        if v[0] < time.monotonic():
            self._d.pop(key, None)
            return None
        return v[1]

    def set(self, key: str, value: Any, ttl_s: float) -> None:
        self._d[key] = (time.monotonic() + ttl_s, value)


_SECRET = re.compile(r"(?i)(api_?key|token|apikey|key|secret)=([^&\s'\"]+)")
# não são falhas da fonte: símbolo que a fonte não cobre (404) ou limite gratuito por minuto (429), que passa sozinho
_NOT_OUTAGE = ("404", "not found", "429", "too many requests", "limite por minuto", "sem dados")


def redact(msg: str) -> str:
    """Tira chaves de API de mensagens e URLs antes de as guardar ou mostrar."""
    return _SECRET.sub(lambda m: f"{m.group(1)}=***", msg or "")


def record_status(provider: str, ok: bool, msg: str = "", configured: bool = True) -> None:
    msg = redact(msg)
    if not ok and any(x in msg.lower() for x in _NOT_OUTAGE):
        log.info("%s: %s (não conta como falha da fonte)", provider, msg[:200])
        ok = None  # conta o pedido, não muda o estado
    try:
        with session_scope() as s:
            st = s.get(ProviderStatus, provider) or ProviderStatus(provider=provider)
            st.configured = configured
            today = date.today()
            if st.calls_day != today:
                st.calls_day, st.calls_today = today, 0
            st.calls_today = (st.calls_today or 0) + 1
            if ok:
                st.last_success = utcnow()
            elif ok is False:
                st.last_error = utcnow()
                st.last_error_msg = msg[:500]
            s.add(st)
    except Exception:  # nunca deixar o registo de estado partir a recolha
        log.exception("falha a registar estado de %s", provider)


class BaseProvider:
    name = "base"
    base_url = ""

    def __init__(self, limiter: RateLimiter | None = None, timeout: float = 15.0, transport: httpx.AsyncBaseTransport | None = None):
        self.limiter = limiter
        self.timeout = timeout
        self.transport = transport  # permite injetar respostas simuladas nos testes
        self.cache = TTLCache()

    @property
    def configured(self) -> bool:
        return True

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout, transport=self.transport,
                                 headers={"User-Agent": "HotAssetsAI/1.0"}, follow_redirects=True)

    async def get_json(self, path: str, params: dict | None = None, retries: int = 2, cache_ttl: float = 0) -> Any:
        key = f"{path}?{sorted((params or {}).items())}"
        if cache_ttl:
            hit = self.cache.get(key)
            if hit is not None:
                return hit
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            if self.limiter:
                await self.limiter.acquire()
            try:
                async with self._client() as c:
                    r = await c.get(path, params=params)
                if r.status_code == 429:
                    raise RateLimitError(f"{self.name}: HTTP 429")
                if r.status_code in (401, 403):
                    raise ProviderError(f"{self.name}: acesso negado (HTTP {r.status_code}) — verificar chave/plano")
                r.raise_for_status()
                data = r.json()
                record_status(self.name, True, configured=self.configured)
                if cache_ttl:
                    self.cache.set(key, data, cache_ttl)
                return data
            except (httpx.TransportError, httpx.HTTPStatusError, RateLimitError) as e:
                last_exc = e
                if attempt < retries:
                    await asyncio.sleep(1.5 * (2**attempt))
                    continue
            except ProviderError as e:
                last_exc = e
                break
            except ValueError as e:  # JSON inválido
                last_exc = ProviderError(f"{self.name}: resposta inválida ({e})")
                break
        record_status(self.name, False, str(last_exc), configured=self.configured)
        raise last_exc if isinstance(last_exc, ProviderError) else ProviderError(f"{self.name}: {last_exc}")
