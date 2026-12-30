"""Calendário de resultados das empresas que a app segue (Finnhub, gratuito).

Guarda, por empresa, as datas dos últimos e dos próximos resultados com o lucro por ação e a receita estimados e reais.
Serve para: o aviso "resultados daqui a poucos dias", a lista de próximos resultados, os resultados recentes no Radar
e a comparação "previsto vs real" do resumo trimestral.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from ..db import session_scope
from ..models import Asset
from . import registry
from .prices import get_state, set_state

log = logging.getLogger(__name__)
KEY = "earnings_cal"
HOUR = {"bmo": "antes da abertura", "amc": "depois do fecho", "dmh": "durante a sessão"}


def _entry(e: dict) -> dict:
    return {"date": e.get("date"), "hour": HOUR.get(e.get("hour") or ""), "quarter": e.get("quarter"), "year": e.get("year"),
            "eps_est": e.get("epsEstimate"), "eps_act": e.get("epsActual"), "rev_est": e.get("revenueEstimate"), "rev_act": e.get("revenueActual")}


async def refresh(back_days: int = 100, ahead_days: int = 45) -> dict:
    fh = registry.finnhub()
    if not fh.configured:
        return {"skipped": "sem chave Finnhub"}
    with session_scope() as s:
        syms = {a.symbol for a in s.scalars(select(Asset).where(Asset.asset_type == "stock", Asset.is_demo.is_(False))).all() if "." not in a.symbol}
    from ..v2.dados import UNIVERSO

    syms |= set(UNIVERSO)
    today = date.today()
    start, end = today - timedelta(days=back_days), today + timedelta(days=ahead_days)
    found: dict[str, dict[str, dict]] = {}
    d = start
    while d <= end:  # janelas de 6 dias (a API corta as respostas em 1500 entradas)
        w_end = min(end, d + timedelta(days=5))
        try:
            for e in await fh.earnings_calendar(d, w_end):
                sym = e.get("symbol")
                if sym in syms and e.get("date"):
                    found.setdefault(sym, {})[e["date"]] = _entry(e)
        except Exception as ex:  # noqa: BLE001
            log.info("calendário de resultados %s: %s", d, ex)
        d = w_end + timedelta(days=1)
    out = {sym: sorted(v.values(), key=lambda x: x["date"]) for sym, v in found.items()}
    with session_scope() as s:
        old = get_state(s, KEY).get("data") or {}
        old.update(out)
        set_state(s, KEY, {"at": datetime.now(timezone.utc).isoformat(), "data": old})
        # a data dos próximos resultados alimenta o aviso de "resultados daqui a poucos dias" (o Yahoo falha muitas vezes)
        for sym, xs in out.items():
            nxt = next((x for x in xs if x["date"] >= today.isoformat()), None)
            if nxt:
                f = get_state(s, f"fund:{sym}")
                if f:
                    f["next_earnings"] = datetime.fromisoformat(nxt["date"]).replace(tzinfo=timezone.utc).timestamp()
                    set_state(s, f"fund:{sym}", f)
    return {"symbols": len(out)}


def _all(s) -> dict:
    return get_state(s, KEY).get("data") or {}


def upcoming(s, days: int = 21, symbols: set[str] | None = None) -> list[dict]:
    today, lim = date.today().isoformat(), (date.today() + timedelta(days=days)).isoformat()
    out = []
    for sym, xs in _all(s).items():
        if symbols is not None and sym not in symbols:
            continue
        nxt = next((x for x in xs if today <= x["date"] <= lim), None)
        if nxt:
            out.append({"symbol": sym, **nxt})
    return sorted(out, key=lambda x: x["date"])


def recent(s, days: int = 10) -> list[dict]:
    today, since = date.today().isoformat(), (date.today() - timedelta(days=days)).isoformat()
    out = []
    for sym, xs in _all(s).items():
        last = next((x for x in reversed(xs) if since <= x["date"] <= today and (x["eps_act"] is not None or x["rev_act"] is not None)), None)
        if last:
            out.append({"symbol": sym, **last})
    return sorted(out, key=lambda x: x["date"], reverse=True)


def last_report(s, sym: str) -> dict | None:
    today = date.today().isoformat()
    return next((x for x in reversed(_all(s).get(sym) or []) if x["date"] <= today and (x["eps_act"] is not None or x["rev_act"] is not None)), None)


def next_report(s, sym: str) -> dict | None:
    today = date.today().isoformat()
    return next((x for x in (_all(s).get(sym) or []) if x["date"] >= today), None)
