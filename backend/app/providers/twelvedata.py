"""Twelve Data — histórico OHLCV (ações/ETF EUA) para gráficos e indicadores.

Plano gratuito: 8 créditos/min, 800/dia, mercados dos EUA. Cada série = 1 crédito.
"""
from __future__ import annotations

from datetime import datetime

from ..config import get_settings
from .base import BaseProvider, ProviderError, RateLimiter

INTERVALS = {"5min": "5min", "1h": "1h", "1day": "1day"}


class TwelveDataProvider(BaseProvider):
    name = "twelvedata"
    base_url = "https://api.twelvedata.com"

    def __init__(self, api_key: str | None = None, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(8, 61, daily_cap=780)), **kw)
        self.api_key = api_key if api_key is not None else get_settings().twelvedata_api_key

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def time_series(self, symbol: str, interval: str, outputsize: int = 300) -> list[dict]:
        if not self.api_key:
            raise ProviderError("twelvedata: chave não configurada")
        if interval not in INTERVALS:
            raise ValueError(interval)
        d = await self.get_json("/time_series", {
            "symbol": symbol, "interval": INTERVALS[interval], "outputsize": min(outputsize, 5000),
            "timezone": "UTC", "apikey": self.api_key, "order": "asc",
        }, retries=1)
        if not isinstance(d, dict) or d.get("status") == "error":
            raise ProviderError(f"twelvedata: {d.get('message') if isinstance(d, dict) else 'resposta inválida'}")
        bars = []
        for v in d.get("values", []):
            raw = v["datetime"]
            ts = datetime.fromisoformat(raw) if len(raw) > 10 else datetime.fromisoformat(raw + "T00:00:00")
            try:
                bars.append({"ts": ts, "open": float(v["open"]), "high": float(v["high"]), "low": float(v["low"]),
                             "close": float(v["close"]), "volume": float(v.get("volume") or 0)})
            except (KeyError, ValueError):
                continue  # ignora linhas inválidas em vez de inventar valores
        bars.sort(key=lambda b: b["ts"])
        return bars
