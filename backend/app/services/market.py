"""Horários de mercado e classificação da atualidade dos preços."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# Feriados NYSE (bolsa fechada). Atualizar anualmente.
NYSE_HOLIDAYS = {
    date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18), date(2025, 5, 26),
    date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
    date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
    date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}
OPEN_T, CLOSE_T = time(9, 30), time(16, 0)
# dias em que a bolsa americana fecha às 13:00 de Nova Iorque
EARLY_CLOSE = {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24), date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}


def to_ny(dt_utc: datetime) -> datetime:
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(NY)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def is_us_market_open(now_utc: datetime) -> bool:
    ny = to_ny(now_utc)
    return is_trading_day(ny.date()) and OPEN_T <= ny.time() < (time(13, 0) if ny.date() in EARLY_CLOSE else CLOSE_T)


def last_session_date(now_utc: datetime) -> date:
    """Data da sessão mais recente já iniciada (hoje se aberta/fechada após abertura)."""
    ny = to_ny(now_utc)
    d = ny.date()
    if is_trading_day(d) and ny.time() >= OPEN_T:
        return d
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def add_sessions(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if is_trading_day(d):
            n -= 1
    return d


def session_close_utc(d: date) -> datetime:
    return datetime.combine(d, CLOSE_T, tzinfo=NY).astimezone(timezone.utc).replace(tzinfo=None)


def session_open_utc(d: date) -> datetime:
    return datetime.combine(d, OPEN_T, tzinfo=NY).astimezone(timezone.utc).replace(tzinfo=None)


def price_status(asset_type: str, provider_ts: datetime | None, now_utc: datetime) -> str:
    """realtime | delayed | last_close | stale | none"""
    if provider_ts is None:
        return "none"
    age = (now_utc - provider_ts).total_seconds()
    if asset_type == "crypto":
        return "realtime" if age <= 180 else "delayed" if age <= 1800 else "stale"
    if is_us_market_open(now_utc):
        return "realtime" if age <= 180 else "delayed" if age <= 1200 else "stale"
    # mercado fechado: o preço é válido se for da última sessão
    last = last_session_date(now_utc)
    return "last_close" if to_ny(provider_ts).date() >= last else "stale"


def market_label(asset_type: str, now_utc: datetime) -> str:
    if asset_type == "crypto":
        return "24/7"
    return "aberto" if is_us_market_open(now_utc) else "fechado"
