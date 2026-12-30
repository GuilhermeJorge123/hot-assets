"""Análise técnica de agora, em linguagem simples: tendência longa, movimento recente, se está vendido/comprado em
excesso, suportes e volume. Serve a página inicial (visão do mercado) e a ficha de cada ativo.

A conclusão nunca contradiz os Hot Assets: só aponta para comprar um ativo que esteja lá (decision.py).
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, PriceBar, Quote

MARKET = ["SPY", "QQQ", "BTC", "ETH", "SOL"]


def _n(x: float, d: int = 2) -> str:
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def _p(x: float) -> str:
    return f"{x:+.1f}%".replace(".", ",")


def _sma(x: list[float], n: int) -> float | None:
    return sum(x[-n:]) / n if len(x) >= n else None


def _rsi(x: list[float], n: int) -> float | None:
    if len(x) <= n:
        return None
    g = l_ = 0.0
    for i in range(len(x) - n, len(x)):
        d = x[i] - x[i - 1]
        g += max(d, 0)
        l_ += max(-d, 0)
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def _bars(s: Session, sym: str) -> tuple[Asset | None, list[tuple], float | None]:
    a = s.scalar(select(Asset).where(Asset.symbol == sym))
    if not a:
        return None, [], None
    rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                     .where(PriceBar.asset_id == a.id, PriceBar.interval == "1day").order_by(PriceBar.ts.desc()).limit(300)).all()
    rows = [r for r in reversed(rows) if r[2] and r[3] and r[4]]
    q = s.get(Quote, a.id)
    px = q.price if q and q.price and not q.is_demo else None
    return a, rows, px


def reading(s: Session, sym: str) -> dict | None:
    a, rows, px = _bars(s, sym)
    if not a or len(rows) < 60:
        return None
    cl = [r[4] for r in rows]
    hi = [r[2] for r in rows]
    lo = [r[3] for r in rows]
    vol = [r[5] or 0 for r in rows]
    if px and abs(px / cl[-1] - 1) < 0.25:
        if rows[-1][0].date() < datetime.now(timezone.utc).date():
            cl.append(px); hi.append(max(px, cl[-2])); lo.append(min(px, cl[-2])); vol.append(0)
        else:
            cl[-1] = px; hi[-1] = max(hi[-1], px); lo[-1] = min(lo[-1], px)
    c = cl[-1]
    tr = [max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])) for i in range(len(cl) - 14, len(cl))]
    atr = sum(tr) / 14 / c * 100
    s20, s50, s200 = _sma(cl, 20), _sma(cl, 50), _sma(cl, 200)
    r2, r14 = _rsi(cl, 2), _rsi(cl, 14)
    ch = lambda n: round((c / cl[-1 - n] - 1) * 100, 1) if len(cl) > n else None  # noqa: E731
    d1, d5, d20 = ch(1), ch(5), ch(20)
    avgv = sum(vol[-21:-1]) / 20 if len(vol) > 21 else 0
    vr = round(vol[-2] / avgv, 1) if avgv and vol[-2] else None  # volume da última sessão fechada
    up = bool(s200 and c > s200)
    lo20, hi20 = min(lo[-20:]), max(hi[-20:])
    hi252 = max(hi[-252:])
    # leitura simples (a mesma lógica das estratégias testadas)
    if r2 is not None and r2 <= 10 and up and (d1 or 0) > -1.5:
        tone, verdict = "good", "Queda dentro de uma subida: costuma ressaltar"
    elif r2 is not None and r2 <= 10 and up:
        tone, verdict = "warn", "Muito vendida, mas ainda a cair com força: esperar que pare"
    elif r2 is not None and r2 >= 90 and up:
        tone, verdict = "late", "Já subiu nos últimos dias: para lucro rápido chega tarde"
    elif not up and s50 and c < s50:
        tone, verdict = "bad", "Tendência de queda: os ressaltos costumam ser curtos"
    elif r2 is not None and r2 >= 90:
        tone, verdict = "late", "Ressalto dentro de uma descida: cuidado"
    else:
        tone, verdict = "wait", "A meio, sem sinal claro"
    pts = []
    if s200:
        pts.append(f"Tendência longa {'a subir' if up else 'a descer'}: o preço está {_n(abs((c / s200 - 1) * 100), 1)}% "
                   f"{'acima' if up else 'abaixo'} da média dos últimos 200 dias ({_n(s200)}).")
    if d5 is not None and d20 is not None:
        pts.append(f"Movimento recente: {_p(d5)} em 5 dias e {_p(d20)} em 20 dias.")
    if r2 is not None:
        pts.append("No curto prazo está " + ("muito vendida (costuma ressaltar)" if r2 <= 10 else "muito comprada (costuma parar ou recuar)"
                                             if r2 >= 90 else "a meio") + f" (RSI de 2 dias: {round(r2)}).")
    pts.append(f"Suporte das últimas 4 semanas em {_n(lo20)}; resistência em {_n(hi20)}; máximo de 1 ano em {_n(hi252)}.")
    if vr is not None:
        pts.append(f"Volume da última sessão: {round(vr * 100)}% do normal" + (" (pouco interesse)." if vr < 0.7 else " (muito interesse)." if vr > 1.5 else "."))
    pts.append(f"Variação normal num dia: cerca de {_n(atr, 1)}%.")
    return {"symbol": sym, "type": a.asset_type, "name": a.name, "currency": a.currency, "price": round(c, 6),
            "d1": d1, "d5": d5, "d20": d20, "sma20": s20, "sma50": s50, "sma200": s200, "rsi2": round(r2) if r2 is not None else None,
            "rsi14": round(r14) if r14 is not None else None, "atr_pct": round(atr, 1), "lo20": lo20, "hi20": hi20, "hi252": hi252,
            "volume_ratio": vr, "trend_up": up, "tone": tone, "verdict": verdict, "points": pts}


def overview(s: Session, horizon: str) -> dict:
    """Visão de agora: os índices, a cripto e os Hot Assets, com a leitura técnica e uma conclusão coerente."""
    from . import edge
    from .decision import decide, hot_index

    idx = hot_index(s, "short")
    hot = [v["item"] for v in idx.values() if v.get("item")]
    seen, hot_syms = set(), []
    for o in sorted(hot, key=lambda o: -(o.get("score") or 0)):
        if o["symbol"] not in seen:
            seen.add(o["symbol"]); hot_syms.append(o["symbol"])
    rows = []
    for sym in hot_syms[:6] + [m for m in MARKET if m not in seen]:
        r = reading(s, sym)
        if r:
            r["hot"] = sym in seen
            if r["hot"]:  # nos Hot Assets manda o sinal testado (a leitura técnica só acrescenta cuidados)
                it = idx[sym]["item"]
                caution = " Hoje ainda está a cair com força: usa ordem limite perto do preço indicado." if r["tone"] == "warn" else ""
                r["tone"], r["verdict"] = "good", f"Hot Asset n.º {idx[sym]['rank']}: {it.get('setup_label', 'sinal testado')}.{caution}"
            elif r["tone"] == "good":
                r["tone"], r["verdict"] = "wait", r["verdict"] + ", mas agora não passa no teste das estratégias (não é Hot Asset)"
            rows.append(r)
    # conclusão: a compra rápida tecnicamente coerente é um Hot Asset de curto prazo com leitura boa
    best = None
    for sym in hot_syms:
        r = next((x for x in rows if x["symbol"] == sym), None)
        if r:
            best = (sym, r)
            break
    if best:
        sym, r = best
        d = decide(s, sym, "short", idx)
        lv = d.get("levels") or {}
        conclusion = {"action": "buy", "symbol": sym, "title": f"Compra rápida de agora: {sym}",
                      "text": f"{' '.join(p for p in r['points'][:3])} {d['text']}",
                      "plan": {k: lv.get(k) for k in ("entry", "take2", "take2_pct", "stop", "stop_pct", "until")}, "currency": r["currency"],
                      "score": d.get("score"), "hit": d.get("hit")}
    else:
        warn = next((x for x in rows if x.get("hot") and x["tone"] in ("warn", "bad", "late")), None)
        conclusion = {"action": "wait", "title": "Agora, o mais correto tecnicamente é esperar",
                      "text": (f"O Hot Asset rápido de agora ({warn['symbol']}) não está num bom ponto técnico: {warn['verdict'].lower()}." if warn else
                               "Agora nenhuma compra rápida passa no teste das estratégias.")
                              + " Os índices e os ETFs costumam dar boas entradas depois de uns dias a recuar: a app avisa quando isso acontecer."}
    return {"at": datetime.now(timezone.utc).isoformat(), "rows": rows, "conclusion": conclusion}
