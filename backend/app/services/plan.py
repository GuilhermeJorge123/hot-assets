"""Plano de ação da carteira: o que fazer agora com cada posição e onde pôr o dinheiro.

- Oportunidades: os ativos (ações E criptomoedas, misturados) com sinal FORTE de compra nas últimas 24 h,
  ordenados pela certeza. Ficam de fora as ações de cêntimos e o que já está na carteira.
- Para cada posição: VENDER, TROCAR (vender e comprar uma oportunidade claramente melhor), COMPRAR MAIS ou MANTER.
  Quando a app manda vender ou trocar, sugere logo onde investir esse dinheiro.
- Dinheiro disponível: repartido pelas melhores oportunidades, sem pôr mais de 25% da carteira num só ativo.

Regras contra trocas a mais: só se sugere trocar quando a posição atual se inclina para vender e a oportunidade
tem sinal forte de compra com uma opinião conjunta pelo menos 45 pontos melhor.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Asset, Quote, Signal, utcnow
from . import eulistings, fxrates, markets, prices
from .pipeline import certainty, current_signals, lean

MAX_WEIGHT = 0.25
SWITCH_GAP = 45.0


def _reason(sig: Signal) -> str:
    rep = (sig.metrics or {}).get("report") or []
    concl = next((r["text"] for r in rep if r.get("id") == "conclusion"), None)
    if concl:
        return concl
    ag = (sig.metrics or {}).get("agents") or []
    return ag[-1]["summary"] if ag else (sig.main_reason or "")


def _listing(s: Session, sig: Signal, base: str, now: datetime) -> dict:
    """Onde comprar: a cotação europeia em euros quando existe (e a base é EUR), senão a principal."""
    a = prices.get_asset(s, sig.symbol)
    sym, asset = sig.symbol, a
    if base == "EUR" and a and a.asset_type != "crypto":
        eu = eulistings.eu_symbol(s, a.symbol)
        ea = prices.get_asset(s, eu) if eu else None
        if ea:
            sym, asset = eu, ea
    q = s.get(Quote, asset.id) if asset else None
    price = q.price if q else None
    try:
        fx = fxrates.rate(s, asset.currency, base) if asset else None
    except fxrates.FxUnavailable:
        fx = None
    return {"symbol": sym, "currency": asset.currency if asset else None, "price": price,
            "price_base": round(price * fx, 6) if price and fx else None,
            "market_state": markets.state(markets.exchange_code(sym, asset.asset_type if asset else "stock"), now)}


from .buyscore import compute as buy_score
from . import simple
from .profiles import describe

SHORT = {"news": "notícias", "value": "empresa", "potential": "potencial", "forecasts": "previsões", "chart": "gráfico", "market": "mercado",
         "insiders": "gestores a comprar", "derivatives": "futuros", "experts": "os melhores"}


def _short(r: dict) -> str:
    if r["key"] == "risk":
        return "risco " + (r["label"] or "").lower()
    if r["key"] == "value" and r["title"] == "A rede":
        return "rede"
    return SHORT.get(r["key"], r["title"].lower())


def opportunities(s: Session, base: str = "EUR", exclude: set[str] | None = None, limit: int = 5, horizon: str = "medium",
                  portfolio_value: float | None = None) -> list[dict]:
    exclude = exclude or set()
    now = utcnow()
    cutoff = now - timedelta(hours=get_settings().signal_ttl_hours)
    out = []
    for sg in current_signals(s):
        if sg.signal != "BUY" or sg.created_at < cutoff or sg.is_demo or sg.symbol in exclude:
            continue
        if sg.asset_type != "crypto" and (sg.ref_price or 0) < 1:
            continue
        a = prices.get_asset(s, sg.symbol)
        bs = buy_score(s, sg, horizon=horizon, portfolio_value=portfolio_value)
        if bs["score"] < 55:  # só o que a nota Hot Assets diz "Comprar" ou "Comprar aos poucos" (igual ao Radar)
            continue
        pl = bs.get("plan") or {}
        rows = simple.checklist(sg)
        fund = prices.get_state(s, f"fund:{sg.symbol}") or None
        about = describe(sg.symbol, (a.name if a else sg.symbol).split(",")[0], fund, sg.asset_type == "crypto")
        nm = (a.name if a else sg.symbol).split(",")[0].strip().rstrip(".")
        if about.startswith(nm + ". "):  # sem descrição própria: fica só com os factos (o nome já aparece ao lado)
            about = about[len(nm) + 2:]
        out.append({
            "symbol": sg.symbol, "name": a.name if a else sg.symbol, "asset_type": sg.asset_type,
            "pros": [_short(r) for r in rows if r["tone"] == "pos"], "cons": [_short(r) for r in rows if r["tone"] == "neg"],
            "about": about,
            "certainty": round(certainty(sg), 1), "composite": round(lean(sg), 1), "score": bs["score"],
            "levels": {"stop_pct": pl.get("stop_pct"), "target_pct": pl.get("target_pct"), "review": pl.get("review"),
                       "span": pl.get("span"), "stop_why": pl.get("stop_why"), "target_why": pl.get("target_why"),
                       "max_amount": pl.get("amount"), "defensive": pl.get("defensive"),
                       "entry_pct": round((pl["entry_max"] / pl["price"] - 1) * 100, 2) if pl.get("price") else None} if pl.get("available") else None,
            "pillars_for": (sg.components or {}).get("pillars_for") or [], "reason": _reason(sg),
            "signal_at": sg.created_at, "buy": _listing(s, sg, base, now),
        })
    out.sort(key=lambda x: (x["score"], x["certainty"]), reverse=True)
    return out[:limit]


def _cap(o: dict, pv: float) -> float:
    """Máximo a pôr num ativo: 25% da carteira e o montante do plano (perda máxima de 1–2% da carteira se a proteção for atingida)."""
    m = ((o.get("levels") or {}).get("max_amount")) or None
    return min(MAX_WEIGHT * pv, m) if m else MAX_WEIGHT * pv


def _alloc(cash: float, total: float, opps: list[dict], n: int = 3) -> list[dict]:
    """Reparte o dinheiro pelas melhores oportunidades (máx. 25% da carteira e o montante do plano em cada)."""
    picks = opps[:n]
    if cash <= 0 or not picks:
        return []
    pv = total + cash
    wsum = sum(p["certainty"] for p in picks) or 1
    out, left = [], cash
    for p in picks:
        amt = min(max(cash * p["certainty"] / wsum, 0), _cap(p, pv), left)
        if amt < 1:
            continue
        left -= amt
        px = p["buy"]["price_base"]
        out.append({**p, "amount": round(amt, 2), "units": round(amt / px, 6) if px else None})
    return out


def build(s: Session, data: dict, base: str, cash: float = 0.0, horizon: str = "medium", fractional: bool | None = None) -> dict:
    """data: resposta de /api/portfolio (posições com 'advice' e 'signal')."""
    open_pos = [p for p in data["positions"] if p["is_open"]]
    held = {p["symbol"] for p in open_pos} | {p.get("parent") for p in open_pos if p.get("parent")}
    pv = (data.get("total_value") or 0.0) + cash
    opps = opportunities(s, base, exclude=held, limit=8, horizon=horizon, portfolio_value=pv or None)
    freed = 0.0
    used: set[str] = set()
    total = data.get("total_value") or 0.0

    def fits(o: dict) -> bool:
        """Sem frações de ações, só entra o que dá para comprar pelo menos 1 ação dentro do montante máximo."""
        if fractional is not False or o["asset_type"] == "crypto":
            return True
        px = (o.get("buy") or {}).get("price_base")
        return bool(px) and px <= (_cap(o, pv) if pv else px)

    def next_opp(min_cert: float = 0.0):
        for o in opps:
            if o["symbol"] not in used and o["certainty"] >= min_cert and fits(o):
                used.add(o["symbol"])
                return o
        return None

    actions = []
    order = {"SELL": 0, "BUY_MORE": 2, "HOLD": 3}
    for p in sorted(open_pos, key=lambda x: order.get((x.get("advice") or {}).get("action"), 4)):
        adv = p.get("advice") or {"action": "HOLD", "reason": ""}
        value = p.get("value_base") or 0.0
        item = {"symbol": p["symbol"], "parent": p.get("parent"), "name": p.get("name"), "quantity": p["quantity"], "asset_type": p.get("asset_type"),
                "value": value, "pnl_pct": p.get("unrealized_pct"), "reason": adv.get("reason"),
                "stop_price": adv.get("stop_price"), "currency": p.get("currency"), "market_state": p.get("market_state"),
                "exit": p.get("exit"), "price": p.get("price")}
        lean_now = ((p.get("signal") or {}).get("view") or {}).get("lean")
        if adv["action"] == "SELL":
            rep = next_opp()
            item |= {"action": "SELL", "label": "Vender"}
            if rep:
                px = rep["buy"]["price_base"]
                amt = min(value, _cap(rep, pv)) if pv else value
                item["replacement"] = {**rep, "amount": round(amt, 2), "units": round(amt / px, 6) if px else None}
                item["leftover"] = round(value - amt, 2)
            else:
                item["leftover"] = round(value, 2)
            freed += item["leftover"]
            actions.append(item)
            continue
        if adv["action"] == "HOLD" and lean_now is not None and lean_now <= -10:
            best = next((o for o in opps if o["symbol"] not in used and fits(o)), None)
            if best and best["composite"] - lean_now >= SWITCH_GAP and best["certainty"] >= 45:
                used.add(best["symbol"])
                px = best["buy"]["price_base"]
                amt = min(value, _cap(best, pv)) if pv else value
                freed += value - amt
                item |= {"action": "SWITCH", "label": "Trocar",
                         "reason": f"Esta posição inclina-se para vender e há uma alternativa claramente melhor: {best['name']} "
                                   f"(opinião conjunta {best['composite']:+.0f} contra {lean_now:+.0f}).".replace("+", "+"),
                         "replacement": {**best, "amount": round(amt, 2), "units": round(amt / px, 6) if px else None},
                         "leftover": round(value - amt, 2)}
                actions.append(item)
                continue
        if adv["action"] == "BUY_MORE":
            room = max(0.0, MAX_WEIGHT * (total + cash) - value)
            item |= {"action": "BUY_MORE", "label": "Comprar mais", "amount": round(min(cash, room), 2) if cash else None, "room": round(room, 2)}
            actions.append(item)
            continue
        item |= {"action": "HOLD", "label": "Manter"}
        actions.append(item)
    cash_left = cash + freed - sum(a.get("amount") or 0 for a in actions if a["action"] == "BUY_MORE")
    cash_plan = _alloc(max(0.0, cash_left), total, [o for o in opps if o["symbol"] not in used and fits(o)])
    out = {"actions": actions, "opportunities": opps[:5], "cash": cash, "cash_plan": cash_plan,
           "summary": {k: sum(1 for a in actions if a["action"] == k) for k in ("SELL", "SWITCH", "BUY_MORE", "HOLD")},
           "generated_at": utcnow(), "horizon": horizon, "base": base, "fractional": fractional}
    out["steps"], out["headline"] = steps(out, base, fractional)
    out["totals"] = _totals(out["steps"], cash, base)
    return out


# ------------------------------------------------------------------ passos claros, por ordem
def _buy_step(o: dict, amount: float | None, base: str, kind: str = "buy", fractional: bool | None = None) -> dict:
    b = o.get("buy") or {}
    px, lv = b.get("price"), o.get("levels") or {}
    pxb = b.get("price_base")
    at = lambda pc: round(px * (1 + pc / 100), 6) if px and pc is not None else None  # noqa: E731
    units = amount / pxb if amount and pxb else None
    crypto = o.get("asset_type") == "crypto"
    whole = int(units) if units and not crypto and units >= 1 else None
    if fractional is False and not crypto and whole:
        amount, units = whole * pxb, float(whole)
    return {"kind": kind, "symbol": b.get("symbol") or o["symbol"], "analysis_symbol": o["symbol"], "name": o.get("name"),
            "asset_type": o.get("asset_type"), "amount": round(amount, 2) if amount else None,
            "units": round(units, 6) if units else None, "whole_units": whole,
            "whole_amount": round(whole * pxb, 2) if whole and pxb else None,
            "price": px, "price_base": pxb, "currency": b.get("currency"), "base": base, "score": o.get("score"),
            "why": o.get("reason"), "pros": o.get("pros") or [], "cons": o.get("cons") or [], "about": o.get("about"),
            "entry": at(lv.get("entry_pct")), "stop": at(lv.get("stop_pct")), "stop_pct": lv.get("stop_pct"),
            "target": at(lv.get("target_pct")), "target_pct": lv.get("target_pct"),
            "review": lv.get("review"), "span": lv.get("span"), "market_state": b.get("market_state"), "defensive": bool(lv.get("defensive"))}


def _totals(out: list[dict], cash: float, base: str) -> dict:
    """O plano em números: quanto se vende, quanto se compra, o dinheiro que sobra e como fica a carteira."""
    sell = sum(x.get("value") or 0 for x in out if x["kind"] == "sell")
    buys = [x for x in out if x["kind"] in ("buy", "buy_more")] + [x["then"] for x in out if x.get("then")]
    buy = sum(x.get("whole_amount") or x.get("amount") or 0 for x in buys)
    after: dict[str, dict] = {}
    for x in out:
        if x["kind"] in ("hold", "buy_more"):
            after[x["symbol"]] = {"symbol": x["symbol"], "value": x.get("value") or 0, "asset_type": x.get("asset_type"), "new": False}
    for x in buys:
        e = after.setdefault(x["symbol"], {"symbol": x["symbol"], "value": 0.0, "asset_type": x.get("asset_type"), "new": True})
        e["value"] += x.get("whole_amount") or x.get("amount") or 0
    cash_after = max(0.0, cash + sell - buy)
    total = sum(e["value"] for e in after.values()) + cash_after
    loss = gain = 0.0
    for x in out:
        if x["kind"] in ("hold", "buy_more"):
            loss += (x.get("value") or 0) * min(0.0, x.get("stop_pct") or 0) / 100
            gain += (x.get("value") or 0) * max(0.0, x.get("target_pct") or 0) / 100
    for x in buys:
        amt = x.get("whole_amount") or x.get("amount") or 0
        loss += amt * min(0.0, x.get("stop_pct") or 0) / 100
        gain += amt * max(0.0, x.get("target_pct") or 0) / 100
    alloc = sorted(after.values(), key=lambda e: -e["value"])
    for e in alloc:
        e["value"] = round(e["value"], 2)
        e["pct"] = round(e["value"] / total * 100, 1) if total else 0
    return {"base": base, "sell": round(sell, 2), "buy": round(buy, 2), "cash_now": round(cash, 2), "cash_after": round(cash_after, 2),
            "n_sell": sum(1 for x in out if x["kind"] == "sell"), "n_buy": len(buys), "n_hold": sum(1 for x in out if x["kind"] == "hold"),
            "total_after": round(total, 2), "max_loss": round(loss, 2), "max_gain": round(gain, 2),
            "max_loss_pct": round(loss / total * 100, 1) if total else None, "max_gain_pct": round(gain / total * 100, 1) if total else None,
            "after": alloc, "cash_pct": round(cash_after / total * 100, 1) if total else 0}


def steps(p: dict, base: str, fractional: bool | None = None) -> tuple[list[dict], str]:
    """O plano em passos: primeiro o que vender (e logo onde pôr esse dinheiro), depois as compras, depois o que manter."""
    out: list[dict] = []
    for a in p["actions"]:
        if a["action"] in ("SELL", "SWITCH"):
            rep = a.get("replacement")
            out.append({"kind": "sell", "symbol": a["symbol"], "analysis_symbol": a.get("parent") or a["symbol"], "name": a.get("name"), "asset_type": a.get("asset_type"),
                        "quantity": a["quantity"], "value": a["value"], "price": a.get("price"), "currency": a.get("currency"),
                        "base": base, "pnl_pct": a.get("pnl_pct"), "why": a.get("reason"), "market_state": a.get("market_state"),
                        "switch": a["action"] == "SWITCH", "leftover": a.get("leftover"),
                        "then": _buy_step(rep, rep.get("amount"), base, fractional=fractional) if rep else None})
    for a in p["actions"]:
        if a["action"] == "BUY_MORE":
            ex = a.get("exit") or {}
            out.append({"kind": "buy_more", "symbol": a["symbol"], "analysis_symbol": a.get("parent") or a["symbol"], "name": a.get("name"),
                        "asset_type": a.get("asset_type"), "value": a.get("value"), "quantity": a.get("quantity"),
                        "amount": a.get("amount"), "room": a.get("room"), "price": a.get("price"), "currency": a.get("currency"), "base": base,
                        "why": a.get("reason"), "market_state": a.get("market_state"),
                        "stop": ex.get("stop"), "stop_pct": ex.get("stop_pct"), "target": ex.get("target"), "target_pct": ex.get("target_pct")})
    for o in p.get("cash_plan") or []:
        out.append(_buy_step(o, o.get("amount"), base, fractional=fractional))
    for a in p["actions"]:
        if a["action"] == "HOLD":
            ex = a.get("exit") or {}
            out.append({"kind": "hold", "symbol": a["symbol"], "analysis_symbol": a.get("parent") or a["symbol"], "name": a.get("name"), "asset_type": a.get("asset_type"),
                        "quantity": a["quantity"], "value": a["value"], "price": a.get("price"), "currency": a.get("currency"), "base": base,
                        "pnl_pct": a.get("pnl_pct"), "why": a.get("reason"), "market_state": a.get("market_state"),
                        "stop": ex.get("stop") or a.get("stop_price"), "stop_pct": ex.get("stop_pct"),
                        "target": ex.get("target"), "target_pct": ex.get("target_pct"), "near": ex.get("near")})
    todo = [x for x in out if x["kind"] != "hold"]
    if todo:
        sells = [x["symbol"] for x in todo if x["kind"] == "sell"]
        buys = [x["then"]["symbol"] for x in todo if x.get("then")] + [x["symbol"] for x in todo if x["kind"] in ("buy", "buy_more")]

        def names(xs: list[str]) -> str:
            if len(xs) > 3:
                return f"{len(xs)} ativos"
            from .brands import say

            xs = [say(x) for x in xs]
            return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " e " + xs[-1]

        parts = ([f"vender {names(sells)}"] if sells else []) + ([f"comprar {names(buys)}"] if buys else [])
        head = "Agora: " + " e ".join(parts) + "."
    elif out:
        head = "Nada a fazer agora: mantém o que tens. Abaixo estão os preços em que deves vender."
    elif p.get("cash"):
        head = "Não há compras com sinal forte neste momento. Guarda o dinheiro: a app avisa quando surgir uma."
    else:
        head = "Indica quanto dinheiro tens para investir e a app diz onde o pôr."
    return out, head


# ------------------------------------------------------------------ simulador: "tenho X €, onde ponho?"
PROFILES = {
    "low": {"label": "Prudente", "deploy": 0.6, "min_score": 70, "max_share": 0.4,
            "why": "Investe 60% repartido pelos primeiros Hot Assets e guarda 40% para a próxima oportunidade."},
    "mid": {"label": "Equilibrado", "deploy": 0.85, "min_score": 60, "max_share": 0.5,
            "why": "Investe 85% repartido pelos primeiros Hot Assets e guarda 15% de reserva."},
    "high": {"label": "Arrojado", "deploy": 1.0, "min_score": 55, "max_share": 1.0,
             "why": "Investe 100% do valor numa só compra: a ação ou cripto que mais vezes chegou ao alvo de lucro no teste."},
}



REVIEW_DAYS = {"short": 14, "medium": 30, "long": 90}
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _d(d) -> str:
    return f"{d.day} {MESES[d.month - 1]}"


def _p(x: float | None, ccy: str | None) -> str:
    if x is None:
        return "—"
    dec = 2 if x >= 1 else 4 if x >= 0.01 else 8
    sym = {"USD": "US$", "EUR": "€", "GBP": "£"}.get(ccy or "", ccy or "")
    return f"{x:,.{dec}f}".replace(",", " ").replace(".", ",") + f" {sym}"


def _pc(x: float) -> str:
    return f"{x:+.1f}%".replace(".", ",").replace("-", "−")


def exit_plan(s: Session, st: dict, horizon: str = "medium") -> dict | None:
    """Quando vender, decidido no momento da compra (abordagem agressiva): entra com tudo e vende TUDO no alvo;
    vende tudo no stop; se nada acontecer até ao prazo, vende e espera pela próxima.
    Alvo, stop e prazo vêm das estratégias testadas no histórico, ajustados à volatilidade de cada ativo."""
    from datetime import date as _date, datetime as _dt, timedelta as _td, timezone as _tz

    from . import edge, hotday

    px = st.get("price")
    sym = st.get("analysis_symbol") or st.get("symbol")
    ed = _edge_for(s, sym)
    if not px:
        return None
    lv = None
    if ed:  # há uma estratégia testada a disparar neste ativo: usa o alvo e o stop dela
        lv = ed["levels"]
    else:
        a = s.scalar(select(Asset).where(Asset.symbol == sym))
        ft = hotday.features(hotday._bars(s, a.id), a.asset_type) if a else None
        if ft:
            lv = hotday.make_plan(px, ft, hotday.plan_rules(prices.get_state(s, edge.KEY) or {}, a.asset_type), _date.today(), a.asset_type)
    if lv:
        t_pct, s_pct = lv["take2_pct"], lv["stop_pct"]
        review = _date.fromisoformat(lv["until"])
    else:
        tgt, stop = st.get("target"), st.get("stop")
        if not tgt or not stop or tgt <= px:
            return None
        t_pct, s_pct = (tgt / px - 1) * 100, (stop / px - 1) * 100
        review = _date.today() + _td(days=REVIEW_DAYS.get(horizon, 30))
    tgt, stop = px * (1 + t_pct / 100), px * (1 + s_pct / 100)
    ccy = st.get("currency")
    amt = st.get("amount") or 0
    gain, loss = amt * t_pct / 100, amt * s_pct / 100
    earn = None
    if st.get("asset_type") != "crypto":
        f = prices.get_state(s, f"fund:{sym}") or {}
        ne = f.get("next_earnings")
        if ne:
            e_day = _dt.fromtimestamp(ne, tz=_tz.utc).date()
            if _date.today() <= e_day <= review:
                earn = e_day
    steps = [
        {"kind": "take", "price": round(tgt, 6), "pct": round(t_pct, 1), "share": 100, "gain": round(gain, 2),
         "text": f"Vende tudo a {_p(tgt, ccy)} ({_pc(t_pct)}): é o alvo de lucro."},
        {"kind": "stop", "price": round(stop, 6), "pct": round(s_pct, 1), "loss": round(loss, 2),
         "text": f"Se descer a {_p(stop, ccy)} ({_pc(s_pct)}), vende tudo: é a perda máxima aceite."},
        {"kind": "review", "date": review.isoformat(),
         "text": f"Se até {_d(review)} não chegar ao alvo nem ao stop, vende ao preço desse dia e espera pela próxima oportunidade."},
    ]
    if earn:
        steps.append({"kind": "earnings", "date": earn.isoformat(),
                      "text": f"Atenção: apresenta resultados a {_d(earn)}, antes do prazo. O preço pode saltar muito: decide antes se queres manter."})
    steps.append({"kind": "signal", "text": "Se a análise virar (sinal de venda forte), a Faísca avisa-te para vender antes do alvo."})
    proof = None
    if ed:
        pf = ed["proof"]
        proof = {"setup": ed["setup_label"], "n": pf["n"], "win": pf["win"], "mean": pf["mean"], "avg_days": pf["avg_days"]}
    return {"steps": steps, "take1": round(tgt, 6), "take2": round(tgt, 6), "target": round(tgt, 6), "stop": round(stop, 6), "review": review.isoformat(),
            "gain": round(gain, 2), "loss": round(loss, 2), "currency": ccy, "earnings": earn.isoformat() if earn else None, "proof": proof}


def _edge_for(s: Session, symbol: str | None) -> dict | None:
    if not symbol:
        return None
    for o in (prices.get_state(s, "edge_now") or {}).get("items") or []:
        if o["symbol"] == symbol:
            return o
    return None


def crypto_simulate(s: Session, base: str, amount: float, n: int, risk: str) -> dict:
    """Cripto no simulador: usa o motor de trading (entrada em ordem limite, lucros em escada, stop, em USDC)."""
    from . import ctrade, fxrates

    risk_pct = {"low": 0.5, "mid": 1.0, "high": 1.5}.get(risk, 1.0)
    try:
        usd = fxrates.rate(s, base, "USD")
    except Exception:  # noqa: BLE001
        usd = 1.0
    amount_usd = amount * usd
    try:
        from .radar import moments

        mom = {k: v["score"] for k, v in moments(s, "short").items()}
    except Exception:  # noqa: BLE001
        mom = {}
    sigs = {}
    for sg in current_signals(s):
        if sg.asset_type == "crypto":
            from .pipeline import market_verdict

            v = market_verdict(sg)
            sigs[sg.symbol] = v["signal"] if v.get("strength") == "forte" or v["signal"] == "SELL" else None
    setups = [x for x in ctrade.scan(s, mom, sigs) if x["ok"] and x["score"] >= 45]
    down = ctrade.btc_down(s)
    picks = setups[: max(1, min(n, 2 if down else 3))]
    steps, left = [], amount_usd
    for p in picks:
        sz = ctrade.size(p, amount_usd, left, risk_pct)
        if sz["too_small"]:
            continue
        left -= sz["cost"]
        eur = sz["cost"] / usd
        legs = sz["legs"]
        rv = (utcnow() + timedelta(hours=ctrade.ENTRY_HOURS + ctrade.REVIEW_HOURS)).date()
        ex_steps = [{"kind": "buy", "price": p["entry"], "pct": p["entry_gap_pct"],
                     "text": f"Compra com ordem limite a {ctrade.fp(p['entry'])} US$ ({ctrade.fpc(p['entry_gap_pct'])} do preço), válida 24 horas."}]
        for l in legs:
            ex_steps.append({"kind": "take", "price": l["price"], "pct": l["pct"], "share": round(l["qty"] / sz["qty"] * 100) if sz["qty"] else None,
                             "gain": round(l["profit"] / usd, 2),
                             "text": f"Vende {round(l['qty'] / sz['qty'] * 100) if sz['qty'] else 0}% a {ctrade.fp(l['price'])} US$ ({ctrade.fpc(l['pct'])})."
                                     + (" Depois sobe o stop para o preço de compra." if l["n"] == 1 else "")})
        ex_steps.append({"kind": "stop", "price": p["stop"], "pct": p["stop_pct"], "loss": round(-sz["max_loss"] / usd, 2),
                         "text": f"Stop-loss a {ctrade.fp(p['stop'])} US$ ({ctrade.fpc(p['stop_pct'])}): vende tudo."})
        ex_steps.append({"kind": "review", "date": rv.isoformat(), "text": f"Se até {_d(rv)} não chegar ao 1.º lucro, revê (trades de 1 a 3 dias)."})
        ex_steps.append({"kind": "usdc", "text": "Cada venda fica em USDC (nunca em euros). As ordens prontas a copiar estão no separador Trading."})
        steps.append({"kind": "buy", "symbol": p["symbol"], "analysis_symbol": p["symbol"], "name": p.get("name"), "asset_type": "crypto",
                      "amount": round(eur, 2), "units": sz["qty"], "price": p["price"], "currency": "USD", "base": base, "score": p["score"],
                      "why": f"{p['kind']}: relação lucro/risco {str(p['rr']).replace('.', ',')}.", "pros": [], "cons": [p["note"]] if p.get("note") else [],
                      "entry": p["entry"], "stop": p["stop"], "stop_pct": p["stop_pct"], "target": p["tps"][-1], "target_pct": p["tp_pcts"][-1],
                      "max_loss": round(-sz["max_loss"] / usd, 2), "max_gain": round(sz["max_profit"] / usd, 2), "engine": "trading",
                      "exit": {"steps": ex_steps, "gain": round(sz["max_profit"] / usd, 2), "loss": round(-sz["max_loss"] / usd, 2), "currency": "USD"}})
    invested = sum(x["amount"] for x in steps)
    for x in steps:
        x["share"] = round(x["amount"] / amount * 100, 1) if amount else None
    reserve = max(0.0, amount - invested)
    notes = [f"Cripto em modo trading: cada trade arrisca no máximo {str(risk_pct).replace('.', ',')}% do montante; o resto fica em USDC à espera de entradas."]
    if down:
        notes.append("O Bitcoin está em queda: no máximo 2 trades e metade do tamanho.")
    if not steps:
        notes.append("Nenhuma cripto tem agora uma entrada com vantagem: o dinheiro fica em USDC.")
    loss, gain = sum(x["max_loss"] for x in steps), sum(x["max_gain"] for x in steps)
    return {"amount": round(amount, 2), "n": n, "risk": risk, "profile": PROFILES.get(risk, PROFILES["mid"])["label"], "universe": "crypto",
            "base": base, "steps": steps, "invested": round(invested, 2), "reserve": round(reserve, 2),
            "reserve_pct": round(reserve / amount * 100, 1) if amount else 0, "max_loss": round(loss, 2), "max_gain": round(gain, 2),
            "max_loss_pct": round(loss / amount * 100, 1) if amount else None, "max_gain_pct": round(gain / amount * 100, 1) if amount else None,
            "mix": {"stock": 0, "crypto": round(invested, 2)}, "avg_score": round(sum(x["score"] for x in steps) / len(steps)) if steps else None,
            "defensive": down, "notes": notes, "available": len(setups), "generated_at": utcnow(), "reserve_label": "Reserva em USDC"}


def aggressive_simulate(s: Session, base: str, amount: float, universe: str = "all", fractional: bool | None = None,
                        market: str = "US", risk: str = "high", n: int = 1, held: set[str] | None = None, horizon: str = "short") -> dict:
    """Arrojado: 100% do valor na compra que, no teste fora da amostra, mais vezes chegou ao alvo de lucro.
    Considera ações e cripto (conforme o universo escolhido); na cripto só moedas com par USDC na Revolut X."""
    from . import edge as _edge

    from .eulistings import tradable_eu

    hzs = list(_edge.HORIZONS) if horizon == "any" else [horizon if horizon in _edge.HORIZONS else "short"]
    best: dict = {}
    for hz in hzs:  # "qualquer prazo": junta os três prazos e fica, para cada ativo, com o plano de nota mais alta
        for o in (prices.get_state(s, _edge.key_for("edge_now", hz)) or {}).get("items") or []:
            if o["symbol"] not in best or (o.get("score") or 0) > (best[o["symbol"]].get("score") or 0):
                best[o["symbol"]] = {**o, "horizon": hz}

    def _eu_ok(o):  # bolsa europeia: só ações com cotação em € numa bolsa principal (nunca bolsas regionais)
        e = o.get("eu") or {}
        return bool(e) and not e.get("fx") and tradable_eu(e.get("symbol"))

    items = [o for o in best.values()
             if (universe == "all" or o["type"] == universe)
             and (o["type"] != "crypto" or o.get("usdc"))
             and (o["type"] != "stock" or market != "EU" or _eu_ok(o))
             and o["symbol"] not in (held or set())]
    items.sort(key=lambda o: (o.get("score") or 0, o["proof"].get("hit") or 0, o["levels"]["stop_pct"]), reverse=True)  # igual aos Hot Assets: n.º 1 = nota mais alta
    prof = PROFILES.get(risk, PROFILES["high"])
    k = 1 if risk == "high" else max(1, min(n, 6))
    picks = items[:k]
    per = amount * prof["deploy"] / len(picks) if picks else 0.0
    notes = [prof["why"]]
    steps = []
    for o in picks:
        lv, pf = o["levels"], o["proof"]
        cur = o.get("currency") or "USD"
        if (o["type"] == "stock" and market == "EU" and o.get("eu")) or (o["type"] == "etf" and o.get("eu")):  # cotação europeia, em €
            e = o["eu"]
            lv = {**lv, "entry": e["entry"], "take2": e["take2"], "stop": e["stop"]}
            cur = "EUR"
        try:
            fx = fxrates.rate(s, base, cur)
        except Exception:  # noqa: BLE001
            fx = 1.0
        units = per * fx / lv["entry"] if lv["entry"] else None
        spend = per
        if units and o["type"] == "stock" and fractional is False:  # sem frações: só ações inteiras, o resto fica de fora
            units = float(int(units))
            spend = units * lv["entry"] / fx if fx else 0.0
            if not units:
                notes.append(f"Sem frações de ações, {o['symbol']} é cara demais para este montante.")
        t_pct, s_pct = lv["take2_pct"], lv["stop_pct"]
        gain, loss = spend * t_pct / 100, spend * s_pct / 100
        hit, sr = pf.get("hit"), pf.get("stop_rate")
        crypto = o["type"] == "crypto"
        until = date.fromisoformat(lv["until"]) if isinstance(lv["until"], str) else lv["until"]
        ex = [
            {"kind": "buy", "price": lv["entry"], "text": f"Compra com {_p(spend, base)} perto de {_p(lv['entry'], cur)}"
                                                         + (" (ordem limite na Revolut X, par com USDC)." if crypto else " (ordem limite).")},
            {"kind": "take", "price": round(lv["take2"], 8), "pct": t_pct, "share": 100, "gain": round(gain, 2),
             "text": f"Vende tudo a {_p(lv['take2'], cur)} ({_pc(t_pct)})" + (" para USDC." if crypto else ".")
                     + (f" No teste chegou ao alvo em {round(hit)}% dos casos." if hit is not None else "")},
            {"kind": "stop", "price": round(lv["stop"], 8), "pct": s_pct, "loss": round(loss, 2),
             "text": f"Se descer a {_p(lv['stop'], cur)} ({_pc(s_pct)}), vende tudo." + (f" Aconteceu em {round(sr)}% dos casos." if sr is not None else "")},
            {"kind": "review", "date": until.isoformat(),
             "text": f"Se até {_d(until)} não chegar ao alvo nem ao stop, vende ao preço desse dia" + (" para USDC" if crypto else "")
                     + " e espera pela próxima oportunidade."},
        ]
        if o.get("earnings"):
            ex.append({"kind": "earnings", "date": o["earnings"], "text": f"Atenção: apresenta resultados a {_d(date.fromisoformat(o['earnings']))}, antes do prazo."})
        proof = {"setup": o["setup_label"], "n": pf["n"], "win": pf["win"], "mean": pf["mean"], "avg_days": pf.get("avg_days")}
        steps.append({"kind": "buy", "symbol": o["eu"]["symbol"] if o.get("eu") and (o["type"] == "etf" or (market == "EU" and o["type"] == "stock")) else o["symbol"],
                      "horizon": o.get("horizon"), "etf_name": o.get("etf_name"),
                      "analysis_symbol": o["symbol"], "name": o.get("name") or o["symbol"], "asset_type": o["type"],
                      "amount": round(spend, 2), "units": units, "price": lv["entry"], "currency": cur, "base": base, "score": o.get("score"),
                      "why": f"{o['setup_label']}. No teste: chegou ao alvo em {round(hit or 0)}% dos casos, bateu no stop em {round(sr or 0)}%, "
                             f"em {pf['n']} casos recentes.",
                      "pros": [], "cons": [], "entry": lv["entry"], "stop": lv["stop"], "stop_pct": s_pct, "target": lv["take2"], "target_pct": t_pct,
                      "max_loss": round(loss, 2), "max_gain": round(gain, 2), "share": round(spend / amount * 100, 1) if amount else None,
                      "hit": hit, "stop_rate": sr, "summary": o.get("why"),
                      "exit": {"steps": ex, "gain": round(gain, 2), "loss": round(loss, 2), "currency": base, "proof": proof}})
    if picks and len(items) > len(picks):
        alt = ", ".join(f"{x['symbol']} ({round(x['proof'].get('hit') or 0)}%)" for x in items[len(picks):len(picks) + 3])
        notes.append(("Escolhida por ser a que mais vezes chegou ao alvo." if len(picks) == 1 else "Escolhidas por serem as que mais vezes chegaram ao alvo.")
                     + f" A seguir vinham: {alt}.")
    if picks and len(picks) < k:
        notes.append(f"Pediste {k} ativos, mas só {len(picks)} {'passa' if len(picks) == 1 else 'passam'} agora no teste do histórico.")
    if any(o["type"] == "crypto" for o in picks):
        notes.append("Cripto: o alvo é pequeno e o stop é largo. Ganha muitas vezes pouco; quando falha, perde mais de uma vez.")
    if not picks:
        what = {"stock": "nenhuma ação", "crypto": "nenhuma cripto com par USDC"}.get(universe, "nenhuma ação nem cripto")
        notes.append(f"Agora {what} passa no teste: o melhor é esperar pela próxima oportunidade.")
    steps = [x for x in steps if x["amount"] >= 1]
    invested = sum(x["amount"] for x in steps)
    gain = sum(x["max_gain"] for x in steps)
    loss = sum(x["max_loss"] for x in steps)
    return {"amount": round(amount, 2), "n": k, "risk": risk, "profile": prof["label"], "universe": universe, "base": base,
            "steps": steps, "invested": round(invested, 2), "reserve": round(amount - invested, 2),
            "reserve_pct": round((amount - invested) / amount * 100, 1) if amount else 0, "max_loss": round(loss, 2), "max_gain": round(gain, 2),
            "max_loss_pct": round(loss / amount * 100, 1) if amount else None, "max_gain_pct": round(gain / amount * 100, 1) if amount else None,
            "mix": {"stock": round(sum(x["amount"] for x in steps if x["asset_type"] == "stock"), 2),
                    "crypto": round(sum(x["amount"] for x in steps if x["asset_type"] == "crypto"), 2)},
            "avg_score": steps[0]["score"] if steps else None, "defensive": False, "notes": notes, "available": len(items),
            "generated_at": utcnow(), "aggressive": risk == "high", "reserve_label": "Reserva em USDC" if steps and steps[0]["asset_type"] == "crypto" else None}


def simulate(s: Session, base: str, amount: float, n: int = 3, risk: str = "mid", universe: str = "all",
             horizon: str = "medium", fractional: bool | None = None, held: set[str] | None = None, market: str = "US") -> dict:
    """Reparte um montante pelas melhores compras do momento, conforme o perfil, o número de ativos e o universo.
    Não guarda nada: é para experimentar antes de decidir."""
    prof = PROFILES.get(risk, PROFILES["mid"])
    n = max(1, min(6, int(n)))
    # todos os perfis usam a mesma lista: os Hot Assets testados no histórico (nunca uma nota que não passou no teste)
    return aggressive_simulate(s, base, amount, universe, fractional, market, risk, n, held, horizon)
    if universe == "crypto":
        return crypto_simulate(s, base, amount, n, risk)
    opps = opportunities(s, base, exclude=held or set(), limit=12, horizon=horizon, portfolio_value=amount)
    pool = [o for o in opps if (universe == "all" or o["asset_type"] == ("crypto" if universe == "crypto" else "stock"))
            and o["score"] >= prof["min_score"]]
    edge_items = [o for o in (prices.get_state(s, "edge_now") or {}).get("items") or [] if o["type"] == "stock"]
    edge_syms = {o["symbol"] for o in edge_items}
    pool.sort(key=lambda o: o["symbol"] in edge_syms, reverse=True)  # 1.º as que também têm estratégia testada a disparar
    skipped_frac = []
    if fractional is False:
        def one_share(o):
            px = (o.get("buy") or {}).get("price_base")
            return o["asset_type"] == "crypto" or (px and px <= amount * prof["deploy"] * prof["max_share"])
        skipped_frac = [o["symbol"] for o in pool if not one_share(o)]
        pool = [o for o in pool if one_share(o)]
    picks = pool[:n]
    defensive = any((o.get("levels") or {}).get("defensive") for o in picks)
    deploy = amount * prof["deploy"] * (0.7 if defensive else 1.0)
    notes = [prof["why"]]
    if defensive:
        notes.append(f"Modo defensivo: o mercado em geral está a cair, por isso investe-se 30% menos do que o normal e a reserva sobe para {round((1 - prof['deploy'] * 0.7) * 100)}%.")
    if picks and len(picks) < n:
        notes.append(f"Pediste {n} ativos, mas só {len(picks)} {'tem' if len(picks) == 1 else 'têm'} nota suficiente para o perfil {prof['label'].lower()}.")
    if skipped_frac:
        notes.append("Sem frações de ações, ficaram de fora por serem caras para este montante: " + ", ".join(skipped_frac[:4]) + ".")
    if not picks:
        notes.append("Não há agora compras com nota suficiente para este perfil. O dinheiro fica em reserva até surgirem.")
    # pesos pela nota (ao quadrado: as melhores levam mais), com limite por ativo para não concentrar
    w = {o["symbol"]: max(o["score"], 1) ** 2 for o in picks}
    tot = sum(w.values()) or 1
    cap = deploy * (max(prof["max_share"], 1 / len(picks)) if len(picks) > 1 else 1.0)
    alloc = {k: min(deploy * v / tot, cap) for k, v in w.items()}
    spare = deploy - sum(alloc.values())
    for _ in range(3):  # o que sobra do limite vai para os que ainda têm espaço
        room = [k for k in alloc if alloc[k] < cap - 0.01]
        if spare < 1 or not room:
            break
        add = spare / len(room)
        for k in room:
            inc = min(add, cap - alloc[k])
            alloc[k] += inc
            spare -= inc
    if fractional is False:  # só ações inteiras: arredonda para baixo e usa as sobras para comprar mais ações onde cabem
        left = deploy
        shares: dict[str, int] = {}
        for o in picks:
            px = (o.get("buy") or {}).get("price_base") or 0
            if o["asset_type"] == "crypto" or not px:
                left -= alloc[o["symbol"]]
                continue
            k = int(alloc[o["symbol"]] // px)
            if k == 0 and px <= min(left, cap * 1.2):
                k = 1
            shares[o["symbol"]] = k
            left -= k * px
        for _ in range(50):
            added = False
            for o in picks:
                px = (o.get("buy") or {}).get("price_base") or 0
                if o["symbol"] in shares and px and px <= left and (shares[o["symbol"]] + 1) * px <= cap * 1.2:
                    shares[o["symbol"]] += 1
                    left -= px
                    added = True
            if not added:
                break
        for o in picks:
            if o["symbol"] in shares:
                alloc[o["symbol"]] = shares[o["symbol"]] * ((o.get("buy") or {}).get("price_base") or 0)
    out_steps = []
    for o in picks:
        if alloc[o["symbol"]] < 1:
            notes.append(f"{(o.get('buy') or {}).get('symbol') or o['symbol']} ficou de fora: o montante não chega para 1 ação inteira.")
            continue
        st = _buy_step(o, alloc[o["symbol"]], base, fractional=fractional)
        amt = st.get("whole_amount") if fractional is False and st.get("whole_amount") else st["amount"]
        if not amt or amt < 1:
            continue
        st["amount"] = round(amt, 2)
        st["share"] = None
        st["max_loss"] = round(amt * min(0.0, st.get("stop_pct") or 0) / 100, 2)
        st["max_gain"] = round(amt * max(0.0, st.get("target_pct") or 0) / 100, 2)
        st["exit"] = exit_plan(s, st, horizon)
        if st["exit"]:
            st["max_gain"] = st["exit"]["gain"]  # metade no 1.º alvo, metade no final
            st["max_loss"] = st["exit"]["loss"]
        out_steps.append(st)
    invested = sum(x["amount"] for x in out_steps)
    if universe != "crypto" and edge_items and not any((x.get("exit") or {}).get("proof") for x in out_steps):
        b = edge_items[0]
        notes.append(f"A oportunidade técnica mais forte agora é {b['symbol']} ({b['setup_label'].lower()}), mas não entra aqui porque "
                     "a nota Hot Assets não chega para este perfil. Vê-a no topo do Radar.")
    for x in out_steps:
        x["share"] = round(x["amount"] / amount * 100, 1) if amount else None
    reserve = max(0.0, amount - invested)
    loss = sum(x["max_loss"] for x in out_steps)
    gain = sum(x["max_gain"] for x in out_steps)
    mix = {"stock": round(sum(x["amount"] for x in out_steps if x.get("asset_type") != "crypto"), 2),
           "crypto": round(sum(x["amount"] for x in out_steps if x.get("asset_type") == "crypto"), 2)}
    avg = round(sum((x.get("score") or 0) * x["amount"] for x in out_steps) / invested, 0) if invested else None
    return {"amount": round(amount, 2), "n": n, "risk": risk, "profile": prof["label"], "universe": universe, "base": base,
            "steps": out_steps, "invested": round(invested, 2), "reserve": round(reserve, 2),
            "reserve_pct": round(reserve / amount * 100, 1) if amount else 0, "max_loss": round(loss, 2), "max_gain": round(gain, 2),
            "max_loss_pct": round(loss / amount * 100, 1) if amount else None, "max_gain_pct": round(gain / amount * 100, 1) if amount else None,
            "mix": mix, "avg_score": avg, "defensive": defensive, "notes": notes,
            "available": len(pool), "generated_at": utcnow()}
