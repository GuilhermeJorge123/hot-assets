"""Taxas de câmbio (BCE via Frankfurter), guardadas localmente. Pivot: USD."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import session_scope
from ..models import FxRate
from ..providers.base import ProviderError
from . import registry

log = logging.getLogger("fx")
SUPPORTED = ("USD", "EUR", "GBP", "CHF")


class FxUnavailable(Exception):
    pass


def _usd_to(s: Session, cur: str, day: date) -> float:
    if cur == "USD":
        return 1.0
    row = s.scalar(select(FxRate).where(FxRate.base == "USD", FxRate.quote == cur, FxRate.day <= day)
                   .order_by(FxRate.day.desc()).limit(1))
    if row is None:  # antes do início do histórico: usar a primeira taxa conhecida
        row = s.scalar(select(FxRate).where(FxRate.base == "USD", FxRate.quote == cur).order_by(FxRate.day).limit(1))
    if row is None:
        raise FxUnavailable(f"sem taxa USD/{cur}")
    return row.rate


def rate(s: Session, from_cur: str, to_cur: str, day: date | None = None) -> float:
    """Quantas unidades de `to_cur` vale 1 unidade de `from_cur` no dia indicado."""
    from_cur, to_cur = from_cur.upper(), to_cur.upper()
    if from_cur == to_cur:
        return 1.0
    if from_cur == "USDT":
        from_cur = "USD"
    day = day or date.today()
    return _usd_to(s, to_cur, day) / _usd_to(s, from_cur, day)


async def refresh_fx(years: int = 4) -> int:
    n = 0
    for cur in SUPPORTED:
        if cur == "USD":
            continue
        with session_scope() as s:
            last = s.scalar(select(FxRate.day).where(FxRate.base == "USD", FxRate.quote == cur).order_by(FxRate.day.desc()).limit(1))
        start = (last + timedelta(days=1)) if last else date.today() - timedelta(days=365 * years)
        if last and last >= date.today() - timedelta(days=0):
            continue
        try:
            series = await registry.fx().series("USD", cur, start)
        except ProviderError as e:
            log.warning("câmbio %s: %s", cur, e)
            continue
        with session_scope() as s:
            for d, r in series.items():
                if not s.scalar(select(FxRate.id).where(FxRate.day == d, FxRate.base == "USD", FxRate.quote == cur)):
                    s.add(FxRate(day=d, base="USD", quote=cur, rate=r))
                    n += 1
    return n
