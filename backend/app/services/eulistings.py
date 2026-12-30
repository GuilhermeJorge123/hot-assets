"""Cotação europeia (em euros) das ações americanas, quando existe.

Para cada ação dos EUA procura-se, no Yahoo Finance, a mesma empresa cotada numa bolsa europeia em euros
(Xetra de preferência, depois Tradegate, Frankfurt, Paris, Amesterdão, Milão, Madrid, Lisboa e outras bolsas alemãs).
A correspondência é feita pelo nome oficial completo da empresa, igual ao da cotação americana.
Se não houver (ex.: empresas acabadas de entrar em bolsa nos EUA), a ação fica só em dólares.

O resultado fica em AppState["eu_listings"] = {"NVDA": {"eu": "NVD.DE", "at": iso}, "ANT": {"eu": null, "at": iso}}
e é revisto a cada 7 dias. As cotações europeias têm normalmente 15 minutos de atraso.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta

from ..db import session_scope
from ..models import Asset, utcnow
from ..providers.base import ProviderError
from .prices import ensure_asset, get_asset, get_state, set_state

log = logging.getLogger(__name__)

KEY = "eu_listings"
RECHECK = timedelta(days=7)
# bolsas europeias em euros, por ordem de preferência (código de bolsa do Yahoo)
EU_EXCHANGES = ["GER", "TDG", "FRA", "PAR", "AMS", "MIL", "MCE", "LIS", "BRU", "STU", "MUN", "BER", "DUS", "HAM", "HAN"]
SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
# só contam como "bolsa europeia para comprar em euros" a Xetra e as bolsas principais. As bolsas regionais alemãs
# (Frankfurt .F, Estugarda, Munique, Berlim...) têm cotações quase sem negócio e não estão na Trading 212.
GOOD_SUFFIX = (".DE", ".PA", ".AS", ".MI", ".MC", ".LS", ".BR")


def tradable_eu(symbol: str | None) -> bool:
    return bool(symbol) and symbol.upper().endswith(GOOD_SUFFIX)
_search_client = None


def _client():
    """Cliente Yahoo próprio para a pesquisa, com limite separado: não tira pedidos às cotações."""
    global _search_client
    if _search_client is None:
        from ..providers.base import RateLimiter
        from ..providers.yahoo import YahooProvider

        _search_client = YahooProvider(limiter=RateLimiter(15, 60))
    return _search_client


def is_eu_listing(a: Asset | None) -> bool:
    return bool(a and a.currency == "EUR" and a.asset_type != "crypto" and "." in a.symbol)


def _norm(name: str | None) -> str:
    n = (name or "").lower().replace("&", "and")
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|sa|ag|nv|se|the|class [a-c]|pbc)\b", " ", n)
    return " ".join(n.split())


def listing_map(s) -> dict:
    return get_state(s, KEY) or {}


def eu_symbol(s, symbol: str) -> str | None:
    e = (listing_map(s).get(symbol) or {}).get("eu")
    return e if tradable_eu(e) else None  # bolsas regionais (ex.: Frankfurt .F) não contam


def pick(quotes: list[dict], us_symbol: str, known_name: str | None = None) -> str | None:
    """Escolhe a cotação europeia em euros da mesma empresa (mesmo nome oficial que a cotação americana)."""
    c = candidates(quotes, us_symbol, known_name)
    return c[0] if c else None


def candidates(quotes: list[dict], us_symbol: str, known_name: str | None = None) -> list[str]:
    targets = {_norm(known_name)} if known_name else set()
    us = next((q for q in quotes if (q.get("symbol") or "").upper() == us_symbol.upper()), None)
    if us:
        targets.add(_norm(us.get("longname") or us.get("shortname")))
    targets.discard("")
    if not targets:
        return []
    cands = [q for q in quotes if q.get("quoteType") == "EQUITY" and q.get("exchange") in EU_EXCHANGES
             and (_norm(q.get("longname")) in targets or _norm(q.get("shortname")) in targets)]
    cands.sort(key=lambda q: EU_EXCHANGES.index(q["exchange"]))
    return list(dict.fromkeys(q["symbol"] for q in cands))


async def _search(query: str, region: str | None = "DE") -> list[dict]:
    y = _client()
    params = {"q": query, "quotesCount": 20, "newsCount": 0}
    if region:
        params |= {"region": region, "lang": "de-DE"}  # dá prioridade às bolsas alemãs (Xetra)
    data = await y.get_json(SEARCH_URL, params=params)
    return data.get("quotes", []) if isinstance(data, dict) else []


async def _xetra_ok(symbol: str, targets: set[str]) -> bool:
    """Confirma que o símbolo existe na Xetra, em euros, com o mesmo nome."""
    try:
        data = await _client().get_json(f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}",
                                               params={"interval": "1d", "range": "5d"})
        meta = data["chart"]["result"][0]["meta"]
    except (ProviderError, KeyError, IndexError, TypeError):
        return False
    return meta.get("currency") == "EUR" and _norm(meta.get("longName") or meta.get("shortName")) in targets


async def find(symbol: str, name: str) -> str | None:
    q = re.sub(r"\b(Inc|Corp|Corporation|Ltd|Co|Plc|Holdings)\b\.?,?", "", name or "").strip(" ,.") or symbol
    quotes: list[dict] = []
    found = None
    first = q.split()[0].split(".")[0] if q.split() else symbol
    queries = [(q, "DE")] + ([(first, "DE")] if first.lower() != q.lower() and len(first) >= 4 else []) + [(symbol, "DE"), (q, None)]
    for query, region in queries:
        quotes += await _search(query, region)
        found = pick(quotes, symbol, name)
        if found:
            break
        await asyncio.sleep(0.5)
    if not quotes:  # o Yahoo não devolveu nada (normalmente é limite de pedidos): não guarda "sem cotação europeia"
        raise ProviderError("pesquisa sem resultados")
    if not found:  # último recurso: muitas ações americanas negoceiam na Xetra com o mesmo código
        targets = ({_norm(name)} | {_norm(x.get("longname") or x.get("shortname")) for x in quotes if x.get("symbol") == symbol}) - {""}
        if targets and await _xetra_ok(symbol + ".DE", targets):
            found = symbol + ".DE"
    if found and not found.endswith(".DE"):
        # encontrou noutra bolsa europeia: a Xetra costuma ter o mesmo código-base e mais liquidez
        targets = ({_norm(name)} | {_norm(x.get("longname")) for x in quotes if x.get("symbol") == symbol}) - {""}
        bases = list(dict.fromkeys(c.rsplit(".", 1)[0] for c in candidates(quotes, symbol, name)))
        for base in bases[:3]:
            if await _xetra_ok(base + ".DE", targets):
                found = base + ".DE"
                break
    return found if tradable_eu(found) else None


async def refresh(symbols: list[str], max_new: int = 25) -> int:
    """Procura a cotação europeia das ações indicadas que ainda não foram verificadas (ou há mais de 7 dias)."""
    now = utcnow()
    with session_scope() as s:
        m = listing_map(s)
        todo = []
        for sym in symbols:
            a = get_asset(s, sym)
            if a is None or a.asset_type == "crypto" or is_eu_listing(a) or a.is_demo:
                continue
            e = m.get(sym)
            if e and now - datetime.fromisoformat(e["at"]) < (RECHECK if tradable_eu(e.get("eu")) else timedelta(hours=12)):
                continue  # sem cotação europeia encontrada: volta a tentar ao fim de 12 horas
            todo.append((sym, a.name))
    found = 0
    new_ids: list[int] = []
    for sym, name in todo[:max_new]:
        try:
            eu = await find(sym, name)
        except ProviderError as e:
            log.info("cotação europeia de %s: %s", sym, e)
            continue
        with session_scope() as s:
            if eu:
                a = ensure_asset(s, eu, "stock", name=get_asset(s, sym).name, currency="EUR", provider_symbol=eu)
                a.currency, a.provider_symbol = "EUR", eu
                new_ids.append(a.id)
                found += 1
            m = listing_map(s)
            m[sym] = {"eu": eu, "at": now.isoformat()}
            set_state(s, KEY, m)
        await asyncio.sleep(0.8)  # respeita o Yahoo
    if found:
        from .prices import batch_quotes, ensure_history

        for i in new_ids:  # histórico diário para o gráfico e o mini-gráfico em euros
            try:
                await ensure_history(i, "1day", 120)
            except Exception:  # noqa: BLE001
                pass

        with session_scope() as s:
            eus = [x["eu"] for x in listing_map(s).values() if x.get("eu")]
        await batch_quotes(eus)
    return found


def parent_of(s, symbol: str) -> str | None:
    """Ação americana correspondente a uma cotação europeia (ex.: NVD.DE → NVDA)."""
    for us, v in listing_map(s).items():
        if v.get("eu") == symbol:
            return us
    a = get_asset(s, symbol)
    if not is_eu_listing(a):
        return None
    target = _norm(a.name)
    if not target:
        return None
    from sqlalchemy import select

    for cand in s.scalars(select(Asset).where(Asset.currency == "USD", Asset.asset_type.in_(("stock", "etf")), Asset.is_demo.is_(False))):
        if "." not in cand.symbol and _norm(cand.name) == target:
            return cand.symbol
    return None
