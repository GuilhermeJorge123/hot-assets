"""Difusão de preços em tempo real.

Os streams (Coinbase e Finnhub) publicam cada novo preço aqui; os browsers ligados recebem-no
de imediato por Server-Sent Events. A base de dados é atualizada a cada poucos segundos (não a cada
transação) para não sobrecarregar o SQLite; o estado em memória é sempre o mais recente.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from ..models import utcnow
from .market import price_status


class LiveHub:
    def __init__(self) -> None:
        self.quotes: dict[str, dict] = {}
        self.version = 0
        self._event: asyncio.Event | None = None

    def _ev(self) -> asyncio.Event:
        if self._event is None:
            self._event = asyncio.Event()
        return self._event

    def publish(self, symbol: str, asset_type: str, currency: str, price: float, provider_ts: datetime,
                prev_close: float | None, source: str) -> None:
        self.version += 1
        change = ((price / prev_close - 1) * 100) if prev_close else None
        self.quotes[symbol] = {
            "symbol": symbol, "price": price, "change_pct": change, "prev_close": prev_close,
            "provider_ts": provider_ts.isoformat(timespec="milliseconds") + "Z", "source": source,
            "status": price_status(asset_type, provider_ts, utcnow()), "currency": currency,
            "asset_type": asset_type, "v": self.version,
        }
        ev = self._ev()
        self._event = asyncio.Event()
        ev.set()

    def since(self, version: int) -> list[dict]:
        return [q for q in self.quotes.values() if q["v"] > version]

    async def wait(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._ev().wait(), timeout)
        except asyncio.TimeoutError:
            pass


hub = LiveHub()
