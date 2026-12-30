"""Melhor oportunidade agora: estratégias técnicas validadas no histórico, com alvos de lucro e stop."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import current_user
from ..services import edge
from ..services.prices import get_state
from .common import ok

router = APIRouter(prefix="/api/edge", tags=["edge"])


def _setups(stats: dict) -> list[dict]:
    out = []
    for k, v in (stats.get("setups") or {}).items():
        out.append({"key": k, "type": v["type"], "label": edge.SETUPS[v["setup"]][0], "active": v["active"],
                    "test": v["test"], "train": v["train"], "base": v["base_test"]["mean"], "excess": v["excess"],
                    "k1": v["k1"], "k2": v["k2"], "stop": v["stop"], "hold": v["hold"], "avg_days": v["avg_days"],
                    "folds": v.get("folds"), "folds_good": v.get("folds_good")})
    out.sort(key=lambda x: (x["active"], x["test"]["mean"]), reverse=True)
    return out


def _universe(db) -> dict:
    from ..services import cryptox

    u = get_state(db, cryptox.UNIVERSE) or {}
    return {"coins": len(u.get("bases") or []), "tested": len(u.get("tested") or []), "usdc": u.get("usdc") or [],
            "no_history": len(u.get("no_history") or [])}


@router.get("")
def get_edge(kind: str = "all", usdc_only: bool = False, horizon: str = "short",
             user: User = Depends(current_user), db: Session = Depends(get_db)):
    any_h = horizon == "any"  # top de todos os prazos: para cada ativo fica o plano de nota mais alta
    horizon = horizon if horizon in edge.HORIZONS else "short"
    stats = get_state(db, edge.key_for(edge.KEY, horizon)) or {}
    now = get_state(db, edge.key_for(edge.NOW, horizon)) or {}
    if any_h:
        best: dict = {}
        held: list = []
        for h in edge.HORIZONS:
            st_h = get_state(db, edge.key_for(edge.NOW, h)) or {}
            held += [x for x in (st_h.get("held_back") or []) if x not in held]
            for o in st_h.get("items") or []:
                if o["symbol"] not in best or (o.get("score") or 0) > (best[o["symbol"]].get("score") or 0):
                    best[o["symbol"]] = {**o, "horizon": h}
        now = {"items": sorted(best.values(), key=lambda o: (o.get("score") or 0, (o.get("proof") or {}).get("hit") or 0), reverse=True),
               "held_back": held}
    all_items = [o for o in (now.get("items") or []) if kind == "all" or o["type"] == kind]
    items = [o for o in all_items if o["type"] != "crypto" or not usdc_only or o.get("usdc")]
    # na hora: só conta como "bolsa europeia" a Xetra e as bolsas principais; e o que a Trading 212 tem de facto
    from ..services import t212
    from ..services.eulistings import tradable_eu

    try:
        tix = t212.index()
    except Exception:  # noqa: BLE001
        tix = None
    fixed = []
    for o in items:
        if o["type"] == "stock":
            o = dict(o)
            e = o.get("eu")
            if e and not e.get("fx") and not tradable_eu(e.get("symbol")):
                o["eu"] = {**e, "symbol": o["symbol"], "fx": True}  # bolsa regional (ex.: Frankfurt): não conta
            if tix is not None:
                v = tix.get(o["symbol"].upper())
                o["t212"] = {"available": bool(v), "eur": bool(v and v["eur"]), "eur_ticker": v["eur"] if v else None,
                             "name": (v or {}).get("name")}
        fixed.append(o)
    items = fixed
    from ..services import fxrates
    from .portfolio import _cash

    fx = {}
    for o in items[:12]:
        c = o.get("currency") or "USD"
        if c not in fx:
            try:
                fx[c] = fxrates.rate(db, c, "EUR")
            except Exception:  # noqa: BLE001
                fx[c] = None
    active = {k.split(":")[0] for k, v in (stats.get("setups") or {}).items() if v.get("active")}
    return ok({"horizon": horizon, "horizon_label": edge.HORIZON_PT[horizon], "ready": bool(stats.get("setups")), "tested_at": stats.get("at"), "scanned_at": now.get("at"), "cutoff": stats.get("cutoff"),
               "best": items[0] if items else None, "items": items[:40], "t212": tix is not None, "count": len(items), "count_all": len(all_items),
               "universe": _universe(db) if kind == "crypto" else None,
               "held_back": (now.get("held_back") or []) if kind in ("all", "stock") else [],
               "active_types": sorted(active), "setups": _setups(stats), "track": edge.track_summary(db),
               "fx_eur": fx, "cash": _cash(db, user)})


@router.get("/asset/{symbol}")
def get_asset_edge(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ok(edge.asset_view(db, symbol.upper()))


@router.get("/ta/now")
def ta_now(horizon: str = "short", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Análise técnica de agora (índices, cripto e Hot Assets) com uma conclusão igual à dos Hot Assets."""
    from ..services import ta

    return ok(ta.overview(db, horizon))


@router.get("/ta/asset/{symbol}")
def ta_asset(symbol: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services import ta

    from ..services.decision import hot_index

    r = ta.reading(db, symbol.upper())
    if r is None:
        raise HTTPException(404, "Sem histórico suficiente para a análise técnica.")
    hot = next(((h, x) for h in edge.HORIZONS if (x := hot_index(db, h).get(r["symbol"])) and x.get("item")), None)
    if hot:  # coerente com os Hot Assets
        caution = " Hoje ainda está a cair com força: usa ordem limite." if r["tone"] == "warn" else ""
        r["tone"], r["verdict"] = "good", f"Hot Asset ({ {'short': 'curto', 'medium': 'médio', 'long': 'longo'}[hot[0]] } prazo): sinal testado ativo.{caution}"
    elif r["tone"] == "good":
        r["tone"], r["verdict"] = "wait", r["verdict"] + ", mas agora não passa no teste das estratégias (não é Hot Asset)"
    return ok(r)


@router.get("/rapido")
def rapido(kind: str = "all", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Todas as compras rápidas avaliadas agora (nota de 0 a 100), incluindo as que não passam e porquê."""
    st = get_state(db, "quick_all") or {}
    # os Hot Assets de curto prazo (estratégias testadas) mantêm a sua nota e o seu plano: uma só nota por ativo
    hot = {o["symbol"]: o for o in (get_state(db, edge.key_for(edge.NOW, "short")) or {}).get("items") or []}
    items = []
    for x in st.get("items") or []:
        o = hot.get(x["symbol"])
        if o:
            x = {**x, "score": o.get("score"), "ok": True, "hit": (o.get("proof") or {}).get("hit"), "mean": (o.get("proof") or {}).get("mean"),
                 "days": (o.get("proof") or {}).get("days_to_target"), "take2_pct": o["levels"]["take2_pct"], "stop_pct": o["levels"]["stop_pct"],
                 "situation": o.get("setup_why") or x.get("situation"), "reason": f"Hot Asset: {o.get('setup_label')} (sinal testado, com lucro no total)."}
        items.append(x)
    for sym, o in hot.items():
        if not any(x["symbol"] == sym for x in items):
            items.append({"symbol": sym, "type": o["type"], "price": o["levels"]["entry"], "score": o.get("score"), "ok": True,
                          "hit": (o.get("proof") or {}).get("hit"), "mean": (o.get("proof") or {}).get("mean"),
                          "days": (o.get("proof") or {}).get("days_to_target"), "take2_pct": o["levels"]["take2_pct"],
                          "stop_pct": o["levels"]["stop_pct"], "situation": o.get("setup_why"),
                          "reason": f"Hot Asset: {o.get('setup_label')} (sinal testado, com lucro no total)."})
    items = [x for x in items if kind == "all" or x["type"] == kind]
    items.sort(key=lambda r: (r.get("score") or 0, r.get("hit") or 0), reverse=True)
    return ok({"at": st.get("at"), "count": st.get("count", 0), "items": items[:40]})


@router.get("/best2")
def best_two(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Sempre UMA ação (ou ETF) e UMA cripto: a melhor de agora para um lucro pequeno e rápido.
    1.º um Hot Asset de curto prazo (passa no teste); se não houver, a de nota mais alta da avaliação rápida de todos
    os ativos (não passa no teste: vai marcada, com os números)."""
    from datetime import date as _date

    short = (get_state(db, edge.key_for(edge.NOW, "short")) or {}).get("items") or []
    qa = (get_state(db, "quick_all") or {}).get("items") or []

    def pick(types: tuple[str, ...]) -> dict | None:
        o = next((x for x in short if x["type"] in types and (x["type"] != "crypto" or x.get("usdc"))), None)
        if o:
            lv, pf, e = o["levels"], o.get("proof") or {}, o.get("eu") or {}
            return {"symbol": o["symbol"], "type": o["type"], "ok": True, "score": o.get("score"), "hit": pf.get("hit"),
                    "mean": pf.get("mean"), "days": pf.get("days_to_target"), "take2_pct": lv["take2_pct"], "stop_pct": lv["stop_pct"],
                    "entry": lv["entry"], "until": lv["until"], "currency": o.get("currency") or "USD",
                    "buy": e.get("symbol") if e and not e.get("fx") else o["symbol"], "buy_entry": e.get("entry") if e and not e.get("fx") else None,
                    "etf_name": o.get("etf_name"), "why": (o.get("why") or {}).get("head") or o.get("setup_why"),
                    "reason": "Passa no teste: acerta muito e dá lucro no total, já com custos."}
        r = next((x for x in qa if x["type"] in types and x.get("hit") is not None), None)
        if not r:
            return None
        hold = 5
        until = edge._add_sessions(_date.today(), hold, r["type"]).isoformat()
        return {"symbol": r["symbol"], "type": r["type"], "ok": False, "score": r["score"], "hit": r.get("hit"), "mean": r.get("mean"),
                "days": r.get("days"), "take2_pct": r.get("take2_pct"), "stop_pct": r.get("stop_pct"), "entry": r.get("price"),
                "until": until, "currency": "USD", "buy": r["symbol"], "buy_entry": None, "etf_name": None,
                "why": r.get("situation"), "reason": r.get("reason")}

    crypto = None
    ns = ((((get_state(db, "nostop_now") or {}).get("profiles") or {}).get(
        (get_state(db, f"nostop:{user.id}") or {}).get("profile") or "equilibrado") or {}).get("items") or [])
    if ns:  # cripto: o modo do utilizador é sem stop (só vende com lucro), em USDC na Revolut X
        b = ns[0]
        crypto = {"symbol": b["symbol"], "type": "crypto", "ok": b["score"] >= 65, "score": b["score"], "hit": b["p7d"], "mean": None,
                  "days": None, "hours": b["median_hours"], "max_hours": None, "take2_pct": b["target_pct"], "stop_pct": None,
                  "entry": b["buy"], "until": "", "currency": "USDC", "buy": b["symbol"], "buy_entry": None, "etf_name": None, "nostop": True,
                  "why": f"Sem stop: chegou ao alvo em {round(b['p24'])}% das vezes em 24 horas e {round(b['p7d'])}% em 7 dias. "
                         f"Em {round(b['miss60'])}% ficou preso mais de 60 dias.",
                  "reason": None}
    if not crypto:
        crypto = pick(("crypto",))
    if not crypto or not crypto["ok"] and not crypto.get("nostop"):  # cripto: o motor de velas de 1 hora (stops mais curtos, em USDC) dá a melhor de agora
        from ..services import cryptoh

        h1 = ((get_state(db, cryptoh.NOW_KEY) or {}).get("items") or [])
        r = next((x for x in h1 if x.get("hit") is not None), None)
        if r:
            crypto = {"symbol": r["symbol"], "type": "crypto", "ok": bool(r["ok"]), "score": r["score"], "hit": r.get("hit"), "mean": r.get("mean"),
                      "days": None, "hours": r.get("hours_to_target"), "max_hours": r.get("hours"), "take2_pct": r.get("target_pct"),
                      "stop_pct": r.get("stop_pct"), "entry": r.get("buy"), "until": r.get("until"), "currency": "USDC", "buy": r["symbol"],
                      "buy_entry": None, "etf_name": None, "why": r.get("situation"), "reason": r.get("reason")}
    return ok({"stock": pick(("stock", "etf")), "crypto": crypto})


@router.get("/crypto_h1")
def crypto_h1(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Cripto em velas de 1 hora (Revolut X, USDC): todas as moedas avaliadas agora, da melhor para a pior."""
    from ..services import cryptoh

    st = get_state(db, cryptoh.NOW_KEY) or {}
    stats = get_state(db, cryptoh.KEY) or {}
    sits = stats.get("situations") or {}
    up = [v for v in sits.values() if (v.get("regime") or {}).get("up") and v["regime"]["up"]["mean"] > 0]
    return ok({"at": st.get("at"), "regime": st.get("regime"), "items": (st.get("items") or [])[:25],
               "tested_at": stats.get("at"), "since": stats.get("cut"), "active": sum(1 for v in sits.values() if v.get("active")),
               "situations": len(sits), "good_when_up": len(up)})
