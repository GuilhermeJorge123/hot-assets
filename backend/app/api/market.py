from __future__ import annotations

import asyncio
from datetime import timedelta

from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import jobs
from ..config import get_settings
from ..db import get_db
from ..models import Asset, ProviderStatus, Quote, Signal, SignalEvaluation, SymbolDirectory, User, UserSettings, utcnow
from ..security import current_user
from ..services import agent, pipeline, prices, registry
from ..services.market import is_us_market_open, market_label
from ..services.portfolio import replay, user_transactions
from ..providers.base import _NOT_OUTAGE, redact
from ..services import buyscore, eulistings, markets, simple
from .common import clean_name, eu_view, evaluation_dict, ok, signal_brief, signal_full

router = APIRouter(prefix="/api", tags=["market"])


def _holdings(db: Session, user_id: str) -> dict[int, float]:
    try:
        return {aid: p.qty for aid, p in replay(user_transactions(db, user_id)).items() if p.qty > 1e-9}
    except Exception:  # noqa: BLE001
        return {}


def _prefs(db: Session, user: User) -> tuple[str, float | None]:
    """Prazo escolhido (curto/médio/longo) e valor da carteira + dinheiro disponível (para o montante sugerido)."""
    st = db.get(UserSettings, user.id)
    prefs = (st.prefs or {}) if st else {}
    horizon = prefs.get("horizon") or "medium"
    try:
        from ..services import portfolio as pf

        total = (pf.summary(db, user.id, (st.base_currency if st else "EUR") or "EUR").get("total_value") or 0) + float(prefs.get("cash") or 0)
    except Exception:  # noqa: BLE001
        total = None
    return horizon, (total or None)


def _about(db: Session, a: Asset) -> str:
    from ..services.profiles import describe

    return describe(a.symbol, clean_name(a.name), prices.get_state(db, f"fund:{a.symbol}") or None, a.asset_type == "crypto")


def _scores(db: Session, sg: Signal, horizon: str, pv: float | None) -> dict:
    allh = buyscore.compute_all(db, sg, pv)
    return {"buy_score": allh.get(horizon) or allh["medium"], "buy_scores": allh}


def _item(db: Session, sg: Signal, held: dict, now, horizon: str = "medium", pv: float | None = None) -> dict:
    a = db.get(Asset, sg.asset_id)
    return {"symbol": a.symbol, "name": clean_name(a.name), "asset_type": a.asset_type, "currency": a.currency,
            "quote": prices.quote_dict(db.get(Quote, a.id), a, now), **signal_brief(sg),
            "certainty": pipeline.market_verdict(sg)["certainty"], "owned": sg.asset_id in held, "owned_qty": held.get(sg.asset_id),
            "position_risk": sg.asset_id in held and sg.signal == "SELL",
            "spark": [round(c, 6) for _, c, _ in prices.daily_closes(db, a.id, (now - timedelta(days=45)).date())][-30:],
            "eu": eu_view(db, a, now, with_spark=True), "about": _about(db, a), **_scores(db, sg, horizon, pv)}


@router.get("/hot-assets")
def hot_assets(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Hot Assets do dia: 5 ações + 5 criptos com maior hipótese de acerto."""
    st = get_settings()
    held = _holdings(db, user.id)
    now = utcnow()
    hot = pipeline.daily_hot(db, include_demo=st.demo_mode)
    horizon, pv = _prefs(db, user)
    stocks = [_item(db, sg, held, now, horizon, pv) for sg in hot["stocks"]]
    cryptos = [_item(db, sg, held, now, horizon, pv) for sg in hot["cryptos"]]
    if len(cryptos) < 3:  # as cripto aparecem sempre: se faltarem compras fortes, mostra as melhores com sinal fraco
        have = {c["symbol"] for c in cryptos}
        cutoff = now - timedelta(hours=24)
        weak = [x for x in pipeline.current_signals(db, st.demo_mode)
                if x.asset_type == "crypto" and x.created_at >= cutoff and x.symbol not in have and x.signal != "SELL"
                and pipeline.market_verdict(x)["signal"] == "BUY"]
        extra = sorted((_item(db, x, held, now, horizon, pv) | {"weak": True} for x in weak), key=lambda i: i["buy_score"]["score"], reverse=True)
        cryptos += extra[: 5 - len(cryptos)]
    key = lambda i: i["buy_score"]["score"]  # noqa: E731
    stocks.sort(key=key, reverse=True)
    cryptos.sort(key=lambda i: (not i.get("weak"), i["buy_score"]["score"]), reverse=True)
    watch = []
    for sym in ("BTC", "ETH", "SOL", st.benchmark_symbol):
        a = prices.get_asset(db, sym)
        q = db.get(Quote, a.id) if a else None
        if q:
            watch.append({"symbol": a.symbol, "name": a.name, "asset_type": a.asset_type, "quote": prices.quote_dict(q, a, now)})
    ts = {k: prices.get_state(db, k).get("at") for k in ("last_price_update", "last_news_update", "last_analysis")}
    news_state = prices.get_state(db, "last_news_update")
    n_analysed = len([x for x in pipeline.current_signals(db, st.demo_mode) if x.created_at >= now - timedelta(hours=24)])
    return ok({"stocks": stocks, "cryptos": cryptos, "watch": watch, "timestamps": ts, "horizon": horizon,
               "summary": {"last_analysis": ts["last_analysis"], "news_fetched": news_state.get("fetched"),
                           "news_sources": news_state.get("sources"), "analysed_24h": n_analysed}})


@router.get("/opportunities")
def opportunities(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """As melhores oportunidades de compra agora, ações e criptomoedas misturadas."""
    from ..services import plan

    st = db.get(UserSettings, user.id)
    return ok(plan.opportunities(db, (st.base_currency if st else "EUR") or "EUR", limit=5))


@router.get("/top10")
def top10(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Listas fixas (10 ações + 10 criptos), sempre com a análise mais recente de cada ativo."""
    from ..services.universe import CRYPTO, get_lists

    lists = get_lists(db)
    held = _holdings(db, user.id)
    now = utcnow()
    out = {}
    for key in ("stocks", "cryptos"):
        rows = []
        for sym in lists[key]:
            a = prices.get_asset(db, sym)
            sg = db.scalar(select(Signal).where(Signal.asset_id == a.id).order_by(Signal.created_at.desc()).limit(1)) if a else None
            if sg:
                rows.append(_item(db, sg, held, now))
            else:
                rows.append({"symbol": sym, "name": CRYPTO.get(sym, (a.name if a else sym,))[0], "asset_type": "crypto" if key == "cryptos" else "stock",
                             "currency": "USD", "quote": prices.quote_dict(db.get(Quote, a.id), a, now) if a else None, "signal": None,
                             "headline": "A aguardar a primeira análise…", "owned": bool(a and a.id in held)})
        out[key] = rows
    return ok(out)


@router.get("/stream/quotes")
async def stream_quotes(request: Request):
    """Server-Sent Events: cada novo preço é enviado ao browser assim que chega (agrupado até 4x/s)."""
    import json as _json

    import jwt
    from fastapi.responses import StreamingResponse

    from ..db import SessionLocal
    from ..models import User as _User
    from ..security import COOKIE
    from ..services.live import hub

    try:
        uid = jwt.decode(request.cookies.get(COOKIE, ""), get_settings().secret_key, algorithms=["HS256"])["sub"]
    except Exception:  # noqa: BLE001
        raise HTTPException(401, "Sessão não iniciada")
    s = SessionLocal()
    try:
        if not s.get(_User, uid):
            raise HTTPException(401, "Sessão inválida")
    finally:
        s.close()

    async def gen():
        version = 0
        yield "retry: 3000\n\n"
        while not await request.is_disconnected():
            items = hub.since(version)
            if items:
                version = max(i["v"] for i in items)
                yield "data: " + _json.dumps(items) + "\n\n"
            else:
                yield ": ping\n\n"
            await hub.wait(15)
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/news/latest")
def latest_news(limit: int = Query(30, le=100), symbol: str | None = None, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Notícias mais recentes recolhidas, com o tipo de acontecimento identificado e o sentido."""
    from ..models import NewsArticle
    from ..services.local_ai import classify

    stmt = select(NewsArticle).where(NewsArticle.is_demo.is_(False)).order_by(NewsArticle.published_at.desc())
    rows = db.scalars(stmt.limit(400 if symbol else limit * 3)).all()
    out = []
    for a in rows:
        if symbol and symbol.upper() not in (a.tickers or []):
            continue
        if not symbol and not a.tickers:
            continue  # o feed mostra notícias ligadas a ativos
        from ..services.universe import CRYPTO as _CR

        ev = classify(a.title, crypto=any(x in _CR for x in (a.tickers or [])))
        lbl, _, d = max(ev, key=lambda x: x[1] * abs(x[2])) if ev else ("", 0, 0)
        out.append({"id": a.id, "title": a.title, "publisher": a.publisher, "url": a.url, "published_at": a.published_at,
                    "tickers": a.tickers[:3], "event": lbl, "direction": "+" if d > 0.15 else "-" if d < -0.15 else "="})
        if len(out) >= limit:
            break
    return ok(out)


@router.get("/quotes")
def quotes(symbols: str = Query(..., max_length=2000), user: User = Depends(current_user), db: Session = Depends(get_db)):
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()][:100]
    out = {}
    now = utcnow()
    for a in db.scalars(select(Asset).where(Asset.symbol.in_(syms))):
        out[a.symbol] = prices.quote_dict(db.get(Quote, a.id), a, now)
    return ok(out)


@router.get("/assets/search")
def search(q: str = Query(..., min_length=1, max_length=20), user: User = Depends(current_user), db: Session = Depends(get_db)):
    qq = q.strip().upper()
    res = {}
    for sym, (name, _) in prices.CRYPTO.items():
        if qq in sym or qq in name.upper():
            res[sym] = {"symbol": sym, "name": name, "asset_type": "crypto"}
    for a in db.scalars(select(Asset).where(or_(Asset.symbol.like(f"{qq}%"), Asset.name.ilike(f"%{q}%")), Asset.is_demo.is_(False)).limit(10)):
        res.setdefault(a.symbol, {"symbol": a.symbol, "name": a.name, "asset_type": a.asset_type})
    for d in db.scalars(select(SymbolDirectory).where(or_(SymbolDirectory.symbol.like(f"{qq}%"),
                                                          SymbolDirectory.description.ilike(f"%{q}%"))).limit(15)):
        res.setdefault(d.symbol, {"symbol": d.symbol, "name": d.description.title(), "asset_type": "etf" if d.type == "ETP" else "stock"})
    return ok(list(res.values())[:20])


def _asset_or_404(db: Session, symbol: str) -> Asset:
    a = prices.get_asset(db, symbol)
    if not a or (a.is_demo and not get_settings().demo_mode):
        raise HTTPException(404, "Ativo não encontrado")
    return a


@router.get("/assets/{symbol}")
def asset_detail(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _asset_or_404(db, symbol)
    # cotação europeia (ex.: NVD.DE): a análise é a da ação americana (NVDA)
    parent = eulistings.parent_of(db, a.symbol) if "." in a.symbol else None
    sa = prices.get_asset(db, parent) if parent else a
    sig = db.scalar(select(Signal).where(Signal.asset_id == sa.id).order_by(Signal.created_at.desc()).limit(1))
    versions = db.scalars(select(Signal).where(Signal.asset_id == sa.id).order_by(Signal.created_at.desc()).limit(30)).all()
    ev = db.scalar(select(SignalEvaluation).where(SignalEvaluation.signal_id == sig.id)) if sig else None
    held = _holdings(db, user.id)
    stale = sig is not None and utcnow() - sig.created_at > timedelta(hours=get_settings().signal_ttl_hours)
    return ok({
        "asset": {"symbol": a.symbol, "name": clean_name(a.name), "asset_type": a.asset_type, "exchange": a.exchange,
                  "currency": a.currency, "industry": a.industry, "market_cap": a.market_cap, "is_demo": a.is_demo,
                  "about": _about(db, sa)},
        "quote": prices.quote_dict(db.get(Quote, a.id), a),
        "eu": eu_view(db, a, utcnow()),
        "parent": parent,
        "market": market_label(a.asset_type, utcnow()),
        "market_state": markets.state(markets.exchange_code(a.symbol, a.asset_type)),
        "eu_market_state": (markets.state(markets.exchange_code(e["symbol"])) if (e := eu_view(db, a, utcnow())).get("symbol") else None),
        "signal": signal_full(sig, ev) if sig else None,
        "signal_expired": stale,
        "versions": [{"id": v.id, "version": v.version, "signal": v.signal, "score": v.score, "created_at": v.created_at,
                      "ref_price": v.ref_price} for v in versions],
        "owned_qty": held.get(a.id) or (held.get(sa.id) if sa is not a else None),
        "owned_symbol": _owned_symbol(db, held, a, sa),
        "simple": simple.build(sig) if sig else None,
        "buy": _buy_now(db, user, sig),
    })


def _owned_symbol(db: Session, held: dict, a: Asset, sa: Asset) -> str | None:
    """Qual das cotações deste ativo tens na carteira (ex.: abres NVDA e tens NVD.DE)."""
    if held.get(a.id):
        return a.symbol
    if sa is not a and held.get(sa.id):
        return sa.symbol
    for aid in held:
        x = db.get(Asset, aid)
        if x and "." in x.symbol and eulistings.parent_of(db, x.symbol) == sa.symbol:
            return x.symbol
    return None


def _buy_now(db: Session, user: User, sig: Signal | None) -> dict | None:
    """Nota de compra no prazo escolhido (e nos três, para mudar sem esperar)."""
    if not sig:
        return None
    horizon, pv = _prefs(db, user)
    try:
        allb = buyscore.compute_all(db, sig, pv)
    except Exception:  # noqa: BLE001
        return None
    return {"horizon": horizon, "scores": {h: {"score": b["score"], "label": b["label"]} for h, b in allb.items()}}


@router.get("/assets/{symbol}/summary")
def asset_summary(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Resumo geral em linguagem simples: decisão, porquê, o que a app aprendeu e aplicou aqui."""
    from ..services import summary

    a = _asset_or_404(db, symbol)
    parent = eulistings.parent_of(db, a.symbol) if "." in a.symbol else None
    horizon, _ = _prefs(db, user)
    return ok(summary.build(db, parent or a.symbol, horizon))


@router.get("/assets/{symbol}/listings")
async def listings(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Bolsas onde se pode registar a compra: EUA (US$) e a cotação europeia em euros, quando existe."""
    a = _asset_or_404(db, symbol)
    if a.asset_type == "crypto":
        return ok([{"symbol": a.symbol, "label": "Criptomoeda (preço em US$)", "currency": "USD"}])
    us = eulistings.parent_of(db, a.symbol) or a.symbol
    ua = prices.get_asset(db, us) or a
    eu = eulistings.eu_symbol(db, ua.symbol)
    if not eu and "." not in ua.symbol:
        try:
            await eulistings.refresh([ua.symbol], max_new=1)
        except Exception:  # noqa: BLE001
            pass
        db.expire_all()
        eu = eulistings.eu_symbol(db, ua.symbol)
    out = [{"symbol": ua.symbol, "label": f"EUA · {ua.symbol} · US$", "currency": "USD"}]
    if eu:
        name = markets.EXCHANGES.get(markets.exchange_code(eu) or "", ("Europa",))[0]
        out.append({"symbol": eu, "label": f"Alemanha/Europa · {name} · {eu} · €", "currency": "EUR"})
    return ok(out)


@router.get("/signals/{signal_id}")
def signal_by_id(signal_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sig = db.get(Signal, signal_id)
    if not sig:
        raise HTTPException(404, "Sinal não encontrado")
    ev = db.scalar(select(SignalEvaluation).where(SignalEvaluation.signal_id == sig.id))
    return ok(signal_full(sig, ev))


@router.get("/assets/{symbol}/chart")
async def chart(symbol: str, range: str = Query("1M", pattern="^(1D|1W|1M|3M|6M|1Y|ALL)$"), ccy: str = Query("", pattern="^(EUR)?$"),
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _asset_or_404(db, symbol)
    if not a.is_demo:
        a.last_tracked_at = utcnow()
        db.commit()
        interval, days = prices.RANGES[range]
        try:  # obtém histórico real se a cache expirou; nunca bloqueia mais de 8 s
            await asyncio.wait_for(prices.ensure_history(a.id, interval, min(days, 3650)), timeout=8)
        except asyncio.TimeoutError:
            pass
        db.expire_all()
    data = prices.chart_data(db, a, range)
    if ccy == "EUR" and a.currency == "USD":  # cripto na vista europeia: convertida ao câmbio do BCE
        from ..services import fxrates

        try:
            fx = fxrates.rate(db, "USD", "EUR")
        except fxrates.FxUnavailable:
            fx = None
        if fx:
            for b in data["bars"]:
                for k in ("o", "h", "l", "c"):
                    b[k] = b[k] * fx if b[k] is not None else None
            if data.get("quote"):
                q = data["quote"] = dict(data["quote"])
                for k in ("price", "prev_close", "day_high", "day_low"):
                    q[k] = q[k] * fx if q.get(k) is not None else None
                q["currency"] = "EUR"
            data["fx"] = fx
    return ok(data)


_refresh: dict = {"running": False, "step": "", "started_at": None, "finished_at": None, "result": None, "error": None}


async def _run_refresh():
    from ..services import evaluation, news

    _refresh.update(running=True, step="Preços", started_at=utcnow(), finished_at=None, result=None, error=None)
    try:
        await asyncio.gather(jobs.run_job("prices"), jobs.run_job("crypto"))
        _refresh["step"] = "Notícias"
        await news.refresh_symbol_directory()
        n = await news.collect_news()
        _refresh["step"] = "Análise"
        a = await pipeline.run_analysis(full=True)
        _refresh["step"] = "Avaliação"
        evaluation.evaluate_pending()
        _refresh["result"] = {"news": n, "analysis": a}
    except Exception as e:  # noqa: BLE001
        _refresh["error"] = f"{type(e).__name__}: {e}"
    finally:
        _refresh.update(running=False, step="", finished_at=utcnow())


@router.post("/refresh")
async def manual_refresh(user: User = Depends(current_user)):
    """Recolhe preços e notícias e corre a análise de IA agora (é aqui que se gasta quota de IA)."""
    if _refresh["running"]:
        return ok({"accepted": False, **refresh_state()})
    asyncio.create_task(_run_refresh())
    await asyncio.sleep(0)
    return ok({"accepted": True, **refresh_state()})


def refresh_state() -> dict:
    p = pipeline.progress
    return {**_refresh, "progress": dict(p) if _refresh["step"] == "Análise" else None}


@router.get("/refresh/status")
def refresh_status(user: User = Depends(current_user)):
    return ok(refresh_state())


def is_network_error(msg: str | None) -> bool:
    m = (msg or "").lower()
    return any(x in m for x in ("nodename nor servname", "name or service not known", "temporary failure in name resolution",
                                "errno 8", "errno -2", "errno -3", "network is unreachable", "connecterror", "connection refused",
                                "all connection attempts failed", "timed out", "readtimeout", "connecttimeout"))


@router.post("/status/check")
async def status_check(user: User = Depends(current_user)):
    """Testa agora as fontes de cripto (Coinbase, OKX, Binance, CoinGecko) com um pedido leve a cada uma."""
    import httpx

    from ..providers.base import record_status

    tests = {
        "coinbase": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
        "okx": "https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP",
        "binance": "https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT",
        "coingecko": "https://api.coingecko.com/api/v3/ping",
    }
    out = {}
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        for name, url in tests.items():
            try:
                r = await c.get(url)
                r.raise_for_status()
                record_status(name, True)
                out[name] = "ok"
            except Exception as e:  # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"
                record_status(name, False, msg)
                out[name] = "offline" if is_network_error(msg) else "error"
    return ok(out)


@router.get("/status")
def system_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = get_settings()
    configured = {
        "finnhub": registry.finnhub().configured, "twelvedata": registry.twelvedata().configured,
        "coinbase": True, "yahoo": True, "rss": True, "frankfurter": True, "coingecko": True, "sec": True, "binance": True, "okx": True,
        "llm": registry.llm().configured or agent.enabled(),
        "llm2": bool(st.llm_fallback_api_key),
    }
    provs = {p.provider: p for p in db.scalars(select(ProviderStatus))}
    providers = []
    now = utcnow()
    for name, conf in configured.items():
        p = provs.get(name)
        state = "not_configured" if not conf else "unknown"
        note = ""
        if conf and p:
            stale_note = any(x in (p.last_error_msg or "").lower() for x in _NOT_OUTAGE)
            if p.last_error and (not p.last_success or p.last_error > p.last_success) and not stale_note:
                state = "error"
                if is_network_error(p.last_error_msg):
                    state, note = "offline", "O Mac esteve sem internet (ou sem DNS) no último pedido; volta sozinho quando a ligação voltar."
                if (now - p.last_error).total_seconds() > 12 * 3600:  # erro antigo e sem pedidos desde então: é uma reserva parada
                    state, note = "idle", "Reserva: só é usada quando a fonte principal falha. Último pedido falhou há mais de 12 h."
            elif p.last_success:
                state = "ok"
        providers.append({"provider": name, "configured": conf, "state": state, "note": note,
                          "last_success": p.last_success if p else None, "last_error": p.last_error if p else None,
                          "last_error_msg": redact(p.last_error_msg) if p else "", "calls_today": p.calls_today if p else 0})
    return ok({
        "providers": providers,
        "coverage": _coverage(db),
        "timestamps": {k: prices.get_state(db, k) for k in ("last_price_update", "last_news_update", "last_analysis")},
        "jobs": jobs.last_runs(),
        "scheduler": st.enable_scheduler,
        "demo_mode": st.demo_mode,
        "market_open_us": is_us_market_open(utcnow()),
        "llm_model": (agent.MODEL_ID if agent.enabled() else registry.llm().model_id) if configured["llm"] else None,
        "agent_pending": len(prices.get_state(db, agent.STATE_KEY).get("pending", {})) if agent.enabled() else None,
        "now": utcnow(),
    })


def _coverage(db: Session) -> dict:
    """Notícias e fontes das últimas 48 h, separadas por ações e cripto (guardado 10 min)."""
    import json as _json
    from datetime import timedelta as _td

    from ..models import NewsArticle

    st = prices.get_state(db, "news:coverage")
    if st.get("at", "") > (utcnow() - _td(minutes=10)).isoformat():
        return st["data"]
    types = {a.symbol: a.asset_type for a in db.scalars(select(Asset)).all()}
    out = {"stock": {"articles": 0, "sources": set()}, "crypto": {"articles": 0, "sources": set()}}
    for pub, tk in db.execute(select(NewsArticle.publisher, NewsArticle.tickers).where(NewsArticle.published_at >= utcnow() - _td(hours=48))):
        try:
            tks = tk if isinstance(tk, list) else _json.loads(tk or "[]")
        except (ValueError, TypeError):
            tks = []
        for k in {types.get(x) for x in tks} & {"stock", "crypto"}:
            out[k]["articles"] += 1
            out[k]["sources"].add(pub)
    data = {k: {"articles": v["articles"], "sources": len(v["sources"])} for k, v in out.items()}
    prices.set_state(db, "news:coverage", {"at": utcnow().isoformat(), "data": data})
    db.commit()
    return data


@router.get("/radar")
def get_radar(horizon: str = "medium", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Radar de oportunidades: empresa (qualidade e preço), momento (nota de compra do prazo) e um veredicto único."""
    from ..services import radar

    horizon = horizon if horizon in ("short", "medium", "long") else "medium"
    now = utcnow()
    base = radar.build(db)
    have = {x["symbol"] for x in base}
    # tudo o que a app analisa aparece (ETFs e ações ainda sem contas também), com a nota do momento
    from ..services.eulistings import listing_map

    eu_of = {v["eu"]: us for us, v in listing_map(db).items() if v.get("eu")}
    for sg in pipeline.current_signals(db, get_settings().demo_mode):
        if sg.symbol in have or sg.symbol in eu_of:
            continue
        a = db.get(Asset, sg.asset_id)
        if not a:
            continue
        base.append({"symbol": a.symbol, "kind": "crypto" if a.asset_type == "crypto" else "stock", "name": clean_name(a.name), "sector": "Outros",
                     "industry": None, "country": None, "market_cap": None, "price": None, "currency": a.currency, "quality": None, "quality_label": "—",
                     "valuation": None, "valuation_label": "—", "reading": "", "tags": ["ETF"] if a.asset_type == "etf" else [], "style": "etf" if a.asset_type == "etf" else "blend",
                     "pe": None, "margin_of_safety": None, "has_financials": False, "valuation_basis": 0, "signal": None, "strength": None,
                     "now": radar.now_view(sg), "combined": 0, "quality_pct": None, "valuation_pct": None})
        have.add(a.symbol)
    items = radar.with_moment(db, base, horizon)
    held = _holdings(db, user.id)
    us_of_eu = {v: k for k, v in eu_of.items()}
    held_syms = {db.get(Asset, aid).symbol for aid in held if db.get(Asset, aid)}
    for x in items:
        a = prices.get_asset(db, x["symbol"])
        x["owned"] = x["symbol"] in held_syms or (us_of_eu.get(x["symbol"]) in held_syms)
        if a:
            x["quote"] = prices.quote_dict(db.get(Quote, a.id), a, now)
            x["eu"] = eu_view(db, a, now)
    st = prices.get_state(db, "last_news_update")
    return ok({"items": items, "count": len(items), "with_financials": sum(1 for x in items if x["has_financials"]), "horizon": horizon,
               "summary": {"last_analysis": prices.get_state(db, "last_analysis").get("at"), "news_fetched": st.get("fetched"), "news_sources": st.get("sources")}})


@router.get("/assets/{symbol}/xray")
async def get_xray(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Raio-X de uma ação: qualidade, valuation (com DCF), desempenho face ao S&P 500, analistas, gestores e contas."""
    from ..services import radar

    d = await radar.xray(db, symbol.upper())
    db.commit()
    return ok(d)


@router.get("/market-mood")
async def market_mood(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Humor do mercado: S&P 500 + VIX (ações) e Bitcoin + medo/ganância (cripto), pelo agente de mercado."""
    from ..services import macro, technicals
    from ..services.agents import market_agent

    try:
        mc = await asyncio.wait_for(macro.get(), timeout=8)
    except Exception:  # noqa: BLE001
        mc = {}
    out = {"vix": mc.get("vix"), "fng": mc.get("fng")}
    for key, sym, typ in (("stocks", "SPY", "stock"), ("crypto", "BTC", "crypto")):
        a = prices.get_asset(db, sym)
        bars = prices.daily_ohlcv(db, a.id) if a else []
        m = market_agent(technicals.compute(bars) if len(bars) >= 30 else None, typ, mc)
        out[key] = {"label": m["label"], "score": m["score"], "summary": m["summary"]}
    return ok(out)


@router.get("/system/access")
def system_access(request: Request, user: User = Depends(current_user)):
    """Endereços para abrir a app noutro aparelho da mesma rede (ex.: iPhone)."""
    import socket

    st = get_settings()
    port = request.url.port or 8000
    ip = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    host = socket.gethostname()
    urls = []
    if ip and not ip.startswith("127."):
        urls.append(f"http://{ip}:{port}")
    if host:
        urls.append(f"http://{host if host.endswith('.local') else host + '.local'}:{port}")
    return ok({"lan": st.lan_mode, "urls": urls, "port": port, "remote": _tailscale(port)})


def _tailscale(port: int) -> dict:
    """Acesso fora de casa pelo Tailscale (rede privada entre os teus aparelhos). Devolve o endereço se estiver ligado neste Mac."""
    import json as _json
    import re
    import shutil
    import subprocess

    for exe in (shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if not exe:
            continue
        try:
            r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=4)
            me = (_json.loads(r.stdout or "{}").get("Self") or {})
            ip = next((x for x in me.get("TailscaleIPs") or [] if "." in x), None)
            if ip:
                name = (me.get("DNSName") or "").rstrip(".")
                urls = ([f"http://{name.split('.')[0]}:{port}"] if name else []) + [f"http://{ip}:{port}"]
                return {"on": bool(me.get("Online", True)), "ip": ip, "name": name, "urls": urls}
        except Exception:  # noqa: BLE001
            continue
    try:  # sem a linha de comandos: procura um endereço 100.64–100.127 nas interfaces
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"inet (100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+)", out)
        if m:
            return {"on": True, "ip": m.group(1), "name": "", "urls": [f"http://{m.group(1)}:{port}"]}
    except Exception:  # noqa: BLE001
        pass
    return {"on": False, "ip": None, "name": "", "urls": []}


@router.get("/news/topics")
def news_topics(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Os temas que mais pesam no mercado agora, em poucas linhas e em português."""
    from ..services.headlines import market_topics

    items = market_topics(db, hours=12)
    if len(items) < 3:
        items = market_topics(db, hours=36)
    return ok(items)



@router.get("/strategy/{symbol}")
def strategy_for(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Plano de estratégia (quando comprar, vender com prejuízo e vender com lucro) para os três prazos."""
    from ..services import strategy

    a = prices.get_asset(db, symbol)
    if not a:
        raise HTTPException(404, "Ativo não encontrado")
    parent = eulistings.parent_of(db, a.symbol) if "." in a.symbol else None
    pa = prices.get_asset(db, parent) if parent else a
    sg = pipeline._latest_signal(db, pa.id)
    if not sg:
        raise HTTPException(404, "Ainda sem análise para este ativo")
    horizon, pv = _prefs(db, user)
    plans = strategy.all_horizons(db, sg, pv)
    return ok({"symbol": pa.symbol, "horizon": horizon, "best": strategy.best_horizon(sg), "plans": plans,
               "scores": {h: buyscore.compute(db, sg, horizon=h, portfolio_value=pv)["score"] for h in plans}})


class HorizonIn(BaseModel):
    horizon: str


@router.put("/strategy/horizon")
def set_horizon(body: HorizonIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Prazo preferido para os planos e a ordem das compras: short, medium ou long."""
    if body.horizon not in ("short", "medium", "long"):
        raise HTTPException(422, "Prazo inválido")
    st = db.get(UserSettings, user.id) or UserSettings(user_id=user.id)
    st.prefs = {**(st.prefs or {}), "horizon": body.horizon}
    db.add(st)
    db.commit()
    return ok({"horizon": body.horizon})


@router.get("/brands")
def get_brands(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Identidade de cada ativo para o ecrã: símbolo de mercado (t), nome (n), bolsa (x), tipo (k), classe (c), cotação europeia (l, p)."""
    from ..services import brands

    return ok(brands.brand_map(db))


@router.get("/logo/{symbol}")
async def get_logo(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Logótipo guardado no Mac (vai buscá-lo à internet só da primeira vez). 404 = a app mostra as iniciais."""
    import re

    from fastapi.responses import Response

    from ..services import brands

    symbol = symbol.upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,14}", symbol):
        raise HTTPException(404)
    b = brands.brand_map(db).get(symbol) or {}
    base = b.get("p") or symbol
    if "." in base:
        raise HTTPException(404)
    got = await brands.logo(base, b.get("k") or ("crypto" if symbol in prices.CRYPTO else "stock"))
    if not got:
        raise HTTPException(404, headers={"Cache-Control": "max-age=86400"})
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=604800"})


@router.get("/earnings")
def get_earnings(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Resultados: quem apresentou contas nos últimos 10 dias (com o resumo) e os próximos 21 dias (carteira primeiro)."""
    from ..services import earnings, financials, quarterly

    held = _holdings(db, user.id)
    held_syms = {db.get(Asset, aid).symbol for aid in held if db.get(Asset, aid)}
    from ..services.eulistings import listing_map

    for us, v in listing_map(db).items():
        if v.get("eu") in held_syms:
            held_syms.add(us)
    recent = []
    for e in earnings.recent(db, 10)[:30]:
        a = prices.get_asset(db, e["symbol"])
        f = prices.get_state(db, f"fund:{e['symbol']}") or {}
        rep = quarterly.report(clean_name(a.name) if a else e["symbol"], f, financials.cached(db, e["symbol"]), e) if f else None
        eps_s = round((e["eps_act"] / e["eps_est"] - 1) * 100 * (1 if e["eps_est"] > 0 else -1), 1) if e.get("eps_act") is not None and e.get("eps_est") else None
        rev_s = round((e["rev_act"] / e["rev_est"] - 1) * 100, 1) if e.get("rev_act") and e.get("rev_est") else None
        recent.append({**e, "name": clean_name(a.name) if a else e["symbol"], "owned": e["symbol"] in held_syms, "eps_surprise": eps_s, "rev_surprise": rev_s,
                       "verdict": rep["verdict"] if rep and rep["period"] >= (e["date"][:4] + "-01-01") else None, "tone": rep["tone"] if rep else None})
    recent.sort(key=lambda x: x["date"], reverse=True)
    recent.sort(key=lambda x: not x["owned"])  # a carteira primeiro, depois os mais recentes
    up = []
    for e in earnings.upcoming(db, 21):
        a = prices.get_asset(db, e["symbol"])
        up.append({**e, "name": clean_name(a.name) if a else e["symbol"], "owned": e["symbol"] in held_syms})
    up.sort(key=lambda x: (not x["owned"], x["date"]))
    return ok({"recent": recent[:12], "upcoming": up[:20]})
