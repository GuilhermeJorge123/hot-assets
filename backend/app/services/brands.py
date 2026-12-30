"""Identidade de cada ativo como aparece no mercado: nome oficial, símbolo (ticker), bolsa, classe de ações e logótipo.

- Nome e bolsa: Yahoo Finance (gráfico, sem chave), ex.: 'JPMorgan Chase & Co.' na 'NYSE'.
- Logótipos: Financial Modeling Prep e Finnhub (ações), CoinCap e CoinGecko (cripto). Guardados no disco do Mac,
  para não estarem sempre a ser pedidos à internet. Se não houver logótipo, a app mostra as iniciais.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import select

from ..config import BASE_DIR
from ..db import session_scope
from ..models import Asset
from .prices import get_state, set_state
from .textfix import fix_case, nice_name

log = logging.getLogger(__name__)
LOGO_DIR = BASE_DIR / "data" / "logos"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{s}"
UA = {"User-Agent": "Mozilla/5.0"}
RETRY_NONE = 7 * 86400  # sem logótipo: volta a tentar passados 7 dias

# nomes como as pessoas os conhecem no mercado (quando o nome oficial limpo não chega)
NAMES = {
    "AMZN": "Amazon", "GOOGL": "Alphabet (Google)", "GOOG": "Alphabet (Google)", "META": "Meta", "BRK-B": "Berkshire Hathaway",
    "BRK-A": "Berkshire Hathaway", "TSM": "TSMC", "BABA": "Alibaba", "V": "Visa", "MA": "Mastercard", "KO": "Coca-Cola",
    "PEP": "PepsiCo", "MCD": "McDonald's", "HD": "Home Depot", "PG": "Procter & Gamble", "JNJ": "Johnson & Johnson",
    "UNH": "UnitedHealth", "LLY": "Eli Lilly", "XOM": "ExxonMobil", "CVX": "Chevron", "WMT": "Walmart", "COST": "Costco",
    "AMD": "AMD", "IBM": "IBM", "ASML": "ASML", "SAP": "SAP", "NVO": "Novo Nordisk", "PLTR": "Palantir", "CRM": "Salesforce",
    "ORCL": "Oracle", "AVGO": "Broadcom", "NFLX": "Netflix", "DIS": "Disney", "BKNG": "Booking", "GS": "Goldman Sachs",
    "MS": "Morgan Stanley", "BAC": "Bank of America", "WFC": "Wells Fargo", "C": "Citigroup", "MU": "Micron",
    "INTC": "Intel", "QCOM": "Qualcomm", "TXN": "Texas Instruments", "ADBE": "Adobe", "PYPL": "PayPal", "UBER": "Uber",
    "ABNB": "Airbnb", "SHOP": "Shopify", "COIN": "Coinbase", "HOOD": "Robinhood", "SQ": "Block", "XYZ": "Block",
    "SPOT": "Spotify", "NKE": "Nike", "SBUX": "Starbucks", "T": "AT&T", "VZ": "Verizon", "TMUS": "T-Mobile US",
    "CSCO": "Cisco", "ACN": "Accenture", "BA": "Boeing", "CAT": "Caterpillar", "GE": "GE Aerospace", "F": "Ford",
    "GM": "General Motors", "RACE": "Ferrari", "TM": "Toyota", "SONY": "Sony", "SMCI": "Supermicro", "ARM": "Arm",
    "MSTR": "Strategy", "SPY": "S&P 500 (ETF SPDR)", "CRWV": "CoreWeave", "PATH": "UiPath",
}
EXCHANGES = {"NasdaqGS": "Nasdaq", "NasdaqGM": "Nasdaq", "NasdaqCM": "Nasdaq", "NYSE": "NYSE", "NYSEArca": "NYSE Arca",
             "NYSE American": "NYSE American", "XETRA": "Xetra", "Frankfurt": "Frankfurt", "Stuttgart": "Estugarda",
             "Paris": "Euronext Paris", "Amsterdam": "Euronext Amesterdão", "Lisbon": "Euronext Lisboa", "Milan": "Milão",
             "OTC Markets OTCPK": "OTC", "Other OTC": "OTC", "CCC": "Cripto"}
EU_VENUE = {".DE": "Xetra", ".F": "Frankfurt", ".SG": "Estugarda", ".MU": "Munique", ".PA": "Euronext Paris",
            ".AS": "Euronext Amesterdão", ".LS": "Euronext Lisboa", ".MI": "Milão", ".MC": "Madrid", ".BR": "Bruxelas"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def share_class(raw: str | None) -> str | None:
    m = re.search(r"(?:\bCl(?:ass)?\.?\s*|-\s*|\bSeries\s+)([A-C])\b\.?\s*(?:Common|Shares|Stock|Ordinary)?\s*$", raw or "", re.I) or \
        re.search(r"\bClass\s+([A-C])\b", raw or "", re.I)
    return m.group(1).upper() if m else None


def display_name(symbol: str, official: str | None, fallback: str | None) -> str:
    if symbol in NAMES:
        return NAMES[symbol]
    n = nice_name(fix_case(official or fallback or symbol))
    n = re.sub(r"\s+\((?:The)\)$", "", n)
    return re.sub(r"^The\s+", "", n) if len(n) > 12 else n


def market_ticker(symbol: str) -> str:
    """Como o mercado escreve o símbolo: 'BRK-B' -> 'BRK.B'."""
    return re.sub(r"^([A-Z]{1,5})-([A-C])$", r"\1.\2", symbol)


def venue_of(symbol: str) -> str | None:
    for suf, v in EU_VENUE.items():
        if symbol.endswith(suf):
            return v
    return None


# ---------- nome oficial e bolsa ----------
async def fetch_identity(symbol: str, client: httpx.AsyncClient | None = None) -> dict | None:
    own = client is None
    c = client or httpx.AsyncClient(timeout=15, headers=UA)
    try:
        r = await c.get(CHART.format(s=symbol), params={"range": "1d", "interval": "1d"})
        if r.status_code != 200:
            return None
        res = ((r.json().get("chart") or {}).get("result") or [])
        if not res:
            return None
        m = res[0].get("meta") or {}
        ex = m.get("fullExchangeName") or m.get("exchangeName") or ""
        return {"official": m.get("longName") or m.get("shortName"), "exchange": EXCHANGES.get(ex, ex) or None,
                "price": m.get("regularMarketPrice"), "currency": m.get("currency")}
    except Exception as e:  # noqa: BLE001
        log.info("identidade %s: %s", symbol, e)
        return None
    finally:
        if own:
            await c.aclose()


async def refresh(limit: int = 60) -> dict:
    """Vai buscando o nome oficial e a bolsa das ações (as que ainda não têm, ou com mais de 30 dias)."""
    old = (_now() - timedelta(days=30)).isoformat()
    with session_scope() as s:
        todo = [a.symbol for a in s.scalars(select(Asset).where(Asset.asset_type.in_(("stock", "etf")), Asset.is_demo.is_(False))).all()
                if "." not in a.symbol and (get_state(s, f"brand:{a.symbol}") or {}).get("at", "") < old][:limit]
    done = 0
    async with httpx.AsyncClient(timeout=15, headers=UA) as c:
        for sym in todo:
            d = await fetch_identity(sym, c)
            with session_scope() as s:
                set_state(s, f"brand:{sym}", {"at": _now().isoformat(), **(d or {})})
                a = s.scalar(select(Asset).where(Asset.symbol == sym))
                if d and d.get("official") and a:
                    a.name = d["official"]  # nome com as maiúsculas certas (usado em toda a app)
            done += bool(d)
    _CACHE.clear()
    return {"checked": len(todo), "found": done}


# ---------- mapa para o ecrã ----------
_CACHE: dict = {}


def brand_map(s, max_age_s: int = 600) -> dict:
    if _CACHE.get("at", 0) > time.time() - max_age_s:
        return _CACHE["data"]
    from .eulistings import listing_map

    states = {k[6:]: v for k, v in s.execute(select_states("brand:")).all() if v}
    parents = {v["eu"]: us for us, v in listing_map(s).items() if v.get("eu")}
    out = {}
    for a in s.scalars(select(Asset).where(Asset.is_demo.is_(False))).all():
        sym = a.symbol
        if a.asset_type == "crypto":
            out[sym] = {"t": sym, "n": a.name or sym, "x": "Cripto", "k": "crypto"}
            continue
        base = parents.get(sym) or sym
        st = states.get(base) or {}
        raw = st.get("official") or (s.scalar(select(Asset.name).where(Asset.symbol == base)) if base != sym else a.name)
        cls = share_class(a.name) or share_class(st.get("official"))
        if base in ("GOOGL", "BRK-A"):
            cls = "A"
        elif base in ("GOOG",):
            cls = "C"
        elif base == "BRK-B":
            cls = "B"
        venue = venue_of(sym)
        out[sym] = {"t": market_ticker(base), "n": display_name(base, raw, a.name), "x": venue or st.get("exchange"),
                    "k": "etf" if a.asset_type == "etf" else "stock", **({"c": cls} if cls else {}),
                    **({"l": sym.split(".")[0], "p": base} if venue else {})}
    # a classe só interessa quando a mesma empresa tem mais de uma na bolsa (GOOGL/GOOG, BRK.A/BRK.B)
    names: dict[str, set] = {}
    for v in out.values():
        if v.get("k") == "stock":
            names.setdefault(v["n"], set()).add(v["t"])
    for v in out.values():
        if v.get("c") and len(names.get(v["n"], ())) < 2:
            v.pop("c")
    _CACHE.update(at=time.time(), data=out)
    return out


def select_states(prefix: str):
    from ..models import AppState

    return select(AppState.key, AppState.value).where(AppState.key.like(f"{prefix}%"))


# ---------- logótipos ----------
def _logo_sources(symbol: str, kind: str) -> list[str]:
    if kind == "crypto":
        return [f"https://assets.coincap.io/assets/icons/{symbol.lower()}@2x.png"]
    t = symbol.replace("-", ".") if re.match(r"^[A-Z]+-[A-C]$", symbol) else symbol
    return [f"https://financialmodelingprep.com/image-stock/{t}.png",
            f"https://static2.finnhub.io/file/publicdatany/finnhubimage/stock_logo/{symbol}.png"]


async def _coingecko_logo(c: httpx.AsyncClient, symbol: str) -> str | None:
    from ..providers.coingecko import IDS

    try:
        if symbol in IDS:
            r = await c.get(f"https://api.coingecko.com/api/v3/coins/{IDS[symbol]}",
                            params={"localization": "false", "tickers": "false", "market_data": "false", "community_data": "false", "developer_data": "false"})
            return ((r.json().get("image") or {}).get("large")) if r.status_code == 200 else None
        r = await c.get("https://api.coingecko.com/api/v3/search", params={"query": symbol})
        coins = [x for x in (r.json().get("coins") or []) if (x.get("symbol") or "").upper() == symbol] if r.status_code == 200 else []
        coins.sort(key=lambda x: x.get("market_cap_rank") or 10**9)
        return coins[0].get("large") if coins else None
    except Exception:  # noqa: BLE001
        return None


def _is_image(r: httpx.Response) -> bool:
    ct = r.headers.get("content-type", "")
    return r.status_code == 200 and ct.startswith("image/") and 200 < len(r.content) < 600_000


def logo_path(symbol: str) -> Path | None:
    p = LOGO_DIR / f"{symbol}.img"
    return p if p.exists() else None


# vistos um a um: a fonte dá uma imagem que não é o logótipo (uma bandeira, uma fotografia, um cartaz) ou o de outra marca
LOGO_ERRADO = {"HNGE", "TSEM", "IBN"}
LOGO_DE = {"XLE": "XLK", "XLF": "XLK"}


async def logo(symbol: str, kind: str) -> tuple[bytes, str] | None:
    """Logótipo (bytes, tipo) do disco; se ainda não houver, vai buscar e guarda. None se não existir."""
    if symbol in LOGO_ERRADO:
        return None  # mostram-se as iniciais
    symbol = LOGO_DE.get(symbol, symbol)
    LOGO_DIR.mkdir(parents=True, exist_ok=True)
    img, none = LOGO_DIR / f"{symbol}.img", LOGO_DIR / f"{symbol}.none"
    if img.exists():
        data = img.read_bytes()
        return data, ("image/svg+xml" if data.lstrip()[:4] in (b"<svg", b"<?xm") else "image/png")
    if none.exists() and time.time() - none.stat().st_mtime < RETRY_NONE:
        return None
    async with httpx.AsyncClient(timeout=12, headers=UA, follow_redirects=True) as c:
        urls = _logo_sources(symbol, kind)
        for i, u in enumerate(urls + [None]):
            if u is None:
                if kind != "crypto":
                    break
                u = await _coingecko_logo(c, symbol)
                if not u:
                    break
            try:
                r = await c.get(u)
            except Exception:  # noqa: BLE001
                continue
            if _is_image(r) and "svg" not in r.headers.get("content-type", ""):
                img.write_bytes(r.content)
                none.unlink(missing_ok=True)
                return r.content, r.headers["content-type"].split(";")[0]
    none.write_text(_now().isoformat())
    return None


def say(symbol: str, s=None) -> str:
    """Como escrever o ativo numa frase: 'NVIDIA (NVDA)', 'Bitcoin (BTC)'; uma cotação europeia diz o nome da empresa."""
    if s is None:
        with session_scope() as s2:
            return say(symbol, s2)
    b = brand_map(s).get(symbol)
    if not b:
        return symbol
    if b["n"].upper().replace(" ", "") == b["t"].replace(".", ""):
        return b["t"]
    return f"{b['n']} ({b['t']})"
