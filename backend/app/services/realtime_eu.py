"""Preço em tempo real, em euros, das cotações europeias que estão na carteira de alguém (Lang & Schwarz).

O Yahoo dá as bolsas alemãs com ~15 minutos de atraso; para a carteira isso não chega. Para cada cotação europeia
em carteira (ex.: NVD.DE) procura-se o mesmo título na Lang & Schwarz (por ISIN americano e preço próximo) e o preço
é atualizado a cada 20 segundos enquanto essa bolsa está aberta (7:30–23:00, hora alemã, dias úteis).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

from sqlalchemy import select

from ..db import session_scope
from ..models import Asset, Quote, Transaction, utcnow
from ..providers.base import ProviderError
from . import markets, registry
from .eulistings import _norm, is_eu_listing, parent_of
from .live import hub
from .prices import get_asset, get_state, set_state, store_quote

log = logging.getLogger(__name__)
KEY = "lstc_ids"


def held_eu_symbols(s) -> list[str]:
    rows = s.scalars(select(Asset).join(Transaction, Transaction.asset_id == Asset.id).distinct())
    return [a.symbol for a in rows if is_eu_listing(a)]


async def resolve(symbol: str) -> int | None:
    """Id do título na Lang & Schwarz (guardado; revisto se falhar)."""
    with session_scope() as s:
        cached = (get_state(s, KEY) or {}).get(symbol)
        if cached and cached.get("id"):
            return cached["id"]
        a = get_asset(s, symbol)
        parent = parent_of(s, symbol)
        pa = get_asset(s, parent) if parent else None
        name = (pa.name if pa else None) or (a.name if a else symbol)
        ref = s.get(Quote, a.id).price if a and s.get(Quote, a.id) else None
    words = _norm(name).split()
    query = " ".join(words[:2]) if words else symbol
    try:
        cands = await registry.lstc().search(query)
    except ProviderError as e:
        log.info("Lang & Schwarz, pesquisa de %s: %s", symbol, e)
        return None
    if parent:
        cands = [c for c in cands if (c.get("isin") or "").startswith("US")] or cands
    chosen = None
    for c in cands[:4]:
        if ref is None:
            chosen = c
            break
        try:
            q = await registry.lstc().quote(c["instrumentId"], datetime.now(timezone.utc))
        except ProviderError:
            continue
        if q and abs(q["price"] / ref - 1) < 0.06:  # o mesmo título tem de ter um preço muito próximo
            chosen = c
            break
    with session_scope() as s:
        m = get_state(s, KEY) or {}
        m[symbol] = {"id": chosen["instrumentId"] if chosen else None, "isin": chosen.get("isin") if chosen else None,
                     "at": utcnow().isoformat()}
        set_state(s, KEY, m)
    return chosen["instrumentId"] if chosen else None


async def _prev_close(iid: int) -> float | None:
    key = f"lstc_prev:{iid}"
    today = date.today().isoformat()
    with session_scope() as s:
        c = get_state(s, key)
    if c and c.get("day") == today:
        return c.get("value")
    v = await registry.lstc().prev_close(iid)
    with session_scope() as s:
        set_state(s, key, {"day": today, "value": v})
    return v


async def refresh_held() -> dict:
    """Atualiza em tempo real as cotações europeias em carteira, se a Lang & Schwarz estiver aberta."""
    if not markets.is_open("LSX"):
        return {"skipped": "Lang & Schwarz fechada"}
    with session_scope() as s:
        syms = held_eu_symbols(s)
    ok = 0
    for sym in syms:
        iid = await resolve(sym)
        if not iid:
            continue
        try:
            q = await registry.lstc().quote(iid, datetime.now(timezone.utc))
        except ProviderError as e:
            log.info("Lang & Schwarz %s: %s", sym, e)
            continue
        if not q:
            continue
        q["prev_close"] = await _prev_close(iid)
        with session_scope() as s:
            a = get_asset(s, sym)
            row = store_quote(s, a, q)
            hub.publish(a.symbol, a.asset_type, a.currency, row.price, row.provider_ts, row.prev_close, row.source)
        ok += 1
    return {"updated": ok, "held": len(syms)}
