"""Contexto de mercado (guardado 1 hora): índice do medo das ações (VIX) e, para as criptomoedas,
o índice de medo/ganância (alternative.me) e o peso do Bitcoin no mercado (CoinGecko)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import httpx

from ..db import session_scope
from ..models import utcnow
from . import registry
from .prices import get_state, set_state

log = logging.getLogger(__name__)
TTL = timedelta(hours=1)
KEY = "macro"


async def _vix() -> dict:
    bars = await registry.yahoo().bars("^VIX", "1day", 30)
    closes = [b["close"] for b in bars if b.get("close")]
    if not closes:
        return {}
    return {"vix": round(closes[-1], 2), "vix_5d": round(closes[-1] - closes[-6], 2) if len(closes) > 5 else None}


async def _crypto() -> dict:
    out = {}
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        try:
            d = (await c.get("https://api.alternative.me/fng/", params={"limit": 2})).json()["data"]
            out["fng"], out["fng_prev"] = int(d[0]["value"]), int(d[1]["value"])
        except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError):
            pass
        try:
            g = (await c.get("https://api.coingecko.com/api/v3/global")).json()["data"]
            out["btc_dominance"] = round(g["market_cap_percentage"]["btc"], 1)
            out["crypto_mcap_24h"] = round(g["market_cap_change_percentage_24h_usd"], 2)
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            pass
    return out


async def get() -> dict:
    with session_scope() as s:
        cached = get_state(s, KEY)
    if cached and utcnow() - datetime.fromisoformat(cached["at"]) < TTL:
        return cached
    data: dict = {}
    for f in (_vix, _crypto):
        try:
            data |= await f()
        except Exception as e:  # noqa: BLE001 — o contexto é opcional
            log.info("contexto de mercado (%s): %s", f.__name__, e)
    if not data:
        return cached or {}
    data["at"] = utcnow().isoformat()
    with session_scope() as s:
        set_state(s, KEY, data)
    return data
