"""Ponto de situação diário: a app está a acertar?

Junta duas medições, sempre separadas:
- oficial: recomendações que já cumpriram o horizonte e foram avaliadas (evaluation.py);
- provisória: recomendações ainda em curso, marcadas ao preço atual (só indica a tendência).

Cada recomendação conta uma vez por ativo, por sentido e por dia (o motor reemite sinais várias vezes
ao dia; contar todas as versões inflacionava a amostra). Sem números inventados: com amostra pequena, di-lo.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Asset, Quote, Report, Signal, SignalEvaluation, UserSettings, utcnow
from .assistant_kb import n, p
from .market import to_ny
from .calibration import regime_of
from .portfolio import summary as portfolio_summary
from .prices import daily_closes

WINDOW_DAYS = 30
MIN_OFFICIAL = 10  # abaixo disto, o veredicto oficial ainda não é fiável
STAKE = 100.0  # euros hipotéticos por recomendação de compra
CONF_PT = {"high": "alta", "medium": "média", "low": "baixa", "alta": "alta", "média": "média", "media": "média", "baixa": "baixa"}
TYPE_PT = {"stock": "Ações", "crypto": "Cripto"}

_CACHE: dict[str, tuple[float, dict]] = {}


def _bench_symbol(asset_type: str) -> str:
    return "BTC" if asset_type == "crypto" else get_settings().benchmark_symbol


def _bench_move(s: Session, asset_type: str, since: datetime, cache: dict) -> float | None:
    """Variação do índice de referência desde o fecho anterior ao sinal até ao preço atual."""
    sym = _bench_symbol(asset_type)
    if sym not in cache:
        a = s.scalar(select(Asset).where(Asset.symbol == sym))
        q = s.get(Quote, a.id) if a else None
        cache[sym] = (a, q, daily_closes(s, a.id, (since - timedelta(days=WINDOW_DAYS + 10)).date()) if a else [])
    a, q, closes = cache[sym]
    if not a or not q or not closes:
        return None
    d0 = to_ny(since).date() if asset_type != "crypto" else since.date()
    before = [c for c in closes if c[0] < d0]
    if not before or not before[-1][1]:
        return None
    return (q.price / before[-1][1] - 1) * 100


def recommendations(s: Session, now: datetime, days: int = WINDOW_DAYS) -> list[dict]:
    since = now - timedelta(days=days)
    rows = s.execute(
        select(Signal, SignalEvaluation).outerjoin(SignalEvaluation, SignalEvaluation.signal_id == Signal.id)
        .where(Signal.is_demo.is_(False), Signal.signal.in_(("BUY", "SELL")), Signal.created_at >= since, Signal.created_at <= now)
        .order_by(Signal.created_at)
    ).all()
    seen: set = set()
    quotes: dict[int, Quote | None] = {}
    bench_cache: dict = {}
    out = []
    for sg, ev in rows:
        key = (sg.symbol, sg.signal, to_ny(sg.created_at).date())
        if key in seen:
            continue
        seen.add(key)
        rec = {"symbol": sg.symbol, "signal": sg.signal, "asset_type": sg.asset_type, "created_at": sg.created_at, "id": sg.id,
               "regime": regime_of(sg.components), "score": round(sg.score or 0),
               "confidence": CONF_PT.get((sg.confidence_label or "").lower(), sg.confidence_label or "—"),
               "entry": sg.ref_price, "currency": sg.currency}
        if ev is not None and ev.status == "evaluated" and ev.return_pct is not None:
            rec.update(status="final", ret=ev.return_pct, correct=ev.outcome == "correct",
                       excess=None if ev.excess_return_pct is None else (ev.excess_return_pct if sg.signal == "BUY" else -ev.excess_return_pct),
                       due=ev.horizon_end)
        else:
            if sg.asset_id not in quotes:
                quotes[sg.asset_id] = s.get(Quote, sg.asset_id)
            q = quotes[sg.asset_id]
            if not q or not sg.ref_price or q.received_at < sg.created_at:
                continue
            ret = (q.price / sg.ref_price - 1) * 100
            if abs(ret) > 80:  # preço de referência incoerente (dados de demonstração ou erro de fonte)
                continue
            bench = _bench_move(s, sg.asset_type, sg.created_at, bench_cache)
            signed = ret if sg.signal == "BUY" else -ret
            rec.update(status="live", ret=round(ret, 2), correct=signed > 0,
                       excess=None if bench is None else round(signed - (bench if sg.signal == "BUY" else -bench), 2),
                       due=ev.horizon_end if ev else None, price=q.price)
        rec["signed"] = round(rec["ret"] if sg.signal == "BUY" else -rec["ret"], 2)
        out.append(rec)
    return out


def _agg(recs: list[dict]) -> dict:
    k = len(recs)
    if not k:
        return {"n": 0, "right": 0, "rate": None, "avg": None, "excess": None}
    right = sum(1 for r in recs if r["correct"])
    ex = [r["excess"] for r in recs if r.get("excess") is not None]
    return {"n": k, "right": right, "rate": round(100 * right / k, 1), "avg": round(sum(r["signed"] for r in recs) / k, 2),
            "excess": round(sum(ex) / len(ex), 2) if ex else None}


def _split(recs: list[dict]) -> dict:
    return {"all": _agg(recs), "stock": _agg([r for r in recs if r["asset_type"] == "stock"]),
            "crypto": _agg([r for r in recs if r["asset_type"] == "crypto"]),
            "BUY": _agg([r for r in recs if r["signal"] == "BUY"]), "SELL": _agg([r for r in recs if r["signal"] == "SELL"])}


def _follow(recs: list[dict]) -> dict | None:
    """Resultado hipotético de pôr STAKE € em cada compra recomendada (sem custos, sem alavancagem)."""
    buys = [r for r in recs if r["signal"] == "BUY"]
    if not buys:
        return None
    gain = sum(STAKE * r["ret"] / 100 for r in buys)
    bench = [STAKE * (r["ret"] - r["excess"]) / 100 for r in buys if r.get("excess") is not None]
    return {"n": len(buys), "invested": STAKE * len(buys), "gain": round(gain, 2), "pct": round(gain / (STAKE * len(buys)) * 100, 2),
            "bench_gain": round(sum(bench), 2) if len(bench) == len(buys) else None}


def _personal(s: Session, user_id: str, recs: list[dict]) -> dict | None:
    base = (s.get(UserSettings, user_id) or UserSettings(base_currency="EUR")).base_currency
    try:
        pf = portfolio_summary(s, user_id, base)
    except Exception:  # noqa: BLE001
        return None
    pos = [x for x in pf["positions"] if x["is_open"] and x.get("unrealized_pct") is not None]
    if not pos:
        return None
    buy_days = {(r["symbol"], to_ny(r["created_at"]).date()) for r in recs if r["signal"] == "BUY"}

    def followed(x):
        fb = x.get("first_buy")
        return bool(fb) and any((x["symbol"], to_ny(fb).date() - timedelta(days=k)) in buy_days for k in range(0, 3))

    fol = [x for x in pos if followed(x)]
    best = max(pos, key=lambda x: x["unrealized_pct"])
    worst = min(pos, key=lambda x: x["unrealized_pct"])
    return {"currency": base, "open": len(pos), "up": sum(1 for x in pos if x["unrealized_pct"] > 0),
            "unrealized": pf["unrealized"], "unrealized_pct": pf["unrealized_pct"], "total_pnl": pf["total_pnl"],
            "followed": len(fol), "followed_avg": round(sum(x["unrealized_pct"] for x in fol) / len(fol), 2) if fol else None,
            "best": {"symbol": best["symbol"], "pct": best["unrealized_pct"]}, "worst": {"symbol": worst["symbol"], "pct": worst["unrealized_pct"]}}


def _verdict(off: dict, live: dict) -> tuple[str, str]:
    if off["n"] >= MIN_OFFICIAL:
        r, ex = off["rate"], off["excess"]
        if r >= 55 and (ex is None or ex >= 0):
            return "good", f"A correr bem: {n(r, 0)}% das recomendações avaliadas acertaram."
        if r < 45 or (ex is not None and ex < -1):
            return "bad", f"Abaixo do esperado: só {n(r, 0)}% das recomendações avaliadas acertaram."
        return "mixed", f"Resultados mistos: {n(r, 0)}% das recomendações avaliadas acertaram."
    if live["n"] >= 5:
        tag = "a ganhar" if live["avg"] > 0 else "a perder"
        return "early", f"Ainda é cedo. Para já, {live['right']} de {live['n']} recomendações em curso estão no sentido certo ({tag} {p(live['avg'])} em média)."
    return "early", "Ainda é cedo: há poucas recomendações para medir."


def build(s: Session, user_id: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    recs = recommendations(s, now)
    final = [r for r in recs if r["status"] == "final"]
    live = [r for r in recs if r["status"] == "live"]
    off, cur = _split(final), _split(live)
    level, headline = _verdict(off["all"], cur["all"])

    today = to_ny(now).date()
    yday = today - timedelta(days=1)
    y_issued = [r for r in recs if to_ny(r["created_at"]).date() == yday]
    y_closed = [r for r in final if r.get("due") and to_ny(r["due"]).date() == yday]

    conf = {}
    for c in ("alta", "média", "baixa"):
        g = [r for r in recs if r["confidence"] == c]
        if g:
            conf[c] = _agg(g)

    pending_due = s.scalar(
        select(SignalEvaluation.horizon_end).join(Signal, Signal.id == SignalEvaluation.signal_id)
        .where(SignalEvaluation.status == "pending", Signal.signal.in_(("BUY", "SELL")), Signal.is_demo.is_(False),
               SignalEvaluation.horizon_end > now).order_by(SignalEvaluation.horizon_end).limit(1)
    )
    follow = _follow(recs)
    mine = _personal(s, user_id, recs)

    movers = sorted(live, key=lambda r: r["signed"])
    pool = final if off["all"]["n"] >= MIN_OFFICIAL else live
    which = {}
    for typ in ("stock", "crypto"):
        g = sorted([r for r in pool if r["asset_type"] == typ], key=lambda r: -r["signed"])
        if 0 < len(g) <= 6:
            which[typ] = ", ".join(f"{r['symbol']} ({'comprar' if r['signal'] == 'BUY' else 'vender'} {to_ny(r['created_at']).strftime('%d/%m')}: {p(r['signed'])})" for r in g)
    lines = _lines(off, cur, conf, follow, mine, y_issued, y_closed, pending_due, which)
    return {
        "day": today.isoformat(), "generated_at": now, "level": level, "headline": headline, "lines": lines,
        "official": off, "live": cur, "confidence": conf, "follow": follow, "mine": mine,
        "yesterday": {"issued": _agg(y_issued), "closed": _agg(y_closed)},
        "next_official": pending_due,
        "best": [_slim(r) for r in movers[::-1][:3] if r["signed"] > 0],
        "worst": [_slim(r) for r in movers[:3] if r["signed"] < 0],
        "window_days": WINDOW_DAYS, "stake": STAKE,
    }


def _slim(r: dict) -> dict:
    return {k: r.get(k) for k in ("symbol", "signal", "asset_type", "created_at", "signed", "excess", "status")}


def _lines(off, cur, conf, follow, mine, y_issued, y_closed, pending_due, which=None) -> list[str]:
    L: list[str] = []
    o, c = off["all"], cur["all"]
    if o["n"]:
        txt = f"Avaliação oficial (fim do prazo): {o['right']} de {o['n']} recomendações acertaram ({n(o['rate'], 0)}%)."
        if o["excess"] is not None:
            txt += f" Face ao índice de referência: {p(o['excess'])} por recomendação."
        if o["n"] < MIN_OFFICIAL:
            txt += " Amostra ainda pequena."
        L.append(txt)
    elif pending_due:
        L.append(f"Ainda não há avaliações oficiais. As primeiras ficam prontas a {to_ny(pending_due).strftime('%d/%m')} (cada recomendação é julgada 5 dias úteis depois).")
    if c["n"]:
        txt = f"Em curso: {c['right']} de {c['n']} estão no sentido certo, {p(c['avg'])} em média até agora"
        txt += f" ({'melhor' if (c['excess'] or 0) >= 0 else 'pior'} do que o índice por {p(abs(c['excess']), sign=False)})." if c["excess"] is not None else "."
        L.append(txt)
    src = off if off["all"]["n"] >= MIN_OFFICIAL else cur
    b, sl = src["BUY"], src["SELL"]
    if b["n"]:
        txt = f"Compras: {b['right']} de {b['n']} a subir, {p(b['avg'])} em média"
        if b["excess"] is not None:
            bench = b["avg"] - b["excess"]
            txt += f"; o índice de referência fez {p(bench)} no mesmo período"
        L.append(txt + ".")
    if sl["n"]:
        L.append(f"Vendas: em {sl['right']} de {sl['n']} o preço desceu depois do aviso (acertou).")
    for t in ("stock", "crypto"):
        a = off[t] if off[t]["n"] >= MIN_OFFICIAL else cur[t]
        if a["n"]:
            L.append(f"{TYPE_PT[t]}: {a['right']} de {a['n']} certas ({n(a['rate'], 0)}%), média {p(a['avg'])}."
                     + (f" Quais: {(which or {}).get(t)}." if (which or {}).get(t) else ""))
    hi, lo = conf.get("alta"), conf.get("baixa") or conf.get("média")
    if hi and lo and hi["n"] >= 10 and lo["n"] >= 10:
        ok = hi["avg"] > lo["avg"] and hi["rate"] >= lo["rate"]
        L.append(f"Confiança alta: {n(hi['rate'], 0)}% certas ({p(hi['avg'])}), contra {n(lo['rate'], 0)}% ({p(lo['avg'])}) nas outras. "
                 + ("A confiança está a separar bem as boas das fracas." if ok else "A confiança ainda não está a separar bem as boas das fracas."))
    if y_issued:
        a = _agg(y_issued)
        L.append(f"Recomendações de ontem: {a['n']}, das quais {a['right']} no sentido certo ({p(a['avg'])} em média).")
    if y_closed:
        a = _agg(y_closed)
        L.append(f"Avaliadas ontem: {a['right']} de {a['n']} acertaram.")
    if follow:
        txt = f"Se tivesses posto {n(STAKE, 0)} € em cada uma das {follow['n']} compras recomendadas: {'+' if follow['gain'] >= 0 else '−'}{n(abs(follow['gain']), 2)} € ({p(follow['pct'])})"
        if follow["bench_gain"] is not None:
            txt += f"; no índice de referência teria dado {'+' if follow['bench_gain'] >= 0 else '−'}{n(abs(follow['bench_gain']), 2)} €"
        L.append(txt + ". Sem custos de corretagem.")
    if mine:
        if mine["open"] == 1:
            txt = f"A tua carteira: a posição em {mine['best']['symbol']} está em {p(mine['unrealized_pct'])}."
        else:
            txt = f"A tua carteira: {mine['up']} de {mine['open']} posições a ganhar, resultado por realizar {p(mine['unrealized_pct'])}."
        if mine["followed"] > 1:
            txt += f" As {mine['followed']} que compraste depois de uma recomendação estão em {p(mine['followed_avg'])} em média."
        L.append(txt)
    return L


# ------------------------------------------------------------------ guardar um por dia
def snapshot(s: Session, user_id: str, data: dict) -> None:
    d = date.fromisoformat(data["day"])
    scope = f"user:{user_id}"
    r = s.scalar(select(Report).where(Report.kind == "checkup", Report.scope == scope, Report.period_start == d))
    if r is None:
        r = Report(kind="checkup", scope=scope, period_start=d, period_end=d, metrics={})
        s.add(r)
    slim = {k: data[k] for k in ("level", "headline", "lines", "official", "live", "follow", "mine", "confidence")}
    r.metrics = _jsonable(slim)
    r.ai_summary = data["headline"]
    r.created_at = utcnow()


def _jsonable(x):
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_jsonable(v) for v in x]
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    return x


def history(s: Session, user_id: str, limit: int = 30) -> list[dict]:
    rows = s.scalars(select(Report).where(Report.kind == "checkup", Report.scope == f"user:{user_id}")
                     .order_by(Report.period_start.desc()).limit(limit)).all()
    out = []
    for r in reversed(rows):
        m = r.metrics or {}
        o, c = (m.get("official") or {}).get("all") or {}, (m.get("live") or {}).get("all") or {}
        out.append({"day": r.period_start.isoformat(), "level": m.get("level"), "headline": r.ai_summary,
                    "official_rate": o.get("rate"), "official_n": o.get("n"), "live_rate": c.get("rate"), "live_n": c.get("n"),
                    "live_avg": c.get("avg"), "follow_pct": (m.get("follow") or {}).get("pct")})
    return out


def today(s: Session, user_id: str, max_age_s: int = 300) -> dict:
    """Ponto de situação de hoje (guardado em memória 5 min) e registado no histórico diário."""
    hit = _CACHE.get(user_id)
    if hit and time.time() - hit[0] < max_age_s:
        return hit[1]
    data = build(s, user_id)
    snapshot(s, user_id, data)
    s.commit()
    _CACHE[user_id] = (time.time(), data)
    return data


def short_message(data: dict) -> str:
    """Uma frase para a Faísca."""
    c, o = data["live"]["all"], data["official"]["all"]
    if o["n"] >= MIN_OFFICIAL:
        msg = data["headline"]
    elif c["n"]:
        msg = f"Ponto de situação: {c['right']} de {c['n']} recomendações em curso estão no sentido certo ({p(c['avg'])} em média)."
        if data.get("next_official") and not o["n"]:
            msg += f" As primeiras avaliações oficiais saem a {to_ny(data['next_official']).strftime('%d/%m')}."
    else:
        msg = data["headline"]
    return msg


def segments(recs: list[dict]) -> list[dict]:
    """Onde a app está a acertar mais e menos (com o que já há: oficial e em curso)."""
    from .calibration import REGIME_PT, SIDE_PT, TYPE_PT

    groups = [("Tipo de ativo", "asset_type", TYPE_PT), ("Recomendação", "signal", SIDE_PT),
              ("Estado do mercado na altura", "regime", REGIME_PT), ("Confiança da app", "confidence", {})]
    out = []
    for title, key, names in groups:
        rows = []
        for val in sorted({r[key] for r in recs if r.get(key)}):
            g = [r for r in recs if r.get(key) == val]
            a = _agg(g)
            label = names.get(val, str(val))
            rows.append({"label": label[:1].upper() + label[1:], **a})
        if rows:
            out.append({"title": title, "rows": rows})
    return out


def recommendation_list(s: Session, now: datetime | None = None, days: int = WINDOW_DAYS) -> list[dict]:
    now = now or utcnow()
    names = {a.symbol: a.name for a in s.scalars(select(Asset)).all()}
    from .textfix import nice_name

    out = []
    for r in recommendations(s, now, days):
        out.append({**{k: r.get(k) for k in ("id", "symbol", "signal", "asset_type", "created_at", "confidence", "entry", "currency",
                                             "status", "ret", "signed", "excess", "due", "price", "regime", "score")},
                    "name": nice_name(names.get(r["symbol"]) or r["symbol"]) if r["asset_type"] != "crypto" else (names.get(r["symbol"]) or r["symbol"]),
                    "correct": r["correct"]})
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out
