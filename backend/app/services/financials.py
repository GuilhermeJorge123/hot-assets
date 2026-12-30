"""Contas de vários anos (Yahoo Finance, gratuito): receita, lucro, cash flow livre, margens, dívida e lucro por ação,
por ano (4 anos) e por trimestre (5 trimestres), mais 5 anos de preços mensais para comparar o P/E com a história.
Guardado 24 h por empresa. Só ações.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx

from ..db import session_scope
from ..providers.base import record_status
from .prices import get_state, set_state

log = logging.getLogger(__name__)
TS = "https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{s}"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{s}"
ANNUAL = ["TotalRevenue", "NetIncome", "FreeCashFlow", "GrossProfit", "OperatingIncome", "DilutedEPS", "TotalDebt",
          "StockholdersEquity", "EBITDA", "InterestExpense", "DilutedAverageShares", "CashAndCashEquivalents"]
QUARTER = ["TotalRevenue", "NetIncome", "DilutedEPS", "FreeCashFlow", "GrossProfit", "OperatingIncome",
           "OperatingCashFlow", "CapitalExpenditure"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _series(result: list, prefix: str, names: list[str]) -> dict:
    by = {}
    for r in result:
        k = (r.get("meta") or {}).get("type", [""])[0]
        if not k.startswith(prefix):
            continue
        name = k[len(prefix):]
        if name in names:
            by[name] = {x["asOfDate"]: x["reportedValue"]["raw"] for x in (r.get(k) or []) if x and x.get("reportedValue")}
    dates = sorted({d for v in by.values() for d in v})
    return {"dates": dates, **{n: [by.get(n, {}).get(d) for d in dates] for n in names}}


async def fetch(symbol: str) -> dict:
    types = ",".join([f"annual{x}" for x in ANNUAL] + [f"quarterly{x}" for x in QUARTER])
    now = int(_now().timestamp())
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0"}) as c:
        r = await c.get(TS.format(s=symbol), params={"symbol": symbol, "type": types, "period1": now - 6 * 365 * 86400, "period2": now})
        r.raise_for_status()
        res = r.json()["timeseries"]["result"]
        ch = await c.get(CHART.format(s=symbol), params={"range": "5y", "interval": "1mo"})
        monthly = []
        if ch.status_code == 200:
            cr = (ch.json().get("chart") or {}).get("result") or []
            if cr:
                ts, cl = cr[0].get("timestamp") or [], ((cr[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
                monthly = [(datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat(), v) for t, v in zip(ts, cl) if v]
    return {"annual": _series(res, "annual", ANNUAL), "quarterly": _series(res, "quarterly", QUARTER), "monthly": monthly}


async def get(symbol: str, max_age_h: int = 24) -> dict | None:
    if "-" in symbol:
        return None
    key = f"fin:{symbol}"
    with session_scope() as s:
        st = get_state(s, key)
    if st.get("at", "") > (_now() - timedelta(hours=max_age_h)).isoformat():
        return st.get("data")
    try:
        data = await fetch(symbol)
        record_status("yahoo", True)
    except Exception as e:  # noqa: BLE001
        log.info("contas %s: %s", symbol, e)
        return st.get("data")
    with session_scope() as s:
        set_state(s, key, {"at": _now().isoformat(), "data": data})
    return data


def cached(s, symbol: str) -> dict | None:
    return (get_state(s, f"fin:{symbol}") or {}).get("data")
