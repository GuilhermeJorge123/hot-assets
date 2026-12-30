"""Posições nos futuros de cripto (Binance, com a OKX como reserva): taxa de financiamento, contratos abertos e
proporção de contas compradas/vendidas. Gratuito, sem chave. Guardado 1 h por moeda.

Lê o "posicionamento da multidão": quando quase todos apostam na subida e pagam caro por isso, as quedas
bruscas são mais prováveis; quando há dinheiro novo a entrar a favor do movimento, ele tende a confirmar-se.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx

from ..db import session_scope
from ..providers.base import record_status
from .prices import get_state, set_state

log = logging.getLogger(__name__)
BINANCE = "https://fapi.binance.com"


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _binance(c: httpx.AsyncClient, sym: str) -> dict:
    p = f"{sym}USDT"
    r = await c.get(f"{BINANCE}/fapi/v1/fundingRate", params={"symbol": p, "limit": 9})
    if r.status_code == 400 or not r.json():  # moedas de preço muito baixo negoceiam em lotes de 1000 (ex.: 1000PEPEUSDT)
        p = f"1000{sym}USDT"
        r = await c.get(f"{BINANCE}/fapi/v1/fundingRate", params={"symbol": p, "limit": 9})
    fr = r.raise_for_status().json()
    oi = (await c.get(f"{BINANCE}/futures/data/openInterestHist", params={"symbol": p, "period": "1d", "limit": 8})).raise_for_status().json()
    ls = (await c.get(f"{BINANCE}/futures/data/globalLongShortAccountRatio", params={"symbol": p, "period": "1d", "limit": 1})).raise_for_status().json()
    if not fr:
        return {"available": False}
    rates = [float(x["fundingRate"]) for x in fr]
    out = {"available": True, "source": "Binance", "funding": rates[-1], "funding_3d": sum(rates) / len(rates)}
    if len(oi) >= 2:
        q0, q1 = float(oi[0]["sumOpenInterest"]), float(oi[-1]["sumOpenInterest"])
        v0, v1 = float(oi[0]["sumOpenInterestValue"]), float(oi[-1]["sumOpenInterestValue"])
        out["oi_chg"] = (q1 / q0 - 1) * 100 if q0 else None
        out["price_chg"] = ((v1 / q1) / (v0 / q0) - 1) * 100 if q0 and q1 else None  # preço médio implícito
    if ls:
        out["long_short"] = float(ls[-1]["longShortRatio"])
        out["long_pct"] = float(ls[-1]["longAccount"]) * 100
    return out


async def _okx(c: httpx.AsyncClient, sym: str) -> dict:
    r = (await c.get("https://www.okx.com/api/v5/public/funding-rate", params={"instId": f"{sym}-USDT-SWAP"})).raise_for_status().json()
    d = (r.get("data") or [{}])[0]
    if not d.get("fundingRate"):
        return {"available": False}
    f = float(d["fundingRate"])
    return {"available": True, "source": "OKX", "funding": f, "funding_3d": f}


async def get(symbol: str) -> dict:
    sym = symbol.upper()
    key = f"deriv:{sym}"
    with session_scope() as s:
        cached = get_state(s, key)
    if cached.get("at", "") > (_now() - timedelta(hours=1)).isoformat():
        return cached.get("data") or {"available": False}
    data: dict = {"available": False}
    async with httpx.AsyncClient(timeout=12, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        for name, fn in (("binance", _binance), ("okx", _okx)):
            try:
                data = await fn(c, sym)
                record_status(name, True)
                if data.get("available"):
                    break
            except Exception as e:  # noqa: BLE001  (moeda sem futuros dá 400: não é falha da fonte)
                log.info("%s %s: %s", name, sym, e)
                if "400" not in str(e):
                    record_status(name, False, str(e))
    with session_scope() as s:
        set_state(s, key, {"at": _now().isoformat(), "data": data})
    return data


async def ping_reserve() -> None:
    """A OKX só é usada quando a Binance falha; sem pedidos, o estado ficava preso num erro antigo.
    Um pedido leve (no máximo 1 vez a cada 12 h) mantém o estado verdadeiro."""
    with session_scope() as s:
        last = get_state(s, "okx_ping")
    if last.get("at", "") > (_now() - timedelta(hours=12)).isoformat():
        return
    try:
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
            await _okx(c, "BTC")
        record_status("okx", True)
    except Exception as e:  # noqa: BLE001
        record_status("okx", False, str(e))
    with session_scope() as s:
        set_state(s, "okx_ping", {"at": _now().isoformat()})
