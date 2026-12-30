"""Yahoo Finance (endpoint público de gráficos, sem chave) — histórico OHLCV e cotação de ações/ETF.

Não é uma API oficial nem garantida; serve uso pessoal. A app usa-a por omissão para que ninguém
precise de criar contas, e recorre ao Twelve Data se o Yahoo falhar (quando houver chave).
"""
from __future__ import annotations

import asyncio

import httpx
from datetime import datetime, timedelta, timezone

from .base import BaseProvider, ProviderError, RateLimiter
from ..services.market import to_ny

PARAMS = {"5min": ("5m", "5d"), "1h": ("60m", "3mo"), "1day": ("1d", "max")}


def _range_for(interval: str, days: int) -> str:
    if interval == "5min":
        return "5d" if days > 1 else "1d"
    if interval == "1h":
        return "1mo" if days <= 31 else "3mo" if days <= 92 else "1y"
    for lim, r in ((7, "1mo"), (31, "3mo"), (183, "1y"), (366, "2y"), (1830, "5y")):
        if days <= lim:
            return r
    return "max"


class YahooProvider(BaseProvider):
    name = "yahoo"
    base_url = "https://query1.finance.yahoo.com"

    def __init__(self, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(20, 60)), **kw)

    async def _chart(self, symbol: str, interval: str, rng: str, since: datetime | None = None) -> dict:
        params = {"interval": interval, "range": rng, "includePrePost": "false"}
        if since is not None:  # "range=max" devolve barras mensais: para muitos anos de barras diárias pede por datas
            params = {"interval": interval, "period1": int(since.timestamp()), "period2": int(datetime.now(timezone.utc).timestamp()),
                      "includePrePost": "false", "events": "split"}
        try:
            d = await self.get_json(f"/v8/finance/chart/{symbol}", params, retries=1, cache_ttl=10)
        except ProviderError:  # limite temporário (429): tenta o servidor alternativo do Yahoo
            await asyncio.sleep(2)
            d = await self.get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}", params, retries=2, cache_ttl=10)
        res = ((d or {}).get("chart") or {}).get("result") or []
        return res[0] if res else {}

    @staticmethod
    def parse_bars(res: dict, interval: str) -> list[dict]:
        ts = res.get("timestamp") or []
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        out = []
        for i, t in enumerate(ts):
            try:
                o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            except (KeyError, IndexError):
                continue
            if None in (o, h, l, c):
                continue  # períodos sem negociação: nunca inventar valores
            dt = datetime.fromtimestamp(t, tz=timezone.utc).replace(tzinfo=None)
            if interval == "1day":  # convenção interna: barra diária = data da sessão (Nova Iorque) às 00:00
                dt = datetime.combine(to_ny(dt).date(), datetime.min.time())
            out.append({"ts": dt, "open": float(o), "high": float(h), "low": float(l), "close": float(c),
                        "volume": float((q.get("volume") or [0] * len(ts))[i] or 0)})
        dedup = {b["ts"]: b for b in out}
        return [dedup[k] for k in sorted(dedup)]

    async def bars(self, symbol: str, interval: str, days: int) -> list[dict]:
        rng = _range_for(interval, days)
        since = datetime.now(timezone.utc) - timedelta(days=days) if interval == "1day" and rng == "max" else None
        res = await self._chart(symbol, PARAMS[interval][0], rng, since)
        return self.parse_bars(res, interval)

    async def quote(self, symbol: str) -> dict | None:
        res = await self._chart(symbol, "5m", "1d")
        m = res.get("meta") or {}
        if not m.get("regularMarketPrice") or not m.get("regularMarketTime"):
            return None
        price = float(m["regularMarketPrice"])
        prev = m.get("chartPreviousClose") or m.get("previousClose")
        return {
            "price": price, "prev_close": float(prev) if prev else None,
            "change_pct": (price / float(prev) - 1) * 100 if prev else None,
            "day_high": m.get("regularMarketDayHigh"), "day_low": m.get("regularMarketDayLow"),
            "volume": m.get("regularMarketVolume"),
            "provider_ts": datetime.fromtimestamp(m["regularMarketTime"], tz=timezone.utc).replace(tzinfo=None),
            "source": self.name,
        }

    async def quotes(self, symbols: list[str]) -> dict[str, dict]:
        """Cotações em lote (até 20 símbolos por pedido) — evita os limites do Yahoo."""
        out: dict[str, dict] = {}
        for i in range(0, len(symbols), 20):
            chunk = symbols[i:i + 20]
            params = {"symbols": ",".join(chunk), "range": "1d", "interval": "5m"}
            try:
                d = await self.get_json("/v7/finance/spark", params, retries=2, cache_ttl=10)
            except ProviderError:  # limite temporário: servidor alternativo, com mais paciência
                await asyncio.sleep(4)
                d = await self.get_json("https://query2.finance.yahoo.com/v7/finance/spark", params, retries=3, cache_ttl=10)
            for r in ((d or {}).get("spark") or {}).get("result") or []:
                try:
                    m = r["response"][0]["meta"]
                except (KeyError, IndexError, TypeError):
                    continue
                if not m.get("regularMarketPrice") or not m.get("regularMarketTime"):
                    continue
                price = float(m["regularMarketPrice"])
                prev = m.get("chartPreviousClose") or m.get("previousClose")
                out[r["symbol"]] = {
                    "price": price, "prev_close": float(prev) if prev else None,
                    "change_pct": (price / float(prev) - 1) * 100 if prev else None,
                    "day_high": m.get("regularMarketDayHigh"), "day_low": m.get("regularMarketDayLow"),
                    "volume": m.get("regularMarketVolume"),
                    "provider_ts": datetime.fromtimestamp(m["regularMarketTime"], tz=timezone.utc).replace(tzinfo=None),
                    "source": self.name,
                }
        return out


class YahooFundamentals:
    """Dados da empresa e dos analistas (Yahoo quoteSummary). Precisa de um cookie e de um 'crumb' do Yahoo,
    obtidos automaticamente e renovados quando expiram. Sem chave."""

    name = "yahoo"
    MODULES = ("financialData,defaultKeyStatistics,summaryDetail,earningsTrend,assetProfile,price,recommendationTrend,"
               "earningsHistory,upgradeDowngradeHistory,calendarEvents,netSharePurchaseActivity")
    UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport
        self._client: httpx.AsyncClient | None = None
        self._crumb: str | None = None
        self.limiter = RateLimiter(20, 60)

    def _c(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15, headers=self.UA, follow_redirects=True, transport=self.transport)
        return self._client

    async def _refresh_crumb(self) -> None:
        c = self._c()
        try:
            await c.get("https://fc.yahoo.com")
        except httpx.HTTPError:
            pass  # a página devolve erro mas deixa o cookie
        r = await c.get("https://query2.finance.yahoo.com/v1/test/getcrumb")
        if r.status_code != 200 or not r.text or "<" in r.text or " " in r.text.strip():
            raise ProviderError(f"yahoo: sem acesso aos dados da empresa ({r.status_code})")
        self._crumb = r.text.strip()

    async def summary(self, symbol: str) -> dict | None:
        await self.limiter.acquire()
        for attempt in range(2):
            if not self._crumb:
                await self._refresh_crumb()
            try:
                r = await self._c().get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}",
                                        params={"modules": self.MODULES, "crumb": self._crumb})
            except httpx.HTTPError as e:
                raise ProviderError(f"yahoo: {e}") from e
            if r.status_code == 401 and attempt == 0:
                self._crumb = None
                continue
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                raise ProviderError(f"yahoo: dados da empresa indisponíveis ({r.status_code})")
            res = (r.json().get("quoteSummary") or {}).get("result") or []
            return res[0] if res else None
        return None
