"""Finnhub — cotações de ações dos EUA, notícias, perfis e diretório de símbolos.

Plano gratuito: ~60 chamadas/min, cotações EUA, notícias, WebSocket (50 símbolos).
Candles de ações NÃO estão incluídos no plano gratuito (usamos Twelve Data para histórico).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from ..config import get_settings
from .base import BaseProvider, ProviderError, RateLimiter


def _ts(unix: int | float | None) -> datetime | None:
    if not unix:
        return None
    return datetime.fromtimestamp(float(unix), tz=timezone.utc).replace(tzinfo=None)


class FinnhubProvider(BaseProvider):
    name = "finnhub"
    base_url = "https://finnhub.io/api/v1"

    def __init__(self, api_key: str | None = None, **kw):
        super().__init__(limiter=kw.pop("limiter", RateLimiter(50, 60)), **kw)
        self.api_key = api_key if api_key is not None else get_settings().finnhub_api_key

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def _get(self, path: str, params: dict | None = None, **kw):
        if not self.api_key:
            raise ProviderError("finnhub: chave não configurada")
        p = dict(params or {})
        p["token"] = self.api_key
        return await self.get_json(path, p, **kw)

    async def quote(self, symbol: str) -> dict | None:
        d = await self._get("/quote", {"symbol": symbol})
        if not isinstance(d, dict) or not d.get("c") or not d.get("t"):
            return None  # símbolo desconhecido ou sem dados
        return {
            "price": float(d["c"]),
            "prev_close": float(d["pc"]) if d.get("pc") else None,
            "change_pct": float(d["dp"]) if d.get("dp") is not None else None,
            "day_high": d.get("h"),
            "day_low": d.get("l"),
            "open": d.get("o"),
            "provider_ts": _ts(d["t"]),
            "source": self.name,
        }

    @staticmethod
    def _norm_news(items: list, provider_tag: str = "finnhub") -> list[dict]:
        out = []
        for it in items or []:
            url, title = it.get("url"), (it.get("headline") or "").strip()
            pub = _ts(it.get("datetime"))
            if not url or not title or not pub:
                continue
            related = [t.strip().upper() for t in (it.get("related") or "").split(",") if t.strip()]
            out.append({
                "url": url,
                "title": title,
                "publisher": it.get("source") or "",
                "summary": (it.get("summary") or "").strip(),
                "published_at": pub,
                "provider": provider_tag,
                "provider_id": str(it.get("id") or ""),
                "tickers": related,
            })
        return out

    async def general_news(self, min_id: int | None = None) -> list[dict]:
        params = {"category": "general"}
        if min_id:
            params["minId"] = min_id
        return self._norm_news(await self._get("/news", params))

    async def category_news(self, category: str) -> list[dict]:
        return self._norm_news(await self._get("/news", {"category": category}))

    async def company_news(self, symbol: str, start: date, end: date) -> list[dict]:
        d = await self._get("/company-news", {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()}, cache_ttl=600)
        items = self._norm_news(d)
        for i in items:
            if symbol not in i["tickers"]:
                i["tickers"].append(symbol)
        return items

    async def profile(self, symbol: str) -> dict | None:
        d = await self._get("/stock/profile2", {"symbol": symbol}, cache_ttl=86400)
        if not d or not d.get("ticker"):
            return None
        mc = d.get("marketCapitalization")
        return {
            "symbol": d["ticker"],
            "name": d.get("name") or symbol,
            "exchange": d.get("exchange") or "",
            "currency": d.get("currency") or "USD",
            "industry": d.get("finnhubIndustry") or "", "country": d.get("country") or "",
            "market_cap": float(mc) * 1e6 if mc else None,  # Finnhub devolve em milhões
        }

    async def symbol_directory(self, exchange: str = "US") -> list[dict]:
        d = await self._get("/stock/symbol", {"exchange": exchange})
        return [
            {"symbol": x["symbol"], "description": x.get("description", ""), "type": x.get("type", ""),
             "exchange": x.get("mic", ""), "currency": x.get("currency", "USD")}
            for x in (d or []) if x.get("symbol")
        ]

    async def search(self, q: str) -> list[dict]:
        d = await self._get("/search", {"q": q}, cache_ttl=3600)
        return [{"symbol": x["symbol"], "name": x.get("description", ""), "type": x.get("type", "")}
                for x in (d or {}).get("result", []) if x.get("symbol") and "." not in x["symbol"]]


    async def earnings(self, symbol: str) -> list[dict]:
        """Últimos trimestres: lucro por ação real vs estimado (gratuito)."""
        d = await self._get("/stock/earnings", {"symbol": symbol}, cache_ttl=43200)
        return d if isinstance(d, list) else []

    async def earnings_calendar(self, start: date, end: date) -> list[dict]:
        """Calendário de resultados (gratuito): data, hora, lucro por ação e receita estimados e, depois, os reais."""
        d = await self._get("/calendar/earnings", {"from": start.isoformat(), "to": end.isoformat()}, cache_ttl=10800)
        return (d or {}).get("earningsCalendar") or [] if isinstance(d, dict) else []

    async def metrics(self, symbol: str) -> dict:
        d = await self._get("/stock/metric", {"symbol": symbol, "metric": "all"}, cache_ttl=3600)
        return (d or {}).get("metric") or {}

    async def recommendations(self, symbol: str) -> dict | None:
        d = await self._get("/stock/recommendation", {"symbol": symbol}, cache_ttl=3600)
        return d[0] if isinstance(d, list) and d else None
