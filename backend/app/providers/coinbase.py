"""Coinbase Exchange (API pública, sem chave) — preços e histórico de criptomoedas em USD, 24/7."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .base import BaseProvider, RateLimiter

GRANULARITY = {"5min": 300, "1h": 3600, "1day": 86400}


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


class CoinbaseProvider(BaseProvider):
    name = "coinbase"
    base_url = "https://api.exchange.coinbase.com"

    def __init__(self, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(8, 1)), **kw)

    async def quote(self, product: str) -> dict | None:
        t = await self.get_json(f"/products/{product}/ticker")
        st = await self.get_json(f"/products/{product}/stats", cache_ttl=20)
        if not t or "price" not in t:
            return None
        price = float(t["price"])
        open24 = float(st.get("open") or 0) if st else 0
        return {
            "price": price,
            "prev_close": open24 or None,
            "change_pct": ((price / open24 - 1) * 100) if open24 else None,  # variação 24h
            "day_high": float(st["high"]) if st and st.get("high") else None,
            "day_low": float(st["low"]) if st and st.get("low") else None,
            "volume": float(st["volume"]) if st and st.get("volume") else None,
            "provider_ts": _parse_iso(t["time"]) if t.get("time") else datetime.now(timezone.utc).replace(tzinfo=None),
            "source": self.name,
        }

    async def candles(self, product: str, interval: str, days: int) -> list[dict]:
        gran = GRANULARITY[interval]
        end = datetime.now(timezone.utc).replace(tzinfo=None)
        start_limit = end - timedelta(days=days)
        bars: dict[datetime, dict] = {}
        cursor = end
        for _ in range(12):  # no máximo 12 páginas de 300 velas
            start = max(start_limit, cursor - timedelta(seconds=gran * 300))
            d = await self.get_json(f"/products/{product}/candles", {
                "granularity": gran, "start": start.isoformat() + "Z", "end": cursor.isoformat() + "Z"})
            for row in d or []:
                ts = datetime.fromtimestamp(row[0], tz=timezone.utc).replace(tzinfo=None)
                bars[ts] = {"ts": ts, "low": float(row[1]), "high": float(row[2]), "open": float(row[3]),
                            "close": float(row[4]), "volume": float(row[5])}
            if start <= start_limit or not d:
                break
            cursor = start
        return [bars[k] for k in sorted(bars)]
