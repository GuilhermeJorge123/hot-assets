"""Trading sem stop na Revolut X (tudo em USDC): a conta, a melhor compra de agora e as posições à espera de lucro.
A app não dá ordens: diz exatamente o que fazer e regista o que o utilizador fez."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Asset, Quote, User
from ..security import current_user
from ..services import cryptoh, nostop
from ..services.prices import get_state, set_state
from .common import ok

router = APIRouter(prefix="/api/nostop", tags=["nostop"])
TAKER = 0.0009


def _key(uid: int) -> str:
    return f"nostop:{uid}"


def _acc(db: Session, uid: int) -> dict:
    a = get_state(db, _key(uid)) or {}
    a.setdefault("usdc", 0.0)
    a.setdefault("eur_in", 0.0)
    a.setdefault("usdc_in", 0.0)
    a.setdefault("parts", 3)
    a.setdefault("profile", "equilibrado")
    a.setdefault("positions", [])
    a.setdefault("history", [])
    return a


def _save(db: Session, uid: int, a: dict) -> None:
    set_state(db, _key(uid), a)
    db.commit()


def _price(db: Session, sym: str) -> float | None:
    a = db.scalar(select(Asset).where(Asset.symbol == sym, Asset.asset_type == "crypto"))
    if a:
        q = db.get(Quote, a.id)
        if q and q.price and not q.is_demo and q.provider_ts and (datetime.now(timezone.utc) - q.provider_ts.replace(tzinfo=timezone.utc)).total_seconds() < 3600:
            return q.price
    rows = cryptoh.load(sym)
    return rows[-1][4] if rows else None


def _fmt(x: float) -> str:
    import math

    d = 2 if x >= 1000 else 3 if x >= 10 else 4 if x >= 1 else min(12, max(5, -math.floor(math.log10(x)) + 4)) if x > 0 else 2
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


@router.get("")
def view(user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _acc(db, user.id)
    st = get_state(db, nostop.KEY) or {}
    nw = ((get_state(db, nostop.NOW_KEY) or {}).get("profiles") or {}).get(a["profile"]) or {}
    if not nw.get("items"):  # ainda não há avaliação neste formato (acabou de atualizar): faz já, em vez de esperar pelo próximo ciclo
        try:
            from ..services import cryptox

            syms = sorted(cryptox.usdc_set(db) | {"BTC"})
            if st.get("version") != nostop.VERSION:
                st = nostop.study(syms)
                set_state(db, nostop.KEY, st)
            allp = {pf: nostop.now(st, syms, pf) for pf in nostop.PROFILES}
            set_state(db, nostop.NOW_KEY, {"profiles": allp})
            db.commit()
            nw = allp.get(a["profile"]) or {}
        except Exception:  # noqa: BLE001
            nw = {}
    pos = []
    invested = 0.0
    for p in a["positions"]:
        px = _price(db, p["symbol"])
        val = p["qty"] * px if px else p["usdc"]
        invested += val
        held_h = (time.time() - p["at"]) / 3600
        prog = (px / p["entry"] - 1) * 100 if px else None
        odds = nostop.hold_odds(st, p["symbol"], prog or 0, p["target_pct"])
        if px and px >= p["target"]:
            tone, txt = "pos", f"Chegou ao alvo ({_fmt(p['target'])} USDC). Se a ordem limite não vendeu sozinha, vende já e regista a venda."
        elif prog is not None and prog < 0:
            tone = "watch"
            txt = (f"Está {abs(prog):.1f}% abaixo da compra. Sem stop, deixas estar: a ordem de venda a {_fmt(p['target'])} USDC fica à espera."
                   .replace(".", ",", 1))
            if odds:
                txt += f" No histórico desta moeda, {round(odds['p30d'])}% das compras chegaram ao alvo em 30 dias e {round(odds['p60d'])}% em 60."
        else:
            tone, txt = "neutral", f"A caminho do alvo ({_fmt(p['target'])} USDC). A ordem de venda limite faz o resto."
        pos.append({**p, "price": px, "value": val, "pl": val - p["usdc"], "pl_pct": prog, "held_hours": round(held_h, 1), "tone": tone, "text": txt})
    equity = a["usdc"] + invested
    realized = sum(h["pl"] for h in a["history"])
    best = (nw.get("items") or [])[:10]
    held = {p["symbol"] for p in a["positions"]}
    free_best = [b for b in best if b["symbol"] not in held]
    part = equity / max(1, a["parts"])
    amount = min(a["usdc"], part) if a["usdc"] >= 10 else 0.0
    if a["usdc_in"] <= 0:
        b0 = free_best[0] if free_best else None
        eurusd = None
        try:
            from ..services import fxrates

            eurusd = float(fxrates.rate(db, "EUR", "USD"))
        except Exception:  # noqa: BLE001
            pass
        txt = "A avaliar as moedas: a sugestão aparece daqui a um minuto."
        if b0:
            pe = f" a cerca de {_fmt(b0['buy'] / eurusd)} €" if eurusd else ""
            txt = (f"Compra agora {b0['symbol']} (par {b0['symbol']}/EUR, ordem limite{pe}). Lucro a tirar: +{b0['target_pct']:.2f}%".replace(".", ",")
                   + f" — ordem de venda limite no par {b0['symbol']}/USDC a {_fmt(b0['sell'])} USDC. Sem stop. "
                   "Regista a compra aqui: a partir daí vendes sempre para USDC e compras a seguinte com USDC.")
        nxt = {"action": "deposit", "symbol": b0["symbol"] if b0 else None, "target_pct": b0["target_pct"] if b0 else 1.0, "text": txt,
               "price_eur": (b0["buy"] / eurusd) if (b0 and eurusd) else None}
    elif any(p["tone"] == "pos" for p in pos):
        nxt = {"action": "sell", "text": "Há uma moeda no alvo: confirma a venda (ou vende) e regista-a. Depois a app diz a próxima compra."}
    elif amount >= 10 and free_best:
        b = free_best[0]
        nxt = {"action": "buy", "symbol": b["symbol"], "amount": round(amount, 2),
               "text": (f"Compra {b['symbol']} com {_fmt(amount)} USDC: ordem limite a {_fmt(b['buy'])} USDC. "
                        f"Lucro a tirar: +{b['target_pct']:.2f}%".replace(".", ",") + f" — ordem de venda limite a {_fmt(b['sell'])} USDC. Sem stop: só vende com lucro.")}
    else:
        nxt = {"action": "wait", "text": "O dinheiro está todo investido. As ordens de venda estão à espera do lucro: não há nada a fazer agora."}
    v2 = _v2({p["symbol"] for p in a["positions"]}, a, amount)
    if v2:
        nxt = v2["next"] if nxt["action"] != "sell" else nxt
        best = v2["best"]
    return ok({"usdc": a["usdc"], "eur_in": a["eur_in"], "usdc_in": a["usdc_in"], "parts": a["parts"], "profile": a["profile"],
               "profiles": nostop.PROFILE_PT, "equity": equity,
               "result": equity - a["usdc_in"] if a["usdc_in"] else 0.0, "realized": realized, "positions": pos,
               "history": a["history"][-30:][::-1], "best": best, "regime": nw.get("regime"), "at": nw.get("at"),
               "next": nxt, "part_amount": round(part, 2), "wins": len(a["history"])})


def _v2(tem: set[str], a: dict, amount: float) -> dict | None:
    """A sugestão desta conta é a mesma decisão que aparece no ecrã Agora: nunca há dois conselhos diferentes."""
    from ..v2 import ciclo, tec
    from ..v2 import dados as D

    lst = [x for x in ciclo.ESTADO.get("lista") or [] if x["tipo"] == "crypto"]
    if not lst:
        return None
    buys = [x for x in lst if x["decisao"] == "comprar" and x["sym"] not in tem]
    best = [{"symbol": x["sym"], "price": x["preco"], "score": x["nota"], "buy": x["preco"], "sell": x["plano"]["alvo"], "target_pct": round(x["plano"]["alvo_pct"] * 100, 2)} for x in buys]
    if not buys:
        g = (lst[0].get("gatilho") or {}).get("texto")
        tx = "Fica em USDC. Hoje nenhuma moeda passa em todas as condições." + (f" Volto a dizer Comprar quando {g}." if g else "")
        return {"next": {"action": "wait", "text": tx}, "best": []}
    b = buys[0]
    alvo = f"Vende tudo a {tec.num(b['plano']['alvo'])} USDC ({tec.pc(b['plano']['alvo_pct'])})"
    if b.get("contra"):
        alvo += ". É uma compra arriscada: nenhuma moeda passa hoje em tudo, e esta é das melhores do momento"
    if a["usdc_in"] <= 0:
        eu = D.eurusd()
        return {"best": best, "next": {"action": "deposit", "symbol": b["sym"], "target_pct": best[0]["target_pct"], "price_eur": b["preco"] / eu,
                                       "text": f"Compra {b['nome']} com euros, a cerca de {tec.num(b['preco'] / eu)} €. {alvo}. A partir daí ficas sempre em USDC."}}
    if amount >= 10:
        return {"best": best, "next": {"action": "buy", "symbol": b["sym"], "amount": round(amount, 2), "target_pct": best[0]["target_pct"],
                                       "text": f"Compra {b['nome']} com {tec.num(amount, 2)} USDC, a cerca de {tec.num(b['preco'])} USDC. {alvo}."}}
    return {"best": best, "next": {"action": "wait", "text": "O dinheiro está todo investido. As ordens de venda estão à espera do lucro: não há nada a fazer agora."}}


class DepositIn(BaseModel):
    eur: float = Field(ge=0, le=1e7)
    usdc: float = Field(gt=0, le=1e7)


@router.post("/deposit")
def deposit(body: DepositIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _acc(db, user.id)
    a["eur_in"] += body.eur
    a["usdc_in"] += body.usdc
    a["usdc"] += body.usdc
    _save(db, user.id, a)
    return ok({"usdc": a["usdc"]})


class PartsIn(BaseModel):
    parts: int | None = Field(default=None, ge=1, le=6)
    profile: str | None = Field(default=None, pattern="^(certo|equilibrado|lucro)$")


@router.post("/settings")
def settings(body: PartsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _acc(db, user.id)
    if body.parts:
        a["parts"] = body.parts
    if body.profile:
        a["profile"] = body.profile
    _save(db, user.id, a)
    return ok({"parts": a["parts"]})


class BuyIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    price: float = Field(gt=0)
    usdc: float = Field(gt=0)
    target_pct: float = Field(gt=0, le=50)
    maker: bool = True


@router.post("/buy")
def buy(body: BuyIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _acc(db, user.id)
    if body.usdc > a["usdc"] + 1e-6:
        raise HTTPException(400, f"Só tens {a['usdc']:.2f} USDC livres.")
    fee = 0.0 if body.maker else body.usdc * TAKER
    qty = (body.usdc - fee) / body.price
    sym = body.symbol.upper()
    a["usdc"] -= body.usdc
    a["positions"].append({"id": f"{int(time.time() * 1000)}", "symbol": sym, "entry": body.price, "qty": qty, "usdc": body.usdc,
                           "target_pct": body.target_pct, "target": body.price * (1 + body.target_pct / 100), "at": time.time()})
    _save(db, user.id, a)
    return ok({"usdc": a["usdc"]})


class BuyEurIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=12)
    price_eur: float = Field(gt=0)
    eur: float = Field(gt=0, le=1e7)
    target_pct: float = Field(gt=0, le=50)


@router.post("/buy_eur")
def buy_eur(body: BuyEurIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """1.ª compra feita diretamente com euros (par moeda/EUR): conta como entrada de dinheiro e a partir daí tudo é medido
    em USDC. A venda faz-se no par moeda/USDC, ao preço-alvo em USDC que a app indica."""
    from ..services import fxrates

    try:
        eurusd = float(fxrates.rate(db, "EUR", "USD"))
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Sem a taxa euro-dólar de agora: tenta daqui a um minuto.")
    a = _acc(db, user.id)
    usdc = body.eur * eurusd
    entry = body.price_eur * eurusd
    sym = body.symbol.upper()
    a["eur_in"] += body.eur
    a["usdc_in"] += usdc
    a["positions"].append({"id": f"{int(time.time() * 1000)}", "symbol": sym, "entry": entry, "qty": body.eur / body.price_eur, "usdc": usdc,
                           "target_pct": body.target_pct, "target": entry * (1 + body.target_pct / 100), "at": time.time(), "from_eur": True})
    _save(db, user.id, a)
    return ok({"target": entry * (1 + body.target_pct / 100), "eurusd": eurusd})


class SellIn(BaseModel):
    price: float = Field(gt=0)
    maker: bool = True


@router.post("/sell/{pid}")
def sell(pid: str, body: SellIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = _acc(db, user.id)
    p = next((x for x in a["positions"] if x["id"] == pid), None)
    if not p:
        raise HTTPException(404, "Posição não encontrada.")
    gross = p["qty"] * body.price
    got = gross - (0.0 if body.maker else gross * TAKER)
    a["usdc"] += got
    a["positions"] = [x for x in a["positions"] if x["id"] != pid]
    a["history"].append({"symbol": p["symbol"], "entry": p["entry"], "exit": body.price, "usdc": p["usdc"], "got": got, "pl": got - p["usdc"],
                         "pl_pct": (got / p["usdc"] - 1) * 100, "hours": round((time.time() - p["at"]) / 3600, 1),
                         "closed": datetime.now(timezone.utc).isoformat()})
    _save(db, user.id, a)
    return ok({"usdc": a["usdc"]})


@router.delete("/{pid}")
def remove(pid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Apaga um registo feito por engano (devolve os USDC)."""
    a = _acc(db, user.id)
    p = next((x for x in a["positions"] if x["id"] == pid), None)
    if p:
        a["usdc"] += p["usdc"]
        a["positions"] = [x for x in a["positions"] if x["id"] != pid]
        _save(db, user.id, a)
    return ok({"usdc": a["usdc"]})
