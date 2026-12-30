"""Gestão centralizada de preços.

Um único conjunto de dados normalizado (tabelas `quotes` e `price_bars`) alimenta o dashboard,
os gráficos e os portefólios. Cada cotação recebida atualiza também a barra corrente
(5min / 1h / 1day), pelo que o gráfico fica sempre sincronizado com a cotação principal.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..models import Asset, AppState, PriceBar, Quote, Signal, Transaction, utcnow
from ..providers.base import ProviderError
from . import registry
from .live import hub
from .market import NY, last_session_date, price_status, to_ny

log = logging.getLogger("prices")

from .universe import CRYPTO  # noqa: E402  (29 criptomoedas seguidas)
INTERVAL_SECONDS = {"5min": 300, "1h": 3600}
RANGES = {  # período -> (intervalo, dias)
    "1D": ("5min", 1), "1W": ("1h", 7), "1M": ("1h", 31), "3M": ("1day", 92),
    "6M": ("1day", 183), "1Y": ("1day", 366), "ALL": ("1day", 365 * 30),
}


# ------------------------------------------------------------------ ativos
def get_asset(s: Session, symbol: str) -> Asset | None:
    return s.scalar(select(Asset).where(Asset.symbol == symbol.upper()))


def ensure_asset(s: Session, symbol: str, asset_type: str = "stock", name: str = "", **extra) -> Asset:
    symbol = symbol.upper().strip()
    a = get_asset(s, symbol)
    if a:
        return a
    if asset_type == "crypto" and symbol in CRYPTO:
        name = name or CRYPTO[symbol][0]
        extra.setdefault("provider_symbol", CRYPTO[symbol][1])
    a = Asset(symbol=symbol, asset_type=asset_type, name=name or symbol, currency=extra.pop("currency", "USD"), **extra)
    s.add(a)
    s.flush()
    return a


def ensure_core_assets(s: Session) -> None:
    for sym in CRYPTO:
        a = ensure_asset(s, sym, "crypto")
        if a.asset_type != "crypto" or a.name != CRYPTO[sym][0]:  # corrige registos antigos
            a.asset_type, a.name, a.provider_symbol = "crypto", CRYPTO[sym][0], CRYPTO[sym][1]
    ensure_asset(s, get_settings().benchmark_symbol, "etf", name="SPDR S&P 500 ETF (benchmark)")


def tracked_assets(s: Session) -> list[Asset]:
    """Ativos cujo preço é mantido atualizado: ranking atual, portefólios, benchmark, cripto."""
    cutoff = utcnow() - timedelta(hours=get_settings().signal_ttl_hours * 2)
    ids = set(s.scalars(select(Signal.asset_id).where(Signal.created_at >= cutoff)))
    ids |= set(s.scalars(select(Transaction.asset_id).distinct()))
    ids |= set(s.scalars(select(Asset.id).where(Asset.last_tracked_at >= utcnow() - timedelta(days=2))))
    core = {get_settings().benchmark_symbol, *CRYPTO}
    ids |= set(s.scalars(select(Asset.id).where(Asset.symbol.in_(core))))
    # cotação europeia (em euros) das ações acompanhadas
    eu_map = get_state(s, "eu_listings")
    if eu_map and ids:
        us_syms = set(s.scalars(select(Asset.symbol).where(Asset.id.in_(ids))))
        eus = [v["eu"] for k, v in eu_map.items() if k in us_syms and v.get("eu")]
        if eus:
            ids |= set(s.scalars(select(Asset.id).where(Asset.symbol.in_(eus))))
    if not ids:
        return []
    return list(s.scalars(select(Asset).where(Asset.id.in_(ids), Asset.is_active.is_(True), Asset.is_demo.is_(False))))


# ------------------------------------------------------------------ barras
def _bucket(ts: datetime, interval: str, asset_type: str) -> datetime:
    if interval == "1day":
        d = ts.date() if asset_type == "crypto" else to_ny(ts).date()
        return datetime.combine(d, datetime.min.time())
    sec = INTERVAL_SECONDS[interval]
    base = datetime(1970, 1, 1)
    secs = int((ts - base).total_seconds())
    return base + timedelta(seconds=secs - secs % sec)


def upsert_bars(s: Session, asset: Asset, interval: str, bars: list[dict], source: str) -> int:
    if not bars:
        return 0
    existing = {b.ts: b for b in s.scalars(select(PriceBar).where(
        PriceBar.asset_id == asset.id, PriceBar.interval == interval,
        PriceBar.ts >= bars[0]["ts"], PriceBar.ts <= bars[-1]["ts"]))}
    n = 0
    for b in bars:
        row = existing.get(b["ts"])
        if row is None:
            s.add(PriceBar(asset_id=asset.id, interval=interval, ts=b["ts"], open=b["open"], high=b["high"],
                           low=b["low"], close=b["close"], volume=b.get("volume", 0.0), source=source))
            n += 1
        else:  # dados oficiais do fornecedor substituem barras agregadas ao vivo
            row.open, row.high, row.low, row.close = b["open"], b["high"], b["low"], b["close"]
            row.volume, row.source = b.get("volume", 0.0), source
    return n


def _apply_live_to_bars(s: Session, asset: Asset, price: float, ts: datetime, volume: float | None = None) -> None:
    for interval in ("5min", "1h", "1day"):
        bts = _bucket(ts, interval, asset.asset_type)
        row = s.scalar(select(PriceBar).where(PriceBar.asset_id == asset.id, PriceBar.interval == interval, PriceBar.ts == bts))
        if row is None:
            s.add(PriceBar(asset_id=asset.id, interval=interval, ts=bts, open=price, high=price, low=price,
                           close=price, volume=0.0, source="live"))
        else:
            row.high, row.low, row.close = max(row.high, price), min(row.low, price), price
            if interval == "1day" and volume and row.source == "live":
                row.volume = volume


def store_quote(s: Session, asset: Asset, q: dict, is_demo: bool = False) -> Quote:
    row = s.get(Quote, asset.id) or Quote(asset_id=asset.id)
    # nunca regredir para um preço mais antigo do que o já guardado
    if row.provider_ts and q["provider_ts"] and q["provider_ts"] < row.provider_ts:
        return row
    row.price = q["price"]
    row.prev_close = q.get("prev_close")
    row.change_pct = q.get("change_pct")
    if row.change_pct is None and row.prev_close:
        row.change_pct = (row.price / row.prev_close - 1) * 100
    row.day_high, row.day_low, row.volume = q.get("day_high"), q.get("day_low"), q.get("volume")
    row.provider_ts, row.received_at, row.source, row.is_demo = q["provider_ts"], utcnow(), q["source"], is_demo
    s.add(row)
    _apply_live_to_bars(s, asset, row.price, row.provider_ts, row.volume)
    return row


def set_state(s: Session, key: str, value: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified

    st = s.get(AppState, key) or AppState(key=key)
    st.value, st.updated_at = value, utcnow()
    s.add(st)
    if st in s and s.object_session(st) is s:
        flag_modified(st, "value")  # grava sempre: alterações dentro de listas/dicionários não eram detetadas


def get_state(s: Session, key: str) -> dict:
    st = s.get(AppState, key)
    return dict(st.value) if st else {}


# ------------------------------------------------------------------ recolha
def _is_eu(sym: str, currency: str | None) -> bool:
    return currency == "EUR" and "." in sym  # cotação europeia de uma ação americana (ex.: NVD.DE)


async def fetch_quote(asset: Asset) -> dict | None:
    if _is_eu(asset.symbol, asset.currency):
        return await registry.yahoo().quote(asset.symbol)
    if asset.asset_type == "crypto":
        return await registry.coinbase().quote(asset.provider_symbol or f"{asset.symbol}-USD")
    fh = registry.finnhub()
    if fh.configured:
        try:
            q = await fh.quote(asset.symbol)
            if q:
                return q
        except ProviderError as e:
            log.info("Finnhub %s falhou (%s); a usar Yahoo", asset.symbol, e)
    return await registry.yahoo().quote(asset.symbol)  # gratuito, sem chave


async def refresh_quotes(asset_types: tuple[str, ...] = ("stock", "etf", "crypto")) -> dict:
    with session_scope() as s:
        ensure_core_assets(s)
        tracked = [a for a in tracked_assets(s) if a.asset_type in asset_types]
        assets = [(a.id, a.symbol, a.asset_type, a.provider_symbol) for a in tracked]
        eu_ids = {a.id for a in tracked if _is_eu(a.symbol, a.currency)}
    ok = fail = 0
    sem = asyncio.Semaphore(5)

    async def one(aid, sym, typ, psym):
        nonlocal ok, fail
        async with sem:
            try:
                q = await fetch_quote(Asset(id=aid, symbol=sym, asset_type=typ, provider_symbol=psym))
            except ProviderError as e:
                log.warning("cotação %s falhou: %s", sym, e)
                fail += 1
                return
            if not q:
                return
            with session_scope() as s:
                a = s.get(Asset, aid)
                row = store_quote(s, a, q)
                hub.publish(a.symbol, a.asset_type, a.currency, row.price, row.provider_ts, row.prev_close, row.source)
            ok += 1

    fh_on = registry.finnhub().configured
    stocks = [a for a in assets if a[2] != "crypto" and (not fh_on or a[0] in eu_ids)]
    if stocks:  # sem Finnhub (e sempre para as cotações europeias): cotações em lote no Yahoo
        try:
            got = await registry.yahoo().quotes([a[1] for a in stocks])
        except ProviderError as e:
            log.warning("cotações em lote: %s", e)
            got = {}
        with session_scope() as s:
            for aid, sym, _typ, _p in stocks:
                if sym in got:
                    a = s.get(Asset, aid)
                    row = store_quote(s, a, got[sym])
                    hub.publish(a.symbol, a.asset_type, a.currency, row.price, row.provider_ts, row.prev_close, row.source)
                    ok += 1
        done = {a[0] for a in stocks}
        assets = [a for a in assets if a[0] not in done]
    await asyncio.gather(*(one(*a) for a in assets))
    with session_scope() as s:
        if ok:
            set_state(s, "last_price_update", {"at": utcnow().isoformat(), "ok": ok, "failed": fail})
    return {"ok": ok, "failed": fail, "tracked": len(assets)}


def _history_policy(interval: str) -> timedelta:
    return {"5min": timedelta(minutes=30), "1h": timedelta(hours=3), "1day": timedelta(hours=20)}[interval]


async def ensure_history(asset_id: int, interval: str, days: int, force: bool = False) -> bool:
    """Garante histórico real suficiente. Respeita limites: só pede ao fornecedor se a cache expirou."""
    with session_scope() as s:
        a = s.get(Asset, asset_id)
        if a is None or a.is_demo:
            return False
        key = f"hist:{a.id}:{interval}"
        st = get_state(s, key)
        fetched_days = st.get("days", 0)
        last = datetime.fromisoformat(st["at"]) if st.get("at") else None
        if not force and last and utcnow() - last < _history_policy(interval) and fetched_days >= min(days, 3650):
            return True
        sym, typ, psym = a.symbol, a.asset_type, a.provider_symbol
    want_days = max(days, fetched_days if last else 0)
    try:
        if typ == "crypto":
            limit = {"5min": 3, "1h": 60, "1day": 3000}[interval]
            incremental = bool(last) and fetched_days >= days
            d = min(3, limit) if incremental else min(want_days, limit)
            bars = await registry.coinbase().candles(psym or f"{sym}-USD", interval, d)
            source = "coinbase"
        else:
            incremental = bool(last) and fetched_days >= days
            try:  # Yahoo: gratuito, sem chave nem limite apertado
                bars = await registry.yahoo().bars(sym, interval, 7 if incremental else want_days)
                source = "yahoo"
                if not bars:
                    raise ProviderError("yahoo: sem dados")
            except ProviderError as ye:
                td = registry.twelvedata()
                if not td.configured or "." in sym:  # o plano gratuito da Twelve Data só cobre bolsas dos EUA
                    raise ye
                per_day = {"5min": 79, "1h": 7, "1day": 1}[interval]
                size = min(5000, int(want_days * per_day * (7 / 5)) + 10) if not incremental else min(500, int(5 * per_day) + 10)
                bars = await td.time_series(sym, interval, outputsize=size)
                source = "twelvedata"
    except ProviderError as e:
        log.warning("histórico %s %s falhou: %s", sym, interval, e)
        return False
    with session_scope() as s:
        a = s.get(Asset, asset_id)
        upsert_bars(s, a, interval, bars, source)
        s.flush()
        q = s.get(Quote, asset_id)
        if q is not None and bars and q.provider_ts >= bars[-1]["ts"]:
            _apply_live_to_bars(s, a, q.price, q.provider_ts)  # a barra corrente reflete sempre a última cotação
        set_state(s, f"hist:{asset_id}:{interval}", {"at": utcnow().isoformat(), "days": max(days, fetched_days)})
    return True


def chart_data(s: Session, asset: Asset, range_key: str) -> dict:
    interval, days = RANGES[range_key]
    now = utcnow()
    since = now - timedelta(days=days)
    if range_key == "1D":
        if asset.asset_type == "crypto":
            since = now - timedelta(hours=24)
        else:
            latest = s.scalar(select(func.max(PriceBar.ts)).where(PriceBar.asset_id == asset.id, PriceBar.interval == "5min"))
            if latest:
                since = datetime.combine(to_ny(latest).date(), datetime.min.time(), tzinfo=NY).astimezone(timezone.utc).replace(tzinfo=None)
    rows = s.scalars(select(PriceBar).where(PriceBar.asset_id == asset.id, PriceBar.interval == interval,
                                            PriceBar.ts >= since).order_by(PriceBar.ts)).all()
    q = s.get(Quote, asset.id)
    return {
        "symbol": asset.symbol,
        "range": range_key,
        "interval": interval,
        "bars": [{"t": int((r.ts - datetime(1970, 1, 1)).total_seconds()), "o": r.open, "h": r.high, "l": r.low,
                  "c": r.close, "v": r.volume, "src": r.source} for r in rows],
        "quote": quote_dict(q, asset, now) if q else None,
    }


def _eu_status(ts: datetime | None, now: datetime) -> str:
    """Bolsas europeias via Yahoo: normalmente 15 minutos de atraso."""
    if ts is None:
        return "none"
    age = (now - ts).total_seconds()
    return "delayed" if age <= 1800 else "last_close" if age <= 4 * 86400 else "stale"


def quote_dict(q: Quote | None, asset: Asset, now: datetime | None = None) -> dict | None:
    if q is None:
        return None
    now = now or utcnow()
    return {
        "price": q.price, "prev_close": q.prev_close, "change_pct": q.change_pct, "day_high": q.day_high,
        "day_low": q.day_low, "provider_ts": q.provider_ts, "received_at": q.received_at, "source": q.source,
        "status": "demo" if q.is_demo else ("realtime" if q.source == "lstc" and q.provider_ts and (now - q.provider_ts).total_seconds() <= 180
                                             else _eu_status(q.provider_ts, now) if _is_eu(asset.symbol, asset.currency)
                                             else price_status(asset.asset_type, q.provider_ts, now)),
        "currency": asset.currency, "is_demo": q.is_demo,
    }


def daily_closes(s: Session, asset_id: int, start: date | None = None) -> list[tuple[date, float, float]]:
    """[(data, fecho, volume)] ordenado — barras diárias reais (incluindo a barra corrente ao vivo)."""
    stmt = select(PriceBar.ts, PriceBar.close, PriceBar.volume).where(PriceBar.asset_id == asset_id, PriceBar.interval == "1day")
    if start:
        stmt = stmt.where(PriceBar.ts >= datetime.combine(start, datetime.min.time()))
    return [(r[0].date(), r[1], r[2]) for r in s.execute(stmt.order_by(PriceBar.ts))]


_TECH_CACHE: dict = {}


def tech_cached(s: Session, asset_id: int) -> dict:
    """Análise técnica do ativo, guardada enquanto a última barra não mudar (evita recalcular a cada pedido)."""
    from . import technicals

    bars = daily_ohlcv(s, asset_id)
    if len(bars) < 30:
        return {}
    key = (asset_id, len(bars), bars[-1][0], round(bars[-1][4], 8))
    hit = _TECH_CACHE.get(asset_id)
    if hit and hit[0] == key:
        return dict(hit[1])
    tech = technicals.compute(bars)
    _TECH_CACHE[asset_id] = (key, tech)
    return dict(tech)


def daily_ohlcv(s: Session, asset_id: int, limit: int = 400) -> list[tuple]:
    """[(data, abertura, máximo, mínimo, fecho, volume)] das últimas `limit` sessões, por ordem cronológica."""
    rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                     .where(PriceBar.asset_id == asset_id, PriceBar.interval == "1day").order_by(PriceBar.ts.desc()).limit(limit)).all()
    return [(r[0].date(), r[1], r[2], r[3], r[4], r[5]) for r in reversed(rows)]


def latest_session(now: datetime | None = None) -> date:
    return last_session_date(now or utcnow())


async def ensure_history_for_evaluation() -> int:
    """Garante barras reais para os sinais cujo horizonte já terminou (ex.: a app esteve fechada)."""
    from ..models import SignalEvaluation

    with session_scope() as s:
        rows = s.execute(select(Signal.asset_id, Signal.asset_type).join(SignalEvaluation, SignalEvaluation.signal_id == Signal.id)
                         .where(SignalEvaluation.status == "pending", SignalEvaluation.horizon_end <= utcnow(),
                                Signal.is_demo.is_(False)).distinct()).all()
    n = 0
    for aid, typ in rows:
        n += await ensure_history(aid, "1day", 60)
        if typ == "crypto":
            n += await ensure_history(aid, "1h", 30)
    return n


async def batch_quotes(symbols: list[str]) -> int:
    """Atualiza de uma vez as cotações de vários ativos (usado antes de cada análise)."""
    with session_scope() as s:
        rows = [(a.id, a.symbol, a.asset_type, a.currency) for a in s.scalars(select(Asset).where(Asset.symbol.in_(symbols)))]
    fh_on = registry.finnhub().configured
    stocks = [r for r in rows if r[2] != "crypto" and (not fh_on or _is_eu(r[1], r[3]))]
    n = 0
    if stocks:
        try:
            got = await registry.yahoo().quotes([r[1] for r in stocks])
        except ProviderError:
            got = {}
        with session_scope() as s:
            for aid, sym, _, _c in stocks:
                if sym in got:
                    a = s.get(Asset, aid)
                    row = store_quote(s, a, got[sym])
                    hub.publish(a.symbol, a.asset_type, a.currency, row.price, row.provider_ts, row.prev_close, row.source)
                    n += 1
    return n
