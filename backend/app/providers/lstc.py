"""Lang & Schwarz Exchange (ls-tc.de): preços em euros em tempo real das ações negociadas na Alemanha,
das 7:30 às 23:00 (hora alemã), dias úteis. Página pública, sem chave."""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .base import ProviderError, RateLimiter

BERLIN = ZoneInfo("Europe/Berlin")
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _num(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def parse_quote(html: str, instrument_id: int, now: datetime) -> dict | None:
    m = re.search(rf'item="{instrument_id}@1" field="mid"[^>]*>([\d.,]+)', html)
    if not m:
        return None
    out = {"price": _num(m.group(1)), "source": "lstc"}
    for f in ("bid", "ask"):
        x = re.search(rf'item="{instrument_id}@1" field="{f}"[^>]*>([\d.,]+)', html)
        out[f] = _num(x.group(1)) if x else None
    t = re.search(rf'item="{instrument_id}@1" field="midTime"[^>]*>(\d\d:\d\d:\d\d)', html)
    local = now.astimezone(BERLIN)
    if t:
        hh, mm, ss = map(int, t.group(1).split(":"))
        ts = local.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        if ts > local:  # hora de ontem (ex.: depois da meia-noite)
            from datetime import timedelta

            ts -= timedelta(days=1)
    else:
        ts = local
    out["provider_ts"] = ts.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    out["prev_close"] = None  # vem do gráfico do dia (LSTCProvider.prev_close)
    return out


class LSTCProvider:
    name = "lstc"
    base = "https://www.ls-tc.de"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport
        self.limiter = RateLimiter(60, 60)

    def _c(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True, transport=self.transport)

    async def search(self, query: str) -> list[dict]:
        await self.limiter.acquire()
        try:
            async with self._c() as c:
                r = await c.get(f"{self.base}/_rpc/json/.lstc/instrument/search/main", params={"q": query, "localeId": 2})
        except httpx.HTTPError as e:
            raise ProviderError(f"lstc: {e}") from e
        if r.status_code != 200:
            raise ProviderError(f"lstc: pesquisa indisponível ({r.status_code})")
        data = r.json()
        return [x for x in data if x.get("categorySymbol") == "STK"] if isinstance(data, list) else []

    async def prev_close(self, instrument_id: int) -> float | None:
        await self.limiter.acquire()
        try:
            async with self._c() as c:
                r = await c.get(f"{self.base}/_rpc/json/instrument/chart/dataForInstrument",
                                params={"instrumentId": instrument_id, "marketId": 1, "quotetype": "mid", "series": "intraday", "localeId": 2})
            for pl in (r.json().get("info") or {}).get("plotlines") or []:
                if pl.get("id") == "previousDay":
                    return float(pl["value"])
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        return None

    async def quote(self, instrument_id: int, now: datetime) -> dict | None:
        await self.limiter.acquire()
        try:
            async with self._c() as c:
                r = await c.get(f"{self.base}/de/aktie/{instrument_id}")
        except httpx.HTTPError as e:
            raise ProviderError(f"lstc: {e}") from e
        if r.status_code != 200:
            raise ProviderError(f"lstc: cotação indisponível ({r.status_code})")
        return parse_quote(r.text, instrument_id, now)
