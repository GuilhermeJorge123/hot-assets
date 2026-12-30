"""Frankfurter (taxas de referência do BCE, sem chave) — conversão cambial."""
from __future__ import annotations

from datetime import date

from .base import BaseProvider, RateLimiter


class FrankfurterProvider(BaseProvider):
    name = "frankfurter"
    base_url = "https://api.frankfurter.dev/v1"

    def __init__(self, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(10, 1)), **kw)

    async def series(self, base: str, quote: str, start: date, end: date | None = None) -> dict[date, float]:
        path = f"/{start.isoformat()}..{end.isoformat() if end else ''}"
        d = await self.get_json(path, {"base": base, "symbols": quote}, cache_ttl=3600)
        out = {}
        for day, rates in (d or {}).get("rates", {}).items():
            if quote in rates:
                out[date.fromisoformat(day)] = float(rates[quote])
        return out

    async def latest(self, base: str, quote: str) -> tuple[date, float] | None:
        d = await self.get_json("/latest", {"base": base, "symbols": quote}, cache_ttl=1800)
        if d and quote in d.get("rates", {}):
            return date.fromisoformat(d["date"]), float(d["rates"][quote])
        return None
