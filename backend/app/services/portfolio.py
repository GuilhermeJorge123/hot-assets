"""Portefólio pessoal (registo manual). Método de custo: custo médio ponderado, comissões incluídas.

Todos os valores agregados são apresentados na moeda base do utilizador; cada transação guarda a taxa
de câmbio do dia da operação (fx_to_base) e a avaliação atual usa a taxa mais recente.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, PriceBar, Quote, Transaction, utcnow
from . import fxrates
from .market import to_ny
from .prices import quote_dict

EPS = 1e-9


class PortfolioError(ValueError):
    pass


@dataclass
class PositionState:
    asset_id: int
    qty: float = 0.0
    cost_ccy: float = 0.0  # custo das unidades ainda detidas (moeda do ativo)
    cost_base: float = 0.0  # idem, moeda base (taxa histórica)
    bought_base: float = 0.0  # total investido em compras (moeda base)
    realized_base: float = 0.0
    fees_base: float = 0.0
    buys: list = field(default_factory=list)
    sells: list = field(default_factory=list)


def replay(txs: list[Transaction]) -> dict[int, PositionState]:
    """Reconstrói as posições. Lança PortfolioError se uma venda exceder a quantidade detida."""
    out: dict[int, PositionState] = {}
    for t in sorted(txs, key=lambda x: (x.executed_at, 0 if x.side == "buy" else 1, x.created_at or utcnow())):
        p = out.setdefault(t.asset_id, PositionState(t.asset_id))
        gross = t.quantity * t.price
        if t.side == "buy":
            p.qty += t.quantity
            p.cost_ccy += gross + t.fee
            p.cost_base += (gross + t.fee) * t.fx_to_base
            p.bought_base += (gross + t.fee) * t.fx_to_base
            p.fees_base += t.fee * t.fx_to_base
            p.buys.append(t)
        else:
            if t.quantity > p.qty + EPS:
                raise PortfolioError(f"Venda de {t.quantity:g} excede a quantidade detida ({p.qty:g}) em {t.executed_at:%Y-%m-%d}.")
            avg_ccy = p.cost_ccy / p.qty
            avg_base = p.cost_base / p.qty
            proceeds_base = (gross - t.fee) * t.fx_to_base
            result = proceeds_base - avg_base * t.quantity
            p.realized_base += result
            p.fees_base += t.fee * t.fx_to_base
            p.cost_ccy -= avg_ccy * t.quantity
            p.cost_base -= avg_base * t.quantity
            p.qty -= t.quantity
            if p.qty < EPS:
                p.qty, p.cost_ccy, p.cost_base = 0.0, 0.0, 0.0
            p.sells.append((t, round(result, 2)))
    return out


def _tx_dict(t: Transaction, result: float | None = None) -> dict:
    return {"id": t.id, "side": t.side, "quantity": t.quantity, "price": t.price, "currency": t.currency, "fee": t.fee,
            "fx_to_base": t.fx_to_base, "executed_at": t.executed_at, "broker": t.broker, "notes": t.notes,
            "result_base": result}


def user_transactions(s: Session, user_id: str, asset_id: int | None = None) -> list[Transaction]:
    stmt = select(Transaction).where(Transaction.user_id == user_id)
    if asset_id is not None:
        stmt = stmt.where(Transaction.asset_id == asset_id)
    return list(s.scalars(stmt.order_by(Transaction.executed_at)))


def summary(s: Session, user_id: str, base: str) -> dict:
    txs = user_transactions(s, user_id)
    states = replay(txs)
    now = utcnow()
    positions, alloc = [], defaultdict(float)
    tot_value = tot_cost_open = tot_realized = tot_bought = tot_unreal = 0.0
    fx_missing = False
    for aid, p in states.items():
        a = s.get(Asset, aid)
        q = s.get(Quote, aid)
        qd = quote_dict(q, a, now) if q else None
        try:
            fx_now = fxrates.rate(s, a.currency, base)
        except fxrates.FxUnavailable:
            fx_now, fx_missing = None, True
        price = q.price if q else None
        value = p.qty * price * fx_now if (price is not None and fx_now is not None) else None
        unreal = (value - p.cost_base) if value is not None else None
        tot_realized += p.realized_base
        tot_bought += p.bought_base
        if p.qty > EPS:
            tot_cost_open += p.cost_base
            if value is not None:
                tot_value += value
                tot_unreal += unreal
                alloc[a.asset_type] += value
        positions.append({
            "symbol": a.symbol, "name": a.name, "asset_type": a.asset_type, "currency": a.currency,
            "quantity": round(p.qty, 10), "avg_cost": (p.cost_ccy / p.qty) if p.qty > EPS else None,
            "cost_basis_base": round(p.cost_base, 2), "price": price, "quote": qd,
            "value_base": None if value is None else round(value, 2),
            "unrealized_base": None if unreal is None else round(unreal, 2),
            "unrealized_pct": None if (unreal is None or not p.cost_base) else round(unreal / p.cost_base * 100, 2),
            "realized_base": round(p.realized_base, 2), "fees_base": round(p.fees_base, 2),
            "is_open": p.qty > EPS, "n_buys": len(p.buys), "n_sells": len(p.sells),
            "first_buy": min((b.executed_at for b in p.buys), default=None),
            "last_buy": max((b.executed_at for b in p.buys), default=None),
            "days_held": (now - min(b.executed_at for b in p.buys)).days if p.buys else None,
        })
    for pos in positions:
        pos["weight_pct"] = round(pos["value_base"] / tot_value * 100, 2) if pos["is_open"] and pos["value_base"] and tot_value else 0.0
    positions.sort(key=lambda x: (not x["is_open"], -(x["value_base"] or 0)))
    total_pnl = tot_realized + tot_unreal
    return {
        "base_currency": base,
        "total_value": round(tot_value, 2),
        "invested_total": round(tot_bought, 2),
        "cost_basis_open": round(tot_cost_open, 2),
        "unrealized": round(tot_unreal, 2),
        "unrealized_pct": round(tot_unreal / tot_cost_open * 100, 2) if tot_cost_open else None,
        "realized": round(tot_realized, 2),
        "total_pnl": round(total_pnl, 2),
        "total_return_pct": round(total_pnl / tot_bought * 100, 2) if tot_bought else None,
        "allocation": [{"asset_type": k, "value": round(v, 2), "pct": round(v / tot_value * 100, 2) if tot_value else 0}
                       for k, v in alloc.items()],
        "positions": positions,
        "fx_missing": fx_missing,
        "as_of": now,
    }


def position_detail(s: Session, user_id: str, asset: Asset, base: str) -> dict:
    txs = user_transactions(s, user_id, asset.id)
    st = replay(txs).get(asset.id, PositionState(asset.id))
    summ = next((p for p in summary(s, user_id, base)["positions"] if p["symbol"] == asset.symbol), None)
    sell_results = {t.id: r for t, r in st.sells}
    return {
        "position": summ,
        "buys": [_tx_dict(t) for t in st.buys],
        "sells": [_tx_dict(t, sell_results.get(t.id)) for t, _ in st.sells],
    }


def history(s: Session, user_id: str, base: str, asset_id: int | None = None) -> list[dict]:
    """Evolução diária do valor do portefólio (preços de fecho reais) vs. custo das posições abertas.
    Com asset_id: só esse investimento. O último ponto usa o preço de agora."""
    from ..models import Quote

    txs = user_transactions(s, user_id)
    if asset_id is not None:
        txs = [t for t in txs if t.asset_id == asset_id]
    if not txs:
        return []
    start = min(t.executed_at for t in txs).date()
    today = to_ny(utcnow()).date()
    closes: dict[int, dict[date, float]] = {}
    currencies = {}
    for aid in {t.asset_id for t in txs}:
        a = s.get(Asset, aid)
        currencies[aid] = a.currency
        closes[aid] = {r.ts.date(): r.close for r in s.scalars(select(PriceBar).where(
            PriceBar.asset_id == aid, PriceBar.interval == "1day", PriceBar.ts >= datetime.combine(start - timedelta(days=7), datetime.min.time())))}
    out = []
    d = start
    while d <= today:
        upto = [t for t in txs if t.executed_at.date() <= d]
        try:
            states = replay(upto)
        except PortfolioError:
            states = {}
        value, cost, complete = 0.0, 0.0, True
        for aid, p in states.items():
            if p.qty <= EPS:
                continue
            px = None
            if d == today:
                q = s.get(Quote, aid)
                px = q.price if q and q.price else None
            for k in range(7):
                if px:
                    break
                px = closes[aid].get(d - timedelta(days=k))
            try:
                f = fxrates.rate(s, currencies[aid], base, d)
            except fxrates.FxUnavailable:
                f = None
            if px is None or f is None:
                complete = False
                continue
            value += p.qty * px * f
            cost += p.cost_base
        realized = sum(p.realized_base for p in states.values())
        out.append({"date": d.isoformat(), "value": round(value, 2), "cost_basis": round(cost, 2),
                    "realized": round(realized, 2), "complete": complete,
                    "pnl": round(value - cost, 2), "pnl_pct": round((value / cost - 1) * 100, 2) if cost else None})
        d += timedelta(days=1)
    return out
