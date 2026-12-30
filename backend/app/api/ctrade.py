"""Trading de cripto em USDC (Revolut X): oportunidades com ordens prontas, conta em USDC e registo das execuções.

A app não coloca ordens na corretora: diz o que colocar e regista o que o utilizador fez.
"""
from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Asset, Quote, User
from ..security import current_user
from ..services import ctrade as ct
from ..services import pipeline
from .common import ok

router = APIRouter(prefix="/api/ctrade", tags=["ctrade"])
_SCAN: dict = {}


def _prices(db: Session) -> dict[str, float]:
    out = {}
    for a, q in db.execute(select(Asset, Quote).join(Quote, Quote.asset_id == Asset.id).where(Asset.asset_type == "crypto")).all():
        out[a.symbol] = q.price
    return out


def _scan(db: Session) -> tuple[list[dict], bool]:
    """Oportunidades (iguais para todos os utilizadores), renovadas a cada 5 minutos."""
    if _SCAN.get("at", 0) > time.time() - 300:
        return _SCAN["data"], _SCAN["down"]
    sigs = {}
    for sg in pipeline.current_signals(db):
        if sg.asset_type == "crypto":
            v = pipeline.market_verdict(sg)
            sigs[sg.symbol] = v["signal"] if v.get("strength") == "forte" or v["signal"] == "SELL" else None
    try:
        from ..services.radar import moments

        mom = {k: v["score"] for k, v in moments(db, "short").items()}
    except Exception:  # noqa: BLE001
        mom = {}
    data = ct.scan(db, mom, sigs)
    down = ct.btc_down(db)
    ct.record_ideas(db, data)  # a app guarda as ideias para depois ver se teriam dado lucro
    db.commit()
    _SCAN.update(at=time.time(), data=data, down=down)
    return data, down


def _view(db: Session, user: User) -> dict:
    acc = ct.account(db, user.id)
    px = _prices(db)
    st = acc["settings"]
    eq = ct.equity(acc, px)
    free = round(acc["cash"] - ct.committed(acc), 2)
    data, down = _scan(db)
    active = {t["symbol"] for t in acc["trades"] if t["status"] in ("pending", "open")}
    max_open = 2 if down else 3
    n_active = len([t for t in acc["trades"] if t["status"] in ("pending", "open")])
    opps = []
    for p in data:
        if not p["ok"]:
            continue
        sz = ct.size(p, eq, max(0.0, free), st["risk_pct"])
        opps.append({**p, "size": sz, "orders": ct.orders(p, sz, st["quote"]), "active": p["symbol"] in active,
                     "grade": "Bom trade" if p["score"] >= 55 else "Possível, com risco" if p["score"] >= 45 else "Fraco"})
    positions = []
    for t in acc["trades"]:
        if t["status"] in ("pending", "open"):
            price = px.get(t["symbol"])
            plan_now = next((p for p in data if p["symbol"] == t["symbol"]), None)
            w = ct.watch(t, price)
            if t["status"] == "open" and plan_now and not plan_now["ok"] and plan_now.get("trend") == "queda" and w["tone"] in ("neutral", "warn"):
                w = {"tone": "warn", "text": "A análise piorou (tendência a descer). Se ainda não chegou ao 1.º lucro, considera vender e voltar para USDC."}
            unreal = round(t["open_qty"] * (price - t["entry"]), 2) if price and t["status"] == "open" else None
            positions.append({**t, "price": price, "watch": w, "unrealized": unreal,
                              "unrealized_pct": round((price / t["entry"] - 1) * 100, 2) if price and t["status"] == "open" else None})
    best = next((o for o in opps if not o["active"] and o["score"] >= 45 and not o["size"]["too_small"]), None)
    if free < 10:
        nxt = {"action": "invested", "text": "O dinheiro de trading está todo aplicado ou reservado em ordens."}
    elif n_active >= max_open:
        nxt = {"action": "hold", "text": f"{n_active} trades ativos: é o máximo{' com o mercado em queda' if down else ''}. Os USDC livres esperam que um feche."}
    elif best:
        nxt = {"action": "buy", "symbol": best["symbol"], "text": f"Próxima entrada: {best['symbol']} ({best['kind'].lower()}), nota {best['score']}."}
    else:
        nxt = {"action": "wait", "text": "Nenhuma entrada com vantagem agora: os USDC ficam parados (é uma posição, não uma perda de tempo)."}
    hist = [t for t in acc["trades"] if t["status"] in ("closed", "cancelled")][:40]
    return {"settings": st, "cash": round(acc["cash"], 2), "free": free, "equity": eq, "deposits": round(acc["deposits"], 2),
            "result": round(eq - acc["deposits"], 2), "result_pct": round((eq / acc["deposits"] - 1) * 100, 2) if acc["deposits"] else None,
            "market_down": down, "max_open": max_open, "opportunities": opps,
            "waiting": [{"symbol": p["symbol"], "why": p["why"], "trend": p.get("trend")} for p in data if not p["ok"]],
            "positions": positions, "history": hist, "stats": ct.stats(acc), "track": ct.track_record(db), "next": nxt,
            "fees": {"maker": ct.MAKER * 100, "taker": ct.TAKER * 100}}


@router.get("")
def get_ctrade(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ok(_view(db, user))


class SettingsIn(BaseModel):
    risk_pct: float | None = Field(default=None, ge=0.25, le=3)
    capital_usdc: float | None = Field(default=None, gt=0, le=10_000_000)


@router.post("/settings")
def set_settings(body: SettingsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = ct.account(db, user.id)
    if body.risk_pct is not None:
        acc["settings"]["risk_pct"] = body.risk_pct
    if body.capital_usdc is not None:
        if any(t["status"] in ("pending", "open", "closed") for t in acc["trades"]):
            raise HTTPException(400, "Já tens trades registados: usa «Depositar ou levantar» para mudar o dinheiro de trading.")
        acc["settings"]["capital_usdc"] = acc["cash"] = acc["deposits"] = body.capital_usdc
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))


class DepositIn(BaseModel):
    amount: float = Field(ge=-10_000_000, le=10_000_000)


@router.post("/deposit")
def deposit(body: DepositIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = ct.account(db, user.id)
    if body.amount < 0 and -body.amount > acc["cash"] - ct.committed(acc) + 1e-6:
        raise HTTPException(400, "Não há tantos USDC livres para levantar.")
    acc["cash"] = round(acc["cash"] + body.amount, 6)
    acc["deposits"] = round(acc["deposits"] + body.amount, 6)
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))


class OpenIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=20)


@router.post("/trades")
def open_trade(body: OpenIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """«Coloquei a ordem de compra»: guarda o trade com as ordens tal como a app as sugeriu."""
    acc = ct.account(db, user.id)
    data, _ = _scan(db)
    p = next((x for x in data if x["symbol"] == body.symbol.upper() and x["ok"]), None)
    if not p:
        raise HTTPException(400, "Esta cripto já não tem uma entrada com vantagem. Atualiza a página.")
    if any(t["symbol"] == p["symbol"] and t["status"] in ("pending", "open") for t in acc["trades"]):
        raise HTTPException(400, "Já tens um trade ativo nesta cripto.")
    free = acc["cash"] - ct.committed(acc)
    sz = ct.size(p, ct.equity(acc, _prices(db)), max(0.0, free), acc["settings"]["risk_pct"])
    if sz["too_small"] or sz["qty"] <= 0:
        raise HTTPException(400, "Não há USDC livres suficientes para esta ordem (mínimo cerca de 10 USDC).")
    ct.new_trade(acc, p, sz)
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))


class FillIn(BaseModel):
    leg: Literal["entry", "tp1", "tp2", "tp3", "stop", "manual"]
    price: float | None = Field(default=None, gt=0)
    qty: float | None = Field(default=None, gt=0)


def _trade(acc: dict, tid: str) -> dict:
    t = next((x for x in acc["trades"] if x["id"] == tid), None)
    if not t:
        raise HTTPException(404, "Trade não encontrado.")
    return t


@router.post("/trades/{tid}/fill")
def fill_trade(tid: str, body: FillIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = ct.account(db, user.id)
    t = _trade(acc, tid)
    if body.leg == "manual" and body.price is None:
        body.price = _prices(db).get(t["symbol"])
    try:
        ct.fill(acc, t, body.leg, body.price, body.qty)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))


@router.post("/trades/{tid}/cancel")
def cancel_trade(tid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = ct.account(db, user.id)
    try:
        ct.cancel(acc, _trade(acc, tid))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))


class StopIn(BaseModel):
    price: float = Field(gt=0)


@router.post("/trades/{tid}/stop")
def move_stop(tid: str, body: StopIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    acc = ct.account(db, user.id)
    t = _trade(acc, tid)
    if t["status"] != "open":
        raise HTTPException(400, "Só se muda o stop de um trade aberto.")
    t["stop"] = body.price
    t["events"].append({"at": ct._now().isoformat(), "what": f"Stop mudado para {body.price}"})
    ct.save(db, user.id, acc)
    db.commit()
    return ok(_view(db, user))
