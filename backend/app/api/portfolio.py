"""MY PORTFOLIO — registo manual de operações. Todas as consultas são filtradas pelo utilizador autenticado."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Query, APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Asset, Quote, Signal, SignalEvaluation, Transaction, User, UserSettings, utcnow
from ..providers.base import ProviderError
from ..security import current_user
from ..services import fxrates, pipeline, prices, registry
from ..services import portfolio as pf
from .common import eu_view, ok, signal_brief, signal_full

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


class TxIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    asset_type: Literal["stock", "etf", "crypto", "metal"] = "stock"
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0, le=1e12)
    price: float = Field(gt=0, le=1e9)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    fee: float = Field(default=0, ge=0, le=1e9)
    executed_at: datetime
    broker: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000)
    fx_rate: float | None = Field(default=None, gt=0, description="Opcional: taxa moeda→base usada na operação")

    @field_validator("symbol")
    @classmethod
    def _sym(cls, v: str) -> str:
        v = v.strip().upper()
        if not all(c.isalnum() or c in ".-" for c in v):
            raise ValueError("ticker inválido")
        return v

    @field_validator("executed_at")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        if v.tzinfo:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        if v > utcnow():
            raise ValueError("a data da operação não pode estar no futuro")
        return v


def _base(db: Session, user: User) -> str:
    st = db.get(UserSettings, user.id)
    return (st.base_currency if st else None) or "EUR"


async def _resolve_asset(db: Session, symbol: str, asset_type: str) -> Asset:
    a = prices.get_asset(db, symbol)
    if a and not a.is_demo:
        return a
    if asset_type == "crypto":
        if symbol not in prices.CRYPTO:
            raise HTTPException(422, f"Criptomoeda não suportada. Disponíveis: {', '.join(prices.CRYPTO)}")
        return prices.ensure_asset(db, symbol, "crypto")
    fh = registry.finnhub()
    if fh.configured:
        try:
            prof = await fh.profile(symbol)
            q = None if prof else await fh.quote(symbol)
        except ProviderError:
            prof, q = None, None
        if not prof and not q:
            raise HTTPException(422, f"Ticker {symbol} não encontrado no fornecedor de dados.")
        extra = {k: prof[k] for k in ("exchange", "industry", "market_cap", "currency")} if prof else {}
        return prices.ensure_asset(db, symbol, asset_type, name=(prof or {}).get("name", symbol), **extra)
    return prices.ensure_asset(db, symbol, asset_type)  # sem fornecedor: aceite, validado quando houver chave


def _fx_for(db: Session, currency: str, base: str, when: datetime, override: float | None) -> float:
    if override:
        return override
    try:
        return fxrates.rate(db, currency, base, when.date())
    except fxrates.FxUnavailable:
        raise HTTPException(422, f"Sem taxa de câmbio {currency}/{base} disponível. Indique a taxa usada na operação.")


def _validate_or_422(txs: list[Transaction]) -> None:
    try:
        pf.replay(txs)
    except pf.PortfolioError as e:
        raise HTTPException(422, str(e))


async def _warm(asset_id: int):
    await asyncio.gather(prices.refresh_quotes(), prices.ensure_history(asset_id, "1day", 400), return_exceptions=True)
    # ativo novo na carteira: análise das notícias logo, para a recomendação aparecer sem esperar pelo ciclo
    from ..db import session_scope

    with session_scope() as s:
        a = s.get(Asset, asset_id)
        sym, typ = (a.symbol, a.asset_type) if a else (None, None)
        fresh = a and (sg := pipeline._latest_signal(s, a.id)) and utcnow() - sg.created_at < timedelta(hours=1)
    if sym and not fresh and not sym.endswith("-DEMO"):
        try:
            await pipeline.analyse_asset(sym, typ, always=True)
        except Exception:  # noqa: BLE001
            pass


@router.get("")
def get_portfolio(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ok(_portfolio(db, user))


def _portfolio(db: Session, user: User) -> dict:
    base = _base(db, user)
    data = pf.summary(db, user.id, base)
    from ..services import advisor, eulistings, markets
    from ..services.evaluation import compute_metrics

    now = utcnow()
    for p in data["positions"]:
        a = prices.get_asset(db, p["symbol"])
        # cotação europeia (ex.: NVD.DE): a análise é a da ação americana (NVDA), o preço é o da bolsa escolhida
        parent = eulistings.parent_of(db, a.symbol) if a and "." in a.symbol else None
        pa = prices.get_asset(db, parent) if parent else a
        sg = pipeline._latest_signal(db, pa.id) if pa else None
        pq = db.get(Quote, pa.id) if pa else None
        p["parent"] = parent
        p["signal"] = signal_brief(sg) if sg else None
        p["exit"] = _exit_plan(db, user, p, a, pa, sg, pq, now) if p["is_open"] and a and pa else None
        p["advice"] = advisor.advise(p, sg, now, sig_price=pq.price if pq else None, exit_plan=p["exit"]) if p["is_open"] else None
        p["eu"] = eu_view(db, a, now) if a else {"mode": "us_only"}
        p["market_state"] = markets.state(markets.exchange_code(a.symbol, a.asset_type)) if a else None
        q = db.get(Quote, a.id) if a else None
        p["price_source"] = {"lstc": "Lang & Schwarz, tempo real", "yahoo": "Yahoo Finance", "finnhub": "Finnhub",
                             "coinbase": "Coinbase, tempo real"}.get(q.source if q else "", q.source if q else None)
        p["signal_alert"] = bool(p["advice"] and p["advice"]["action"] == "SELL")
    open_ = [p for p in data["positions"] if p["is_open"] and p["advice"]]
    data["actions"] = {k: sum(1 for p in open_ if p["advice"]["action"] == k) for k in ("BUY_MORE", "SELL", "HOLD")}
    rows = db.execute(select(Signal, SignalEvaluation).outerjoin(SignalEvaluation, SignalEvaluation.signal_id == Signal.id)
                      .where(Signal.is_demo.is_(False), Signal.signal.in_(("BUY", "SELL")))).all()
    m = compute_metrics([(s, e) for s, e in rows])
    data["accuracy"] = {"rate": m["directional"]["rate"], "n": m["directional"]["n"], "pending": m["pending"]}
    return data


def _exit_plan(db: Session, user: User, p: dict, a, pa, sg, pq, now) -> dict | None:
    """Vender se descer a X / se subir a Y, recalculado agora com o gráfico e a análise do momento."""
    from ..services import advisor, exits, technicals
    from ..services.prices import daily_ohlcv, get_state, set_state, tech_cached

    bars = daily_ohlcv(db, pa.id)
    tech = tech_cached(db, pa.id) or None
    fresh = bool(sg) and now - sg.created_at <= advisor.FRESH
    same_ccy = not sg or (sg.currency or p.get("currency")) == p.get("currency")
    inv = advisor._invalidation_price(sg) if fresh and same_ccy else None
    key = f"exit:{user.id}:{a.symbol}"
    prev = get_state(db, key) or None
    st = db.get(UserSettings, user.id)
    horizon = ((st.prefs or {}) if st else {}).get("horizon") or "medium"
    plan = exits.compute(p, sg, tech, get_state(db, f"fund:{pa.symbol}") or None,
                         pq.price if (pq and pa.id != a.id) else None, bars, prev, fresh, inv, now, horizon=horizon)
    if plan and (not prev or any(prev.get(k) != plan[k] for k in ("stop", "target", "mode", "target_hit"))):
        set_state(db, key, plan)
        db.commit()
    return plan


def _cash(db: Session, user: User) -> float:
    st = db.get(UserSettings, user.id)
    return float(((st.prefs or {}) if st else {}).get("cash") or 0.0)


@router.get("/plan")
def get_plan(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """O que fazer agora com cada posição e onde investir (ações e criptomoedas)."""
    from ..services import plan

    data = _portfolio(db, user)
    out = plan.build(db, data, data["base_currency"], _cash(db, user), _horizon(db, user), _fractional(db, user))
    out["accuracy"] = data["accuracy"]
    return ok(out)


def _horizon(db: Session, user: User) -> str:
    st = db.get(UserSettings, user.id)
    return ((st.prefs or {}) if st else {}).get("horizon") or "medium"


def _fractional(db: Session, user: User) -> bool | None:
    st = db.get(UserSettings, user.id)
    return ((st.prefs or {}) if st else {}).get("fractional")


class FractionalIn(BaseModel):
    fractional: bool


@router.put("/fractional")
def set_fractional(body: FractionalIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """A corretora deixa comprar frações de ações? Sem frações, o plano só sugere o que dá para comprar em ações inteiras."""
    st = db.get(UserSettings, user.id)
    if st is None:
        st = UserSettings(user_id=user.id)
        db.add(st)
    st.prefs = {**(st.prefs or {}), "fractional": body.fractional}
    db.commit()
    return ok({"fractional": body.fractional})


@router.get("/plan/simulate")
def simulate_plan(amount: float = Query(gt=0, le=1e8), n: int = Query(3, ge=1, le=6), risk: str = Query("mid", pattern="^(low|mid|high)$"),
                  universe: str = Query("all", pattern="^(all|stock|etf|crypto)$"), market: str = Query("US", pattern="^(EU|US)$"),
                  horizon: str | None = Query(None, pattern="^(short|medium|long|any)$"),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Simulador: quanto queres investir, em quantos ativos e com que perfil. Devolve onde pôr cada euro (não guarda nada)."""
    from ..services import plan

    data = _portfolio(db, user)
    held = {p["symbol"] for p in data["positions"] if p["is_open"]} | {p.get("parent") for p in data["positions"] if p["is_open"] and p.get("parent")}
    return ok(plan.simulate(db, data["base_currency"], amount, n, risk, universe, horizon or _horizon(db, user), _fractional(db, user), held, market))


@router.post("/plan/refresh")
async def refresh_plan(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Plano atualizado ao momento: volta a analisar (notícias, gráfico, mercado) o que tens e as melhores compras, e refaz o plano."""
    from ..services import assistant, plan

    data = _portfolio(db, user)
    base = data["base_currency"]
    held = [p.get("parent") or p["symbol"] for p in data["positions"] if p["is_open"]]
    cands = [o["symbol"] for o in plan.opportunities(db, base, limit=6, horizon=_horizon(db, user))]
    syms = list(dict.fromkeys(held + cands))[:10]
    sem = asyncio.Semaphore(3)

    async def one(sym: str):
        async with sem:
            await assistant.ensure_fresh(sym, max_age_min=30)

    try:
        await asyncio.wait_for(asyncio.gather(*(one(x) for x in syms), return_exceptions=True), timeout=75)
    except asyncio.TimeoutError:
        pass
    db.expire_all()
    data = _portfolio(db, user)
    out = plan.build(db, data, base, _cash(db, user), _horizon(db, user), _fractional(db, user))
    out["accuracy"] = data["accuracy"]
    out["refreshed"] = syms
    return ok(out)


class TradeIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)
    side: Literal["buy", "sell"]
    quantity: float | None = Field(default=None, gt=0, le=1e12)
    amount: float | None = Field(default=None, gt=0, le=1e9, description="Montante na moeda base (alternativa à quantidade)")
    price: float | None = Field(default=None, gt=0, le=1e9, description="Preço por unidade na moeda do ativo; vazio = preço atual")
    fee: float = Field(default=0, ge=0, le=1e9)
    broker: str = Field(default="", max_length=120)


@router.post("/trade", status_code=201)
async def trade(body: TradeIn, bg: BackgroundTasks, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Boletim de operação: regista a compra/venda que fizeste na corretora (ao preço atual ou ao teu) e atualiza o dinheiro disponível.
    A app não envia ordens a nenhuma corretora."""
    a = await _resolve_asset(db, body.symbol.strip().upper(), "crypto" if body.symbol.upper() in prices.CRYPTO else "stock")
    q = db.get(Quote, a.id)
    price = body.price or (q.price if q else None)
    if not price:
        raise HTTPException(422, "Sem preço atual para este ativo. Indica o preço a que fizeste a operação.")
    base, now = _base(db, user), utcnow()
    cur = (a.currency or "USD").upper()
    fx = _fx_for(db, cur, base, now, None)
    txs = pf.user_transactions(db, user.id, a.id)
    held = 0.0
    try:
        ps = pf.replay(txs).get(a.id)
        held = ps.qty if ps else 0.0
    except pf.PortfolioError:
        pass
    qty = body.quantity or (body.amount / (price * fx) if body.amount else None)
    if body.side == "sell" and qty is None:
        qty = held
    if not qty or qty <= 0:
        raise HTTPException(422, "Indica a quantidade ou o montante.")
    if body.side == "sell" and qty > held * 1.000001:
        raise HTTPException(422, f"Só tens {held:g} deste ativo.")
    t = Transaction(user_id=user.id, asset_id=a.id, side=body.side, quantity=round(qty, 8), price=price, currency=cur, fee=body.fee,
                    fx_to_base=fx, base_currency=base, executed_at=now, broker=body.broker.strip(), notes="Registado no plano")
    _validate_or_422(txs + [t])
    db.add(t)
    st = db.get(UserSettings, user.id)
    if st is None:
        st = UserSettings(user_id=user.id)
        db.add(st)
    cash = float((st.prefs or {}).get("cash") or 0)
    gross = qty * price * fx
    cash = cash + gross - body.fee * fx if body.side == "sell" else max(0.0, cash - gross - body.fee * fx)
    st.prefs = {**(st.prefs or {}), "cash": round(cash, 2)}
    a.last_tracked_at = now
    db.commit()
    bg.add_task(_warm, a.id)
    return ok({"id": t.id, "symbol": a.symbol, "side": body.side, "quantity": t.quantity, "price": price, "currency": cur,
               "value_base": round(gross, 2), "cash": st.prefs["cash"]}, 201)


@router.get("/companion")
def get_companion(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """O que o assistente (o boneco) diz sozinho, com o humor de acordo com a indicação mais urgente."""
    from ..services import assistant, plan

    data = _portfolio(db, user)
    pl = plan.build(db, data, data["base_currency"], _cash(db, user), _horizon(db, user), _fractional(db, user))
    try:  # as compras sugeridas são sempre os Hot Assets (testados), do prazo escolhido
        from ..services import edge

        hot = (prices.get_state(db, edge.key_for(edge.NOW, _horizon(db, user))) or {}).get("items") or []
        st = [o for o in hot if o["type"] == "stock"]
        cx = [o for o in hot if o["type"] != "stock" and o.get("usdc")]
        pl["opportunities"] = st[:1] + cx[:1] + st[1:3] + cx[1:3]
        pl["hot_counts"] = {"stock": len(st), "crypto": len(cx)}
    except Exception:  # noqa: BLE001
        pass
    out = assistant.companion(pl)
    try:  # as minhas operações: alvo, stop ou fim do prazo vêm primeiro
        from .ops import _view

        for o in (prices.get_state(db, f"ops:{user.id}") or {}).get("items") or []:
            if o.get("status") == "closed":
                continue
            v = _view(db, o)
            if v["tone"] != "neutral":
                out = {"mood": "happy" if v["tone"] == "pos" else "worried", "message": f"{v['symbol']}: {v['action']}.",
                       "chips": [f"O que achas da {v['symbol']}?"], "symbols": [v["symbol"]], "link": "/operacoes"}
                break
    except Exception:  # noqa: BLE001
        pass
    try:  # trading cripto: um trade que precisa de ti (compra executada, lucro ou stop atingido) vem primeiro
        from ..services import ctrade as ct

        acc = ct.account(db, user.id)
        for t in acc["trades"]:
            if t["status"] not in ("pending", "open"):
                continue
            a = prices.get_asset(db, t["symbol"])
            q = db.get(Quote, a.id) if a else None
            w = ct.watch(t, q.price if q else None)
            if w["tone"] in ("act", "sell", "warn"):
                out = {"mood": "worried" if w["tone"] in ("sell", "warn") else "happy", "message": f"{t['pair']}: {w['text']}",
                       "chips": ["O que faço com a minha carteira?"], "symbols": [t["symbol"]], "link": "/trading"}
                break
    except Exception:  # noqa: BLE001
        pass
    out["key"] = f"{out['mood']}|{out['message']}"
    try:
        from ..services import hotday

        c = hotday.check(db)
        out["checkup"] = {"day": c["day"], "level": c["level"], "message": c["headline"]}
    except Exception:  # noqa: BLE001
        out["checkup"] = None
    return ok(out)


class CashIn(BaseModel):
    amount: float = Field(ge=0, le=1e9)


@router.put("/cash")
def set_cash(body: CashIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Dinheiro disponível para investir (na moeda base)."""
    st = db.get(UserSettings, user.id)
    if st is None:
        st = UserSettings(user_id=user.id)
        db.add(st)
    st.prefs = {**(st.prefs or {}), "cash": round(body.amount, 2)}
    db.commit()
    return ok({"cash": st.prefs["cash"]})


@router.get("/history")
def get_history(symbol: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Evolução da carteira toda ou, com ?symbol=, só desse investimento."""
    aid = None
    if symbol:
        a = prices.get_asset(db, symbol)
        if not a:
            raise HTTPException(404, "Ativo não encontrado")
        aid = a.id
    return ok({"base_currency": _base(db, user), "symbol": symbol, "points": pf.history(db, user.id, _base(db, user), aid)})


@router.get("/transactions")
def list_tx(symbol: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Transaction, Asset).join(Asset, Asset.id == Transaction.asset_id).where(Transaction.user_id == user.id)
    if symbol:
        stmt = stmt.where(Asset.symbol == symbol.upper())
    rows = db.execute(stmt.order_by(Transaction.executed_at.desc())).all()
    return ok([{"id": t.id, "symbol": a.symbol, "name": a.name, "asset_type": a.asset_type, "side": t.side,
                "quantity": t.quantity, "price": t.price, "currency": t.currency, "fee": t.fee, "fx_to_base": t.fx_to_base,
                "base_currency": t.base_currency, "executed_at": t.executed_at, "broker": t.broker, "notes": t.notes}
               for t, a in rows])


@router.post("/transactions", status_code=201)
async def add_tx(body: TxIn, bg: BackgroundTasks, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = await _resolve_asset(db, body.symbol, body.asset_type)
    base = _base(db, user)
    cur = body.currency.upper()
    t = Transaction(user_id=user.id, asset_id=a.id, side=body.side, quantity=body.quantity, price=body.price, currency=cur,
                    fee=body.fee, fx_to_base=_fx_for(db, cur, base, body.executed_at, body.fx_rate), base_currency=base,
                    executed_at=body.executed_at, broker=body.broker.strip(), notes=body.notes.strip())
    _validate_or_422(pf.user_transactions(db, user.id, a.id) + [t])
    a.last_tracked_at = utcnow()
    db.add(t)
    db.commit()
    bg.add_task(_warm, a.id)
    return ok({"id": t.id, "symbol": a.symbol}, 201)


def _own_tx(db: Session, user: User, tx_id: str) -> Transaction:
    t = db.scalar(select(Transaction).where(Transaction.id == tx_id, Transaction.user_id == user.id))
    if not t:
        raise HTTPException(404, "Operação não encontrada")  # nunca revela registos de outros utilizadores
    return t


@router.put("/transactions/{tx_id}")
async def edit_tx(tx_id: str, body: TxIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    t = _own_tx(db, user, tx_id)
    a = db.get(Asset, t.asset_id)
    if a.symbol != body.symbol:
        raise HTTPException(422, "Não é possível alterar o ativo de uma operação. Apague-a e registe uma nova.")
    base = _base(db, user)
    others = [x for x in pf.user_transactions(db, user.id, a.id) if x.id != t.id]
    t.side, t.quantity, t.price, t.currency, t.fee = body.side, body.quantity, body.price, body.currency.upper(), body.fee
    t.executed_at, t.broker, t.notes = body.executed_at, body.broker.strip(), body.notes.strip()
    t.fx_to_base, t.base_currency = _fx_for(db, t.currency, base, t.executed_at, body.fx_rate), base
    try:
        _validate_or_422(others + [t])
    except HTTPException:
        db.rollback()
        raise
    db.commit()
    return ok({"id": t.id})


@router.delete("/transactions/{tx_id}")
def delete_tx(tx_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    t = _own_tx(db, user, tx_id)
    others = [x for x in pf.user_transactions(db, user.id, t.asset_id) if x.id != t.id]
    _validate_or_422(others)  # impede apagar uma compra da qual dependem vendas posteriores
    db.delete(t)
    db.commit()
    return ok({"deleted": tx_id})


@router.get("/positions/{symbol}")
def position(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = prices.get_asset(db, symbol)
    if not a:
        raise HTTPException(404, "Ativo não encontrado")
    detail = pf.position_detail(db, user.id, a, _base(db, user))
    if not detail["buys"]:
        raise HTTPException(404, "Sem operações registadas para este ativo")
    from ..services import eulistings, markets
    from ..services.prices import get_state

    parent = eulistings.parent_of(db, a.symbol) if "." in a.symbol else None
    pa = prices.get_asset(db, parent) if parent else a
    sg = db.scalar(select(Signal).where(Signal.asset_id == pa.id).order_by(Signal.created_at.desc()).limit(1))
    detail["signal"] = signal_full(sg) if sg else None
    detail["asset"] = {"symbol": a.symbol, "name": a.name, "asset_type": a.asset_type, "currency": a.currency}
    detail["parent"] = parent
    # a decisão e os números da carteira (os mesmos do Plano de ação)
    pdata = _portfolio(db, user)
    pos = next((x for x in pdata["positions"] if x["symbol"] == a.symbol), None)
    detail["portfolio_position"] = pos
    adv = (pos or {}).get("advice") or {}
    price = (pos or {}).get("price")
    lv: dict = {"stop_price": adv.get("stop_price"), "exit": (pos or {}).get("exit")}
    if lv["stop_price"] and price:
        lv["stop_distance_pct"] = round((lv["stop_price"] / price - 1) * 100, 2)
    # preço-alvo dos analistas, convertido para a moeda/bolsa onde compraste (ex.: US$ → € da Xetra)
    fund = get_state(db, f"fund:{pa.symbol}") or {}
    pq = db.get(Quote, pa.id)
    ratio = (price / pq.price) if (parent and price and pq and pq.price) else 1.0
    if fund.get("target_mean") and fund.get("n_analysts"):
        lv |= {"target_mean": round(fund["target_mean"] * ratio, 2), "target_low": round((fund.get("target_low") or 0) * ratio, 2) or None,
               "target_high": round((fund.get("target_high") or 0) * ratio, 2) or None, "n_analysts": fund["n_analysts"]}
        if price:
            lv["target_upside_pct"] = round((lv["target_mean"] / price - 1) * 100, 1)
        if pos and pos.get("avg_cost"):
            lv["target_vs_cost_pct"] = round((lv["target_mean"] / pos["avg_cost"] - 1) * 100, 1)
    if fund.get("next_earnings"):
        lv["next_earnings"] = datetime.fromtimestamp(fund["next_earnings"], tz=timezone.utc).date().isoformat()
    detail["levels"] = lv
    # o que faria mudar a decisão
    changes = []
    ex = lv.get("exit")
    if ex:
        changes.append(f"Vender se descer a {_fmt(ex['stop'])} {a.currency} ({_fmt(ex['stop_pct'], 1, sign=True)}% face a agora): {ex['stop_why']}.")
        changes.append(f"Vender se subir a {_fmt(ex['target'])} {a.currency} ({_fmt(ex['target_pct'], 1, sign=True)}%): {ex['target_why']}. "
                       "Se nessa altura a análise continuar forte, a app sobe o alvo e a proteção em vez de mandar vender.")
    elif lv.get("stop_price"):
        changes.append(f"Vender se o preço cair abaixo de {_fmt(lv['stop_price'])} {a.currency} "
                       f"(nível de proteção, {_fmt(lv.get('stop_distance_pct', 0), sign=True)}% face a agora).")
    changes.append("Vender se a maioria das análises passar a apontar para descida (sinal forte de venda).")
    if adv.get("action") != "BUY_MORE":
        changes.append("Comprar mais se surgir um sinal forte de compra e a posição pesar menos de 25% da carteira.")
    if (pos or {}).get("weight_pct", 0) >= 25:
        changes.append(f"Esta posição já pesa {_fmt(pos['weight_pct'], 0)}% da carteira: não reforçar para não concentrar o risco.")
    if lv.get("next_earnings"):
        changes.append(f"Atenção aos resultados de {lv['next_earnings'][8:10]}/{lv['next_earnings'][5:7]}: o preço pode mexer muito nesse dia.")
    detail["what_changes"] = changes
    detail["market_state"] = markets.state(markets.exchange_code(a.symbol, a.asset_type))
    from ..services.profiles import describe

    detail["about"] = describe(pa.symbol, (pa.name or "").split(",")[0], prices.get_state(db, f"fund:{pa.symbol}") or None, pa.asset_type == "crypto")
    return ok(detail)


def _fmt(x: float, d: int = 2, sign: bool = False) -> str:
    s = f"{x:+,.{d}f}" if sign else f"{x:,.{d}f}"
    return s.replace(",", " ").replace(".", ",")



class AskIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    history: list[dict] = Field(default_factory=list, max_length=20)


@router.post("/assistant")
async def ask(body: AskIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Assistente: responde a perguntas sobre ativos, a carteira, oportunidades, o mercado e conceitos."""
    from ..services import assistant

    data = _portfolio(db, user) | {"cash": _cash(db, user)}
    return ok(await assistant.answer_with_ai(user.id, body.message.strip(), body.history, data))
