"""Mexer nas tuas compras: juntar, corrigir, vender, apagar e desfazer. Um só sítio para todas, venham de onde vierem.

O engano mais fácil é escrever o total no campo do preço (700 € por cada Solana em vez de 700 € ao todo). Por isso cada preço é
comparado com o do mercado nesse dia, e a app avisa em vez de multiplicar.
"""
from __future__ import annotations

import copy
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, Transaction
from ..services.prices import get_state, set_state
from . import cerebro as B
from . import dados as D
from . import tec as T

FOLGA = 1.45  # um preço 45% acima ou abaixo do mercado desse dia é quase de certeza um engano


class Engano(ValueError):
    """Dados que não batem certo. Leva a sugestão para a página a mostrar num botão."""

    def __init__(self, texto: str, sugestao: dict | None = None):
        super().__init__(texto)
        self.sugestao = sugestao


def _em(sym: str, dia: str) -> float | None:
    r = D.FECHOS.get(sym) or []
    k = bisect_right(r, dia, key=lambda x: x[0])
    return r[k - 1][1] if k and (date.fromisoformat(dia) - date.fromisoformat(r[k - 1][0])).days <= 6 else None


def cambio(dia: str) -> float:
    return _em("EURUSD=X", dia) or D.eurusd()


def no_mercado(sym: str, dia: str) -> float | None:
    """Preço desse dia, em dólares. Hoje, o preço de agora."""
    return D.preco(sym) if dia >= date.today().isoformat() else _em(sym, dia)


def leitura(tx_preco: float, qtd: float, moeda: str, sym: str, dia: str) -> dict | None:
    """O preço registado é o total? Devolve a leitura certa, ou None se o registo já faz sentido."""
    ref = no_mercado(sym, dia)
    if not ref or not qtd:
        return None
    fx = cambio(dia) if moeda == "EUR" else 1.0
    ref_m = ref / fx  # na moeda do registo
    if 1 / FOLGA < tx_preco / ref_m < FOLGA:
        return None
    if 0.75 < tx_preco / (qtd * ref_m) < 1.33:  # quantidade × mercado dá o "preço": era o total
        return {"total": True, "unidade": tx_preco / qtd, "preco_dia": ref_m}
    return {"total": False, "unidade": None, "preco_dia": ref_m}


def _ops(db: Session, uid) -> dict:
    st = copy.deepcopy(get_state(db, f"ops:{uid}") or {})
    st.setdefault("items", [])
    return st


def _txs(db: Session, uid, sym: str) -> list[Transaction]:
    return list(db.scalars(select(Transaction).join(Asset, Asset.id == Transaction.asset_id).where(Transaction.user_id == uid, Asset.symbol == sym).order_by(Transaction.executed_at)))


def _guarda_desfazer(db: Session, uid, o_que: str, txs: list[Transaction] = ()) -> None:
    c = [k.name for k in Transaction.__table__.columns]
    set_state(db, f"v2desfaz:{uid}", {"em": time.time(), "o_que": o_que, "ops": get_state(db, f"ops:{uid}"), "nostop": get_state(db, f"nostop:{uid}"),
                                      "txs": [{k: (v.isoformat() if isinstance(v := getattr(t, k), datetime) else v) for k in c} for t in txs]})


def desfaz(db: Session, uid) -> str:
    x = get_state(db, f"v2desfaz:{uid}")
    if not x or time.time() - x["em"] > 900:
        raise Engano("Já passou muito tempo para desfazer.")
    set_state(db, f"ops:{uid}", x["ops"] or {"items": []})
    if x["nostop"]:
        set_state(db, f"nostop:{uid}", x["nostop"])
    for t in x["txs"]:
        if not db.get(Transaction, t["id"]):
            db.add(Transaction(**{k: (datetime.fromisoformat(v) if k in ("executed_at", "created_at") and v else v) for k, v in t.items()}))
    set_state(db, f"v2desfaz:{uid}", {"em": 0, "o_que": "", "ops": None, "nostop": None, "txs": []})
    return x["o_que"]


def plano_de(sym: str, preco: float) -> tuple[float, float, str]:
    """Preço de venda, limite e prazo pela regra da app, a partir do preço a que compraste."""
    a = B.avaliar(sym)
    if a:
        p = a["plano"]
        lim = min(p["limite"], preco * 0.995) if p["movel"] and p["limite"] < preco else preco * (1 + max(-0.35, min(-0.03, p["limite_pct"])))
        return preco * (1 + p["alvo_pct"]), lim, p["ate"]
    cr = D.tipo(sym) == "crypto"
    return preco * (1.2 if cr else 1.1), preco * (0.85 if cr else 0.9), (date.today() + timedelta(days=60)).isoformat()


def _valida(b: dict) -> dict:
    """Transforma o que escreveste em números certos, em dólares."""
    sym = b["sym"].strip().upper()
    if sym not in D.FECHOS:
        raise Engano(f"Não tenho os preços de {sym}, por isso não a consigo vigiar.")
    dia = b.get("dia") or date.today().isoformat()
    try:
        quando = date.fromisoformat(dia)
    except ValueError as e:
        raise Engano("Essa data não existe.") from e
    if quando > date.today():
        raise Engano("A data da compra não pode ser no futuro.")
    euros = float(b["euros"])
    if not 0 < euros <= 10_000_000:
        raise Engano("Diz quanto puseste ao todo, em euros.")
    ref, fx = no_mercado(sym, dia), cambio(dia)
    px = b.get("preco")
    if px:
        px = float(px) * (fx if b.get("moeda") == "EUR" else 1.0)
        if ref and not 1 / FOLGA < px / ref < FOLGA and not b.get("certeza"):
            m, r = ("€", ref / fx) if b.get("moeda") == "EUR" else ("$", ref)
            raise Engano(f"Escreveste {T.num(float(b['preco']))} {m} por cada {sym}, mas nesse dia valia perto de {T.num(r)} {m}. O preço é o de uma unidade, não o total.", {"preco": r})
    elif ref:
        px = ref
    else:
        raise Engano("Não tenho o preço desse dia. Escreve o preço a que compraste.")
    al, li, ate = plano_de(sym, px)
    conv = fx if b.get("moeda") == "EUR" else 1.0
    al, li = float(b["alvo"]) * conv if b.get("alvo") else al, float(b["limite"]) * conv if b.get("limite") else li
    if al <= px:
        raise Engano("O preço de venda tem de ficar acima do preço a que compraste.")
    if li >= px:
        raise Engano("O limite de perda tem de ficar abaixo do preço a que compraste.")
    so = D.tipo(sym) == "crypto" if b.get("so_lucro") is None else bool(b["so_lucro"])  # na cripto, a regra dele é nunca vender com prejuízo
    return {"so_lucro": so, "symbol": sym, "buy_symbol": sym, "type": D.tipo(sym), "currency": "USD", "entry": px, "amount": round(euros, 2), "target": al, "stop": li, "until": b.get("ate") or ate, "opened_at": f"{dia}T12:00:00+00:00"}


def junta(db: Session, uid, b: dict) -> dict:
    v = _valida(b)
    _guarda_desfazer(db, uid, f"Compra de {B.nome(v['symbol'])} registada")
    st = _ops(db, uid)
    op = {**v, "id": f"{int(time.time() * 1000)}", "status": "open", "setup": "v2", "horizon": "v2"}
    st["items"].append(op)
    set_state(db, f"ops:{uid}", st)
    return op


def _das_corretoras(db: Session, uid, sym: str) -> list[Transaction]:
    t = _txs(db, uid, sym)
    if not t:
        raise Engano("Já não encontro esse registo.")
    if any(x.side != "buy" for x in t):
        raise Engano("Este ativo tem compras e vendas antigas. Corrige-as uma a uma no registo completo.")
    return t


def corrige(db: Session, uid, origem: str, i: str, b: dict) -> dict:
    """Muda uma compra. Um registo antigo passa a compra vigiada, com preço de venda e limite."""
    if origem == "plano":
        st = _ops(db, uid)
        k = next((n for n, o in enumerate(st["items"]) if o["id"] == i and o.get("status") != "closed"), None)
        if k is None:
            raise Engano("Já não encontro essa compra.")
        v = _valida({**b, "sym": st["items"][k]["symbol"]})
        _guarda_desfazer(db, uid, f"{B.nome(v['symbol'])} corrigida")
        st["items"][k] = {**st["items"][k], **v, "buy_symbol": v["symbol"]}
        set_state(db, f"ops:{uid}", st)
        return st["items"][k]
    if origem == "carteira":
        t = _das_corretoras(db, uid, i)
        v = _valida({**b, "sym": b.get("sym") or i})
        _guarda_desfazer(db, uid, f"{B.nome(v['symbol'])} corrigida", t)
        for x in t:
            db.delete(x)
        st = _ops(db, uid)
        op = {**v, "id": f"{int(time.time() * 1000)}", "status": "open", "setup": "v2", "horizon": "v2"}
        st["items"].append(op)
        set_state(db, f"ops:{uid}", st)
        return op
    # conta em USDC: a mesma conta, com os números certos
    a = copy.deepcopy(get_state(db, f"nostop:{uid}") or {})
    p = next((x for x in a.get("positions") or [] if x["id"] == i), None)
    if not p:
        raise Engano("Já não encontro essa compra.")
    usdc, px = float(b["euros"]), float(b.get("preco") or p["entry"])
    al = float(b.get("alvo") or p["target"])
    ref = D.preco(p["symbol"])
    if ref and not 1 / 3 < px / ref < 3 and not b.get("certeza"):
        raise Engano(f"Escreveste {T.num(px)} USDC por cada {p['symbol']}, mas vale perto de {T.num(ref)}. O preço é o de uma unidade, não o total.", {"preco": ref})
    if al <= px:
        raise Engano("O preço de venda tem de ficar acima do preço a que compraste.")
    _guarda_desfazer(db, uid, f"{B.nome(p['symbol'])} corrigida")
    a["usdc"] = max(0.0, a.get("usdc", 0) + p["usdc"] - usdc)
    p.update(entry=px, usdc=usdc, qty=usdc / px, target=al)
    set_state(db, f"nostop:{uid}", a)
    return p


def vende(db: Session, uid, origem: str, i: str, preco: float | None, moeda: str, dia: str | None) -> dict:
    """Regista uma venda. Num registo antigo, passa primeiro a compra vigiada, para ficar tudo no mesmo histórico."""
    dia = dia or date.today().isoformat()
    st = _ops(db, uid)
    txs: list[Transaction] = []
    if origem == "carteira":
        txs = _das_corretoras(db, uid, i)
        x = de_registo(txs, i)
        o = {**_valida({"sym": i, "euros": x["euros"], "preco": x["entrada"], "moeda": "USD", "dia": x["dia"], "certeza": True}), "id": f"{int(time.time() * 1000)}", "status": "open", "setup": "v2", "horizon": "v2"}
        st["items"].append(o)
    else:
        o = next((o for o in st["items"] if o["id"] == i and o.get("status") != "closed"), None)
        if not o:
            raise Engano("Já não encontro essa compra.")
    ref = no_mercado(o["symbol"], dia)
    px = float(preco) * (cambio(dia) if moeda == "EUR" else 1.0) if preco else ref
    if not px:
        raise Engano("Escreve o preço a que vendeste.")
    if ref and not 1 / FOLGA < px / ref < FOLGA:
        raise Engano(f"Nesse dia, {o['symbol']} valia perto de {T.num(ref)} dólares. Confirma o preço de uma unidade.", {"preco": ref / (cambio(dia) if moeda == "EUR" else 1.0)})
    if dia < o["opened_at"][:10]:
        raise Engano("A venda não pode ser antes da compra.")
    _guarda_desfazer(db, uid, f"Venda de {B.nome(o['symbol'])} registada", txs)
    for x in txs:
        db.delete(x)
    o.update(exit_price=px, status="closed", closed_at=f"{dia}T{datetime.now(timezone.utc):%H:%M:%S}+00:00")
    set_state(db, f"ops:{uid}", st)
    return o


def apaga(db: Session, uid, origem: str, i: str) -> str:
    if origem == "plano":
        st = _ops(db, uid)
        o = next((o for o in st["items"] if o["id"] == i), None)
        if not o:
            raise Engano("Já não encontro essa compra.")
        _guarda_desfazer(db, uid, f"{B.nome(o['symbol'])} apagada")
        st["items"] = [x for x in st["items"] if x["id"] != i]
        set_state(db, f"ops:{uid}", st)
        return o["symbol"]
    if origem == "carteira":
        t = _txs(db, uid, i)
        if not t:
            raise Engano("Já não encontro esse registo.")
        _guarda_desfazer(db, uid, f"{B.nome(i)} apagada", t)
        for x in t:
            db.delete(x)
        return i
    a = copy.deepcopy(get_state(db, f"nostop:{uid}") or {})
    p = next((x for x in a.get("positions") or [] if x["id"] == i), None)
    if not p:
        raise Engano("Já não encontro essa compra.")
    _guarda_desfazer(db, uid, f"{B.nome(p['symbol'])} apagada")
    a["usdc"] = a.get("usdc", 0) + p["usdc"]
    a["positions"] = [x for x in a["positions"] if x["id"] != i]
    set_state(db, f"nostop:{uid}", a)
    return p["symbol"]


def de_registo(txs: list, sym: str) -> dict:
    """Lê os registos antigos de um ativo já com os totais trocados corrigidos: euros ao todo, preço médio em dólares e dia."""
    eur = usd = q = 0.0
    corr = None
    for t in txs:
        dia = t.executed_at.date().isoformat()
        x = leitura(t.price, t.quantity, t.currency, sym, dia)
        un = x["unidade"] if x and x["total"] else t.price
        if x:
            corr = {**x, "escrito": t.price, "moeda": t.currency, "quantidade": t.quantity}
        fx = cambio(dia)
        em_eur = un / (1.0 if t.currency == "EUR" else fx)
        eur += em_eur * t.quantity + (t.fee / (1.0 if t.currency == "EUR" else fx))
        usd += em_eur * fx * t.quantity
        q += t.quantity
    return {"euros": round(eur, 2), "entrada": usd / q if q else 0, "quantidade": q, "dia": min(t.executed_at for t in txs).date().isoformat(), "engano": corr}
