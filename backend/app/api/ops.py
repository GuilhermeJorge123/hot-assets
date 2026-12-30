"""As minhas operações: compras feitas a partir dos Hot Assets, com o plano (alvo, stop, prazo) e o estado de agora.

A app não executa ordens: regista o que o utilizador comprou e diz quando vender (alvo, stop ou fim do prazo).
Também dá o histórico de preços para o gráfico com os níveis desenhados.
"""
from __future__ import annotations

import copy
import time
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Asset, PriceBar, Quote, User
from ..security import current_user
from ..services.prices import get_state, set_state
from .common import ok

router = APIRouter(prefix="/api/ops", tags=["ops"])


def _key(user: User) -> str:
    return f"ops:{user.id}"


def _cx_close(sym: str) -> float | None:
    try:
        from ..services import cryptox

        rows = cryptox.load_one(sym)
        return rows[-1][4] if rows else None
    except Exception:  # noqa: BLE001
        return None


def price_of(db: Session, symbol: str, typ: str) -> float | None:
    """Preço de agora do código onde a compra foi feita (cotação europeia, americana ou cripto)."""
    from ..v2 import dados as D

    p = D.preco(symbol)
    if p and not D.velho(symbol):  # o preço que os ecrãs mostram, atualizado ao minuto: o aviso nunca pode dizer outro
        return p
    a = db.scalar(select(Asset).where(Asset.symbol == symbol))
    if a:
        q = db.get(Quote, a.id)
        if q and q.price and not q.is_demo:
            if typ != "crypto":
                return q.price
            cx = _cx_close(symbol)
            return cx or q.price
    return (_cx_close(symbol) if typ == "crypto" else None) or p


def _saltou(sym: str) -> bool:
    from ..v2 import dados as D

    return D.salto(sym)


def _view(db: Session, op: dict) -> dict:
    o = dict(op)
    if o["type"] == "crypto":
        o.setdefault("so_lucro", True)  # as compras registadas antes de haver esta escolha seguem a regra dele na cripto
    if o.get("status") == "closed":
        px = o.get("exit_price")
    else:
        px = price_of(db, o["buy_symbol"], o["type"]) or o["entry"]
    if o.get("status") != "closed" and o["type"] != "crypto" and o.get("opened_at"):  # a empresa dividiu as ações: os preços da compra acertam-se com os de hoje
        from ..v2.diario import divisao

        d = divisao(o["buy_symbol"], o["opened_at"][:10], o["entry"])
        if d != 1:
            o.update({k: o[k] / d for k in ("entry", "target", "stop")})
    o["price"] = px
    o["ret"] = round((px / o["entry"] - 1) * 100, 2) if px and o["entry"] else 0.0
    if o.get("horizon") == "v2":  # as compras da v2 contam já com os custos de comprar e vender, para baterem certo com a ficha
        from ..v2.cerebro import CUSTO

        o["ret"] = round(o["ret"] - CUSTO.get(o["type"], 0.35), 2)
    o["pl"] = round(o["amount"] * o["ret"] / 100, 2)
    if o.get("horizon") == "v2":
        from ..v2.cerebro import nome

        o["nome"] = nome(o["symbol"])
    span = o["target"] - o["stop"]
    o["progress"] = max(0.0, min(1.0, (px - o["stop"]) / span)) if span > 0 and px else 0.5
    o["entry_pos"] = max(0.0, min(1.0, (o["entry"] - o["stop"]) / span)) if span > 0 else 0.5
    until = date.fromisoformat(o["until"])
    o["days_left"] = (until - date.today()).days
    if o.get("status") == "closed":
        o["action"], o["tone"] = "Vendida", "pos" if o["ret"] > 0 else "neg" if o["ret"] < 0 else "neutral"
    elif px >= o["target"]:
        o["action"], o["tone"] = "Chegou ao alvo: vende tudo agora", "pos"
    elif o.get("so_lucro"):  # escolheste nunca vender com prejuízo: nem limite nem prazo mandam vender
        o["action"], o["tone"] = "À espera do preço de venda", "neutral"
    elif px <= o["stop"] and _saltou(o["buy_symbol"]):
        o["action"], o["tone"] = "Confirma o preço na corretora", "watch"
    elif px <= o["stop"]:
        o["action"], o["tone"] = "Bateu no stop: vende tudo agora", "neg"
    elif o["days_left"] < 0:
        o["action"], o["tone"] = "O prazo acabou: vende e espera pela próxima", "watch"
    else:
        o["action"], o["tone"] = "Em curso: mantém", "neutral"
    return o


@router.get("")
def list_ops(user: User = Depends(current_user), db: Session = Depends(get_db)):
    items = (get_state(db, _key(user)) or {}).get("items") or []
    views = [_view(db, o) for o in items]
    open_ = [o for o in views if o.get("status") != "closed"]
    closed = [o for o in views if o.get("status") == "closed"]
    open_.sort(key=lambda o: (o["tone"] == "neutral", o["days_left"]))
    closed.sort(key=lambda o: o.get("closed_at") or "", reverse=True)
    return ok({"open": open_, "closed": closed[:30],
               "open_pl": round(sum(o["pl"] for o in open_), 2), "closed_pl": round(sum(o["pl"] for o in closed), 2),
               "closed_wins": sum(1 for o in closed if o["pl"] > 0)})


class NewOp(BaseModel):
    symbol: str = Field(max_length=20)
    buy_symbol: str = Field(max_length=20)
    type: str = Field(pattern="^(stock|crypto|etf)$")
    currency: str = Field(max_length=5)
    entry: float = Field(gt=0)
    amount: float = Field(gt=0, le=10_000_000)
    target: float = Field(gt=0)
    stop: float = Field(gt=0)
    until: str = Field(max_length=10)
    setup: str | None = Field(default=None, max_length=120)
    horizon: str | None = Field(default=None, max_length=10)


@router.post("")
def add_op(body: NewOp, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not body.stop < body.entry < body.target:
        raise HTTPException(400, "O stop tem de ficar abaixo do preço de compra e o alvo acima.")
    date.fromisoformat(body.until)
    st = copy.deepcopy(get_state(db, _key(user)) or {"items": []})
    op = body.model_dump() | {"id": f"{int(time.time() * 1000)}", "status": "open",
                              "opened_at": datetime.now(timezone.utc).isoformat()}
    st.setdefault("items", []).append(op)
    set_state(db, _key(user), st)
    db.commit()
    return ok(_view(db, op))


class CloseOp(BaseModel):
    price: float | None = Field(default=None, gt=0)


@router.post("/{op_id}/close")
def close_op(op_id: str, body: CloseOp, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = copy.deepcopy(get_state(db, _key(user)) or {"items": []})
    for o in st.get("items") or []:
        if o["id"] == op_id and o.get("status") != "closed":
            o["exit_price"] = body.price or price_of(db, o["buy_symbol"], o["type"]) or o["entry"]
            o["status"], o["closed_at"] = "closed", datetime.now(timezone.utc).isoformat()
            set_state(db, _key(user), st)
            db.commit()
            return ok(_view(db, o))
    raise HTTPException(404, "Operação não encontrada.")


@router.delete("/{op_id}")
def delete_op(op_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = copy.deepcopy(get_state(db, _key(user)) or {"items": []})
    before = len(st.get("items") or [])
    st["items"] = [o for o in st.get("items") or [] if o["id"] != op_id]
    if len(st["items"]) == before:
        raise HTTPException(404, "Operação não encontrada.")
    set_state(db, _key(user), st)
    db.commit()
    return ok({"deleted": op_id})


@router.get("/bars/{symbol}")
def bars(symbol: str, days: int = 120, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Fechos diários recentes para o gráfico com os níveis (ações: base de dados; cripto: histórico da Binance)."""
    symbol = symbol.upper()
    days = max(20, min(400, days))
    a = db.scalar(select(Asset).where(Asset.symbol == symbol))
    rows: list[tuple] = []
    if a is None or a.asset_type == "crypto":
        try:
            from ..services import cryptox

            rows = [(r[0], r[4]) for r in (cryptox.load_one(symbol) or [])]
        except Exception:  # noqa: BLE001
            rows = []
    if not rows and a is not None:
        q = db.execute(select(PriceBar.ts, PriceBar.close).where(PriceBar.asset_id == a.id, PriceBar.interval == "1day")
                       .order_by(PriceBar.ts.desc()).limit(days)).all()
        rows = [(r[0].date(), r[1]) for r in reversed(q) if r[1]]
        qt = db.get(Quote, a.id)
        if qt and qt.price and not qt.is_demo and rows and qt.provider_ts and qt.provider_ts.date() > rows[-1][0]:
            rows.append((qt.provider_ts.date(), qt.price))
    rows = rows[-days:]
    return ok({"symbol": symbol, "points": [{"d": d.isoformat(), "c": c} for d, c in rows]})
