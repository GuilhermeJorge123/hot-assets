"""Horário de cada bolsa e o seu estado agora (aberta/fechada), em hora de Lisboa.

Feriados: os dos EUA (NYSE) são considerados; nas bolsas europeias consideram-se só os fins de semana e
os feriados comuns (1 jan, Sexta-Feira Santa e Segunda de Páscoa, 1 mai, 24-26 dez, 31 dez).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")

# sufixo do símbolo → (nome, fuso, abertura, fecho)
EXCHANGES: dict[str, tuple[str, str, time, time]] = {
    "US": ("Bolsa dos EUA", "America/New_York", time(9, 30), time(16, 0)),
    "DE": ("Xetra", "Europe/Berlin", time(9, 0), time(17, 30)),
    "F": ("Bolsa de Frankfurt", "Europe/Berlin", time(8, 0), time(22, 0)),
    "TG": ("Tradegate", "Europe/Berlin", time(8, 0), time(22, 0)),
    "SG": ("Bolsa de Estugarda", "Europe/Berlin", time(8, 0), time(22, 0)),
    "MU": ("Bolsa de Munique", "Europe/Berlin", time(8, 0), time(22, 0)),
    "BE": ("Bolsa de Berlim", "Europe/Berlin", time(8, 0), time(22, 0)),
    "DU": ("Bolsa de Düsseldorf", "Europe/Berlin", time(8, 0), time(22, 0)),
    "HM": ("Bolsa de Hamburgo", "Europe/Berlin", time(8, 0), time(22, 0)),
    "HA": ("Bolsa de Hanôver", "Europe/Berlin", time(8, 0), time(22, 0)),
    "PA": ("Euronext Paris", "Europe/Paris", time(9, 0), time(17, 30)),
    "AS": ("Euronext Amesterdão", "Europe/Amsterdam", time(9, 0), time(17, 30)),
    "BR": ("Euronext Bruxelas", "Europe/Brussels", time(9, 0), time(17, 30)),
    "LS": ("Euronext Lisboa", "Europe/Lisbon", time(8, 0), time(16, 30)),
    "MI": ("Borsa Italiana", "Europe/Rome", time(9, 0), time(17, 30)),
    "MC": ("Bolsa de Madrid", "Europe/Madrid", time(9, 0), time(17, 30)),
    "LSX": ("Lang & Schwarz", "Europe/Berlin", time(7, 30), time(23, 0)),
}


def exchange_code(symbol: str, asset_type: str = "stock") -> str | None:
    if asset_type == "crypto":
        return None
    if "." in symbol:
        suf = symbol.rsplit(".", 1)[1].upper()
        return suf if suf in EXCHANGES else None
    return "US"


def _eu_holiday(d: date) -> bool:
    if (d.month, d.day) in {(1, 1), (5, 1), (12, 24), (12, 25), (12, 26), (12, 31)}:
        return True
    # Páscoa (algoritmo de Meeus/Jones/Butcher)
    y = d.year
    a, b, c = y % 19, y // 100, y % 100
    dd, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - dd - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    day = ((h + l_ - 7 * m + 114) % 31) + 1
    easter = date(y, month, day)
    return d in (easter - timedelta(days=2), easter + timedelta(days=1))


def _trading_day(code: str, d: date) -> bool:
    if d.weekday() >= 5:
        return False
    if code == "US":
        from .market import is_trading_day

        return is_trading_day(d)
    return not _eu_holiday(d)


def state(code: str | None, now: datetime | None = None) -> dict | None:
    """{'exchange', 'open', 'text'} com as horas em hora de Lisboa. None para cripto (24/7)."""
    if code is None:
        return None
    name, tz, op, cl = EXCHANGES[code]
    z = ZoneInfo(tz)
    now = (now or datetime.now(timezone.utc)).astimezone(z)
    today = now.date()
    open_dt = datetime.combine(today, op, z)
    close_dt = datetime.combine(today, cl, z)
    hm = lambda dt: dt.astimezone(LISBON).strftime("%H:%M")  # noqa: E731
    if _trading_day(code, today) and open_dt <= now < close_dt:
        return {"exchange": name, "open": True, "text": f"{name} aberta até às {hm(close_dt)}"}
    nxt = today if (_trading_day(code, today) and now < open_dt) else today + timedelta(days=1)
    while not _trading_day(code, nxt):
        nxt += timedelta(days=1)
    nxt_open = datetime.combine(nxt, op, z)
    days = (nxt_open.astimezone(LISBON).date() - now.astimezone(LISBON).date()).days
    when = "hoje" if days == 0 else "amanhã" if days == 1 else ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"][nxt.weekday()]
    return {"exchange": name, "open": False, "text": f"{name} fechada · abre {when} às {hm(nxt_open)}"}


def is_open(code: str | None, now: datetime | None = None) -> bool:
    s = state(code, now)
    return True if s is None else s["open"]
