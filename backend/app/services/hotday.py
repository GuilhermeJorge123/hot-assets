"""Hot Assets do dia: cada escolha com um plano fechado (entrada, 2 alvos de lucro, stop, prazo) e o resultado real.

Registo: de 2 em 2 horas a app guarda o que mostra no início (as 5 primeiras da "Melhor oportunidade" e os 5 ativos
com nota Hot Assets mais alta), ao preço desse momento. Para os dias antes do registo existir, usa os sinais de compra
mais fortes de cada dia (o antigo Top do dia).

Plano (igual para todas as escolhas, para os resultados serem comparáveis), abordagem agressiva:
- entra com o montante todo;
- vende TUDO quando chega ao alvo de lucro;
- vende tudo se tocar no stop;
- vende tudo no fim do prazo.
Os alvos e o stop são múltiplos da volatilidade (ATR) do ativo nesse dia, com as regras da estratégia testada.
Calculado só com dados até ao dia da escolha (sem olhar para o futuro).

Aprendizagem: cada escolha guarda as condições em que foi feita (origem, tendência, RSI, volatilidade). Quando uma
condição já tem pelo menos 15 escolhas fechadas e perde dinheiro (média < 0 e menos de 45% com lucro), a app passa a
evitá-la nas escolhas seguintes; quando ganha bem (média > 0 e 60% ou mais com lucro), passa a preferi-la.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, PriceBar, Quote, Signal
from . import edge
from .prices import get_state, set_state

LX = ZoneInfo("Europe/Lisbon")
PREFIX = "hotday:"
RULES = "hotday_rules"
TOP_EDGE, TOP_NOTA, TOP_OLD = 10, 0, 8  # Hot Assets do dia = a mesma lista da Melhor oportunidade
LEARN_MIN = 15
DEFAULT = {"k1": 1.5, "k2": 3.0, "stop": 2.0, "hold": 10}
_CACHE: dict = {}


def today_lx() -> date:
    return datetime.now(timezone.utc).astimezone(LX).date()


class _CX:
    """Moeda da Revolut X que não está na base de dados da app: histórico e preço vêm dos ficheiros da cripto."""
    def __init__(self, sym: str):
        self.id, self.symbol, self.name, self.asset_type, self.currency = f"cx:{sym}", sym, sym, "crypto", "USD"


def _cx_rows(sym: str) -> list[tuple]:
    from . import cryptox

    f = cryptox.folder() / f"{sym}.json"
    if not f.exists():
        return []
    import json as _json

    return [(datetime.fromtimestamp(r[0] / 1000, timezone.utc).date(), r[1], r[2], r[3], r[4], r[5]) for r in _json.loads(f.read_text())]


def _assets(s: Session) -> dict:
    """Ativos da app + todas as moedas da Revolut X com histórico; a cripto usa sempre o histórico da Binance."""
    from . import cryptox

    out = {a.symbol: a for a in s.scalars(select(Asset)).all()}
    for f in cryptox.folder().glob("*.json"):
        a = out.get(f.stem)
        cx = _CX(f.stem)
        if a is not None:
            cx.name = a.name or f.stem
        if a is None or a.asset_type == "crypto":
            out[f.stem] = cx
    return out


def _price(s: Session, aid) -> float | None:
    if isinstance(aid, str) and aid.startswith("cx:"):
        rows = _cx_rows(aid[3:])
        return rows[-1][4] if rows else None
    q = s.get(Quote, aid)
    return q.price if q and not q.is_demo and q.price else None


def _bars(s: Session, aid) -> list[tuple]:
    if isinstance(aid, str) and aid.startswith("cx:"):
        return _cx_rows(aid[3:])
    rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                     .where(PriceBar.asset_id == aid, PriceBar.interval == "1day").order_by(PriceBar.ts)).all()
    return [(r[0].date(), r[1], r[2], r[3], r[4], r[5]) for r in rows if r[1] and r[2] and r[3] and r[4]]


def plan_rules(stats: dict, typ: str) -> dict:
    """Regras de saída: as da estratégia testada com mais casos para este tipo de ativo; senão as de base."""
    act = [v for v in (stats.get("setups") or {}).values() if v.get("type") == typ and v.get("active")]
    if act:
        v = max(act, key=lambda z: z["test"]["n"])
        return {"k1": v["k1"], "k2": v["k2"], "stop": v["stop"], "hold": v["hold"]}
    return dict(DEFAULT)


def features(bars: list[tuple], typ: str) -> dict | None:
    if len(bars) < 30:
        return None
    x = edge.indicators(bars)
    i = len(bars) - 1
    c, s200, atr = x["c"][i], x["sma200"][i], x["atr"][i]
    if not atr:
        return None
    return {"atr_pct": round(atr / c * 100, 2), "rsi14": round(x["rsi14"][i] or 50, 1),
            "trend": "a subir" if s200 and c > s200 else "a descer" if s200 else "indefinida"}


def make_plan(entry: float, ft: dict, rules: dict, day: date, typ: str) -> dict:
    atr = min(ft["atr_pct"], edge.MAX_ATR[typ])  # muito volátil: o stop fica no máximo aceitável
    return edge.levels(entry, atr, rules, day, typ)


def buckets(it: dict) -> list[str]:
    ft = it.get("ft") or {}
    out = [f"origem:{it['source']}", f"tipo:{it['type']}"]
    if ft:
        r, a = ft["rsi14"], ft["atr_pct"]
        out.append("rsi:" + ("<30" if r < 30 else "30-50" if r < 50 else "50-70" if r <= 70 else ">70"))
        out.append("vol:" + ("baixa" if a < 2 else "média" if a < 3.5 else "alta"))
        out.append(f"tendencia:{ft['trend']}")
    return out


BUCKET_PT = {
    "origem:estrategia": "escolhas da Melhor oportunidade", "origem:nota": "escolhas só pela nota Hot Assets",
    "origem:sinal": "sinais de compra do dia", "tipo:stock": "ações", "tipo:crypto": "cripto",
    "rsi:<30": "ativos que tinham caído muito (RSI abaixo de 30)", "rsi:30-50": "ativos a recuar (RSI 30–50)",
    "rsi:50-70": "ativos a subir com calma (RSI 50–70)", "rsi:>70": "ativos que já tinham subido muito (RSI acima de 70)",
    "vol:baixa": "ativos pouco voláteis", "vol:média": "ativos de volatilidade média", "vol:alta": "ativos muito voláteis",
    "tendencia:a subir": "ativos em tendência de subida", "tendencia:a descer": "ativos em tendência de descida",
    "tendencia:indefinida": "ativos sem tendência clara",
}


def blocked(rules: dict, it: dict) -> str | None:
    for b in buckets(it):
        r = (rules.get("rules") or {}).get(b)
        if r and r["action"] == "evitar":
            return b
    return None


def preferred(rules: dict, it: dict) -> int:
    return sum(1 for b in buckets(it) if ((rules.get("rules") or {}).get(b) or {}).get("action") == "preferir")


# ---------------------------------------------------------------- registo diário
def record_today(s: Session) -> int:
    """Regista os Hot Assets do dia de cada prazo (curto, médio, longo), com o plano tal como foi mostrado
    (entrada, alvo, stop, prazo). Só entram as escolhas da estratégia testada: o que a app recomenda de facto."""
    day = today_lx()
    key = PREFIX + day.isoformat()
    cur = get_state(s, key) or {"items": []}
    items = [i for i in (cur.get("items") or []) if i.get("source") == "estrategia"]
    have = {(it["symbol"], it.get("horizon") or "short") for it in items}
    assets = {k: v for k, v in _assets(s).items() if v.asset_type in ("stock", "crypto", "etf")}
    rules = get_state(s, RULES) or {}
    now = datetime.now(timezone.utc).isoformat()
    weekend = day.weekday() >= 5  # bolsa fechada: as ações seriam as mesmas de sexta
    count: dict = {}
    for i in items:
        k = (i.get("horizon") or "short", i["type"])
        count[k] = count.get(k, 0) + 1
    added = 0
    for h in edge.HORIZONS:
        for o in ((get_state(s, edge.key_for(edge.NOW, h)) or {}).get("items") or [])[:80]:
            sym = o["symbol"]
            a = assets.get(sym)
            if not a or (sym, h) in have or "." in sym or (o["type"] == "crypto" and not o.get("usdc")) or (weekend and a.asset_type in ("stock", "etf")):
                continue
            if count.get((h, a.asset_type), 0) >= 5:  # até 5 ações + 5 cripto por dia e por prazo
                continue
            lv = o.get("levels") or {}
            if not lv.get("entry") or not lv.get("stop") or not (lv.get("target") or lv.get("take2")):
                continue
            ft = features(_bars(s, a.id), a.asset_type)
            if not ft:
                continue
            hit = (o.get("proof") or {}).get("hit")
            it = {"symbol": sym, "type": a.asset_type, "source": "estrategia", "why": o.get("setup_label"), "entry": lv["entry"],
                  "currency": a.currency, "at": now, "ft": ft, "horizon": h, "levels": lv,
                  "score": round(hit) if hit is not None else None, "score_kind": "Probabilidade de chegar ao alvo (%)"}
            if blocked(rules, it):  # a app aprendeu que este tipo de escolha perde: não entra
                continue
            items.append(it)
            have.add((sym, h))
            count[(h, a.asset_type)] = count.get((h, a.asset_type), 0) + 1
            added += 1
    if added or len(items) != len(cur.get("items") or []):
        set_state(s, key, {"items": items})
    return added


def _from_signals(s: Session, day: date, assets_by_id: dict, stats: dict, bars_cache: dict) -> list[dict]:
    """Dias antes do registo: os sinais de compra mais fortes desse dia, com o plano calculado com dados até esse dia."""
    start = datetime.combine(day, datetime.min.time(), LX).astimezone(timezone.utc).replace(tzinfo=None)
    rows = s.scalars(select(Signal).where(Signal.is_demo.is_(False), Signal.signal == "BUY", Signal.created_at >= start,
                                          Signal.created_at < start + timedelta(days=1)).order_by(Signal.rank_score.desc())).all()
    out, seen = [], set()
    for sg in rows:
        a = assets_by_id.get(sg.asset_id)
        if sg.symbol in seen or not sg.ref_price or "." in sg.symbol or not a:
            continue
        if a.id not in bars_cache:
            bars_cache[a.id] = _bars(s, a.id)
        ft = features([b for b in bars_cache[a.id] if b[0] < day], a.asset_type)
        if not ft:
            continue
        seen.add(sg.symbol)
        out.append({"symbol": sg.symbol, "type": sg.asset_type, "source": "sinal", "why": "Sinal de compra do dia", "entry": sg.ref_price,
                    "score": round(sg.confidence) if sg.confidence is not None else None, "score_kind": "Confiança do sinal",
                    "currency": sg.currency, "at": sg.created_at.replace(tzinfo=timezone.utc).isoformat(), "ft": ft,
                    "levels": make_plan(sg.ref_price, ft, plan_rules(stats, a.asset_type), day, a.asset_type)})
        if len(out) >= TOP_OLD:
            break
    return out


# ---------------------------------------------------------------- seguir o plano
def follow(it: dict, bars: list[tuple], day: date, now_px: float | None) -> dict:
    """Plano agressivo: entra com tudo; vende tudo no alvo, tudo no stop, ou o que houver no fim do prazo."""
    lv, e = it["levels"], it["entry"]
    tgt, sl = lv.get("target") or lv["take2"], lv["stop"]
    fee = edge.FEE.get(it.get("type"), 0.0)  # custos reais da compra e da venda
    until = date.fromisoformat(lv["until"])
    for d, _o, h, l, c, *_ in bars:
        if d <= day:
            continue
        if l <= sl:  # se no mesmo dia toca no stop e no alvo, conta o stop (pior caso)
            px = min(sl, _o) if _o else sl  # abriu abaixo do stop: vendia à abertura, mais baixo
            return {"ret": (px / e - 1) * 100 - fee, "state": "fechado", "how": "stop", "exit_date": d.isoformat(), "exit_price": px,
                    "steps": [{"date": d.isoformat(), "what": "stop", "price": px}]}
        if h >= tgt:
            return {"ret": (tgt / e - 1) * 100 - fee, "state": "fechado", "how": "alvo", "exit_date": d.isoformat(), "exit_price": tgt,
                    "steps": [{"date": d.isoformat(), "what": "alvo", "price": tgt}]}
        if d >= until:
            return {"ret": (c / e - 1) * 100 - fee, "state": "fechado", "how": "prazo", "exit_date": d.isoformat(), "exit_price": c,
                    "steps": [{"date": d.isoformat(), "what": "prazo", "price": c}]}
    if now_px is None:
        return {"ret": 0.0, "state": "em curso", "how": "aberto", "steps": []}
    today = datetime.now(timezone.utc).date().isoformat()
    # o preço de agora já passou um nível (a vela de hoje ainda não está guardada)
    if now_px <= sl:
        px = min(sl, now_px)
        return {"ret": (px / e - 1) * 100 - fee, "state": "fechado", "how": "stop", "exit_date": today, "exit_price": px,
                "steps": [{"date": today, "what": "stop", "price": px}]}
    if now_px >= tgt:
        return {"ret": (tgt / e - 1) * 100 - fee, "state": "fechado", "how": "alvo", "exit_date": today, "exit_price": tgt,
                "steps": [{"date": today, "what": "alvo", "price": tgt}]}
    return {"ret": (now_px / e - 1) * 100 - fee, "state": "em curso", "how": "aberto", "price": now_px, "steps": []}


HOW_PT = {"alvo": "Chegou ao alvo: vendeu tudo com lucro", "stop": "Tocou no stop: vendeu tudo com prejuízo",
          "prazo": "Acabou o prazo: vendeu tudo", "aberto": "Em curso"}


def results(s: Session, days: int = 30, horizon: str | None = None) -> dict:
    """Só as escolhas que a app mostrou de facto como Hot Assets (registadas no dia, com o plano desse dia).
    horizon=None junta os três prazos."""
    ck = (days, horizon)
    hit = _CACHE.get(ck)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    today = today_lx()
    assets = _assets(s)
    by_id = {a.id: a for a in s.scalars(select(Asset)).all()}
    stats = get_state(s, edge.key_for(edge.KEY, horizon or "short")) or {}
    bars_cache: dict = {}
    out_days = []
    for k in range(days):
        day = today - timedelta(days=k)
        st = get_state(s, PREFIX + day.isoformat())
        items = [i for i in ((st or {}).get("items") or []) if i.get("source") == "estrategia"
                 and (horizon is None or (i.get("horizon") or "short") == horizon)]
        rows = []
        for it in items:
            a = assets.get(it["symbol"])
            if not a or not it.get("entry"):
                continue
            if a.id not in bars_cache:
                bars_cache[a.id] = _bars(s, a.id)
            ft = it.get("ft") or features([b for b in bars_cache[a.id] if b[0] < day], a.asset_type)
            if not ft:
                continue
            slv = it.get("levels") or {}
            if not (slv.get("stop") and (slv.get("target") or slv.get("take2")) and slv.get("until")):
                continue  # sem o plano desse dia guardado não dá para avaliar sem reescrever a história
            it = {**it, "ft": ft, "levels": {**slv, "take2": slv.get("target") or slv["take2"]}}
            if a.id not in bars_cache:
                bars_cache[a.id] = _bars(s, a.id)
            f = follow(it, bars_cache[a.id], day, _price(s, a.id))
            if abs(f["ret"]) > 80:
                continue
            lv = it["levels"]
            rows.append({"symbol": it["symbol"], "name": a.name, "type": it["type"], "source": it["source"], "why": it.get("why"),
                         "currency": it.get("currency") or a.currency, "entry": it["entry"],
                         "target": lv["take2"], "target_pct": lv.get("take2_pct", round((lv["take2"] / it["entry"] - 1) * 100, 2)),
                         "stop": lv["stop"], "stop_pct": lv.get("stop_pct", round((lv["stop"] / it["entry"] - 1) * 100, 2)), "until": lv["until"],
                         "horizon": it.get("horizon") or "short",
                         "ret": round(f["ret"], 2), "state": f["state"], "how": f["how"], "how_text": HOW_PT[f["how"]],
                         "exit_date": f.get("exit_date"), "exit_price": f.get("exit_price"), "price": f.get("price"), "steps": f["steps"],
                         "buckets": buckets(it), "score": it.get("score"), "score_kind": it.get("score_kind"), "day": day.isoformat()})
        if not rows:
            continue
        rows.sort(key=lambda x: x["ret"], reverse=True)
        closed = [x for x in rows if x["state"] == "fechado"]
        out_days.append({"date": day.isoformat(), "items": rows, "n": len(rows), "wins": sum(1 for x in rows if x["ret"] > 0),
                         "avg": round(sum(x["ret"] for x in rows) / len(rows), 2), "closed": len(closed),
                         "source": "registo" if st else "sinais"})

    def agg(ds):
        xs = [x for d in ds for x in d["items"]]
        if not xs:
            return None
        cl = [x for x in xs if x["state"] == "fechado"]
        return {"n": len(xs), "wins": sum(1 for x in xs if x["ret"] > 0), "avg": round(sum(x["ret"] for x in xs) / len(xs), 2), "days": len(ds),
                "closed": len(cl), "closed_wins": sum(1 for x in cl if x["ret"] > 0),
                "closed_avg": round(sum(x["ret"] for x in cl) / len(cl), 2) if cl else None,
                "targets": sum(1 for x in cl if x["how"] == "alvo"), "stops": sum(1 for x in cl if x["how"] == "stop"),
                "timeouts": sum(1 for x in cl if x["how"] == "prazo")}

    sim = portfolio(out_days)
    res = {"today": today.isoformat(), "days": out_days, "portfolio": sim, "scores": score_view(out_days), "calibration": calibration(out_days, stats), "week": agg([d for d in out_days if (today - date.fromisoformat(d["date"])).days < 7]),
           "all": agg(out_days), "learned": learned_view(get_state(s, RULES) or {})}
    _CACHE[ck] = (time.time(), res)
    return res


# ---------------------------------------------------------------- cenário hipotético: 10 000 € por dia
CAPITAL = 10_000.0


def portfolio(days_rows: list[dict]) -> dict:
    """Cada dia, 10 000 € repartidos em partes iguais pelos Hot Assets desse dia, a seguir o plano de cada um
    (vende tudo no alvo, no stop ou no fim do prazo). Dá o lucro/prejuízo em € de cada escolha e de cada dia."""
    sales, total, realized = [], 0.0, 0.0
    per_day = []
    for d in days_rows:
        amt = CAPITAL / len(d["items"])
        day_pl = 0.0
        for x in d["items"]:
            pl_all = amt * x["ret"] / 100  # x["ret"] já tem os custos de compra e venda
            closed = x["state"] == "fechado"
            got = pl_all if closed else 0.0
            unreal = 0.0 if closed else pl_all
            for st in x["steps"]:
                sales.append({"date": st["date"], "symbol": x["symbol"], "name": x["name"], "what": st["what"], "pl": round(pl_all, 2),
                              "value": round(amt + pl_all, 2), "score": x.get("score"), "score_kind": x.get("score_kind"), "rec_day": d["date"]})
            x["sim"] = {"invested": round(amt, 2), "pl": round(pl_all, 2), "realized": round(got, 2), "open": not closed}
            day_pl += got + unreal
            realized += got
        d["sim_pl"] = round(day_pl, 2)
        total += day_pl
        per_day.append(day_pl)
    sales.sort(key=lambda z: z["date"], reverse=True)
    n = len(per_day)
    return {"capital": CAPITAL, "days": n, "total": round(total, 2), "avg_day": round(total / n, 2) if n else 0.0,
            "realized": round(realized, 2), "unrealized": round(total - realized, 2),
            "good_days": sum(1 for v in per_day if v > 0), "bad_days": sum(1 for v in per_day if v < 0),
            "sold_profit": sum(1 for z in sales if z["pl"] > 0), "sold_loss": sum(1 for z in sales if z["pl"] < 0), "sales": sales[:40]}


def score_view(days_rows: list[dict]) -> dict:
    """As escolhas com pontuação mais alta deram mais lucro? Agrupa por pontuação no dia da recomendação."""
    xs = [x for d in days_rows for x in d["items"] if x.get("score") is not None and d["date"] != days_rows[0]["date"]] if days_rows else []
    groups = [("70 ou mais", 70, 999), ("55 a 69", 55, 70), ("abaixo de 55", -1, 55)]
    out = []
    for label, lo, hi in groups:
        g = [x["ret"] for x in xs if lo <= x["score"] < hi]
        if g:
            out.append({"label": label, "n": len(g), "avg": round(sum(g) / len(g), 2), "win": round(sum(1 for v in g if v > 0) / len(g) * 100)})
    verdict = None
    if len(out) >= 2 and all(o["n"] >= 3 for o in out):
        verdict = "sim" if out[0]["avg"] > out[-1]["avg"] else "não"
    return {"groups": out, "verdict": verdict, "n": len(xs)}


# ---------------------------------------------------------------- a % mostrada bate certo? (calibração)
CAL_BUCKETS = [("menos de 40%", 0, 40), ("40% a 49%", 40, 50), ("50% a 59%", 50, 60), ("60% ou mais", 60, 101)]


def calibration(days_rows: list[dict], stats: dict | None = None) -> dict:
    """Compara a % de chegar ao alvo que a app mostrou com o que aconteceu.
    - real: escolhas do dia já fechadas (alvo, stop ou prazo), agrupadas pela % mostrada no dia.
    - histórico: para cada estratégia, a % no período de treino (o que se "esperava") contra a % no período de teste."""
    xs = [x for d in days_rows for x in d["items"] if x["state"] == "fechado" and x.get("score") is not None
          and str(x.get("score_kind") or "").startswith("Probabilidade")]
    live = []
    for label, lo, hi in CAL_BUCKETS:
        g = [x for x in xs if lo <= x["score"] < hi]
        if g:
            live.append({"label": label, "n": len(g), "said": round(sum(x["score"] for x in g) / len(g)),
                         "real": round(sum(1 for x in g if x["how"] == "alvo") / len(g) * 100)})
    hist = []
    for k, v in ((stats or {}).get("setups") or {}).items():
        if v.get("active") and v.get("train_hit") is not None and v.get("hit") is not None:
            hist.append({"type": v["type"], "setup": v["setup"], "said": v["train_hit"], "real": v["hit"], "n": (v.get("test") or {}).get("n", 0)})
    bt = None
    if hist:
        n = sum(h["n"] for h in hist) or 1
        bt = {"said": round(sum(h["said"] * h["n"] for h in hist) / n, 1), "real": round(sum(h["real"] * h["n"] for h in hist) / n, 1),
              "strategies": len(hist), "trades": n}
    said = sum(b["said"] * b["n"] for b in live) / max(1, sum(b["n"] for b in live)) if live else None
    real = sum(b["real"] * b["n"] for b in live) / max(1, sum(b["n"] for b in live)) if live else None
    verdict = None
    if live and len(xs) >= 20:
        gap = real - said
        verdict = "certa" if abs(gap) <= 7 else "otimista" if gap < 0 else "prudente"
    return {"live": live, "closed": len(xs), "said": round(said) if said is not None else None,
            "real": round(real) if real is not None else None, "verdict": verdict, "backtest": bt}


def check(s: Session) -> dict:
    """Ponto de situação honesto dos Hot Assets (só o que a app mostrou de facto), com custos incluídos."""
    r = results(s, 30)
    xs = [x for d in r["days"] for x in d["items"]]
    cl = [x for x in xs if x["state"] == "fechado"]
    cal = r.get("calibration") or {}
    bt = cal.get("backtest")
    lines = []
    if cl:
        tg = sum(1 for x in cl if x["how"] == "alvo")
        avg = sum(x["ret"] for x in cl) / len(cl)
        said = round(sum(x["score"] for x in cl if x.get("score") is not None) / max(1, sum(1 for x in cl if x.get("score") is not None)))
        level = "good" if avg > 0 else "bad"
        head = (f"Hot Assets fechados: {tg} de {len(cl)} chegaram ao alvo ({round(tg / len(cl) * 100)}%; a app prometia cerca de {said}%). "
                f"Resultado médio {f'{avg:+.2f}'.replace('.', ',')}% por escolha, já com custos.")
        if len(cl) < 20:
            head += f" Ainda são poucos ({len(cl)}): é cedo para conclusões."
            level = "early"
    else:
        level = "early"
        head = (f"Os Hot Assets registados ({len(xs)}) ainda estão em curso: nenhum chegou ao alvo, ao stop ou ao fim do prazo."
                if xs else "Ainda não há Hot Assets registados. O registo é feito todos os dias.")
    if bt:
        lines.append(f"No teste com dados que não serviram para escolher as regras: prometia {round(bt['said'])}% e chegou ao alvo em {round(bt['real'])}% "
                     f"({bt['trades']} operações).")
    if xs:
        op = [x for x in xs if x["state"] != "fechado"]
        if op:
            lines.append(f"Em curso: {len(op)}, com {sum(1 for x in op if x['ret'] > 0)} a ganhar neste momento.")
    return {"level": level, "headline": head, "lines": lines, "day": r.get("today")}


# ---------------------------------------------------------------- aprender com os resultados
def learn(s: Session, days: int = 60) -> dict:
    _CACHE.clear()
    r = results(s, days)
    _CACHE.clear()
    groups: dict[str, list[float]] = {}
    for d in r["days"]:
        for x in d["items"]:
            if x["state"] != "fechado":
                continue
            for b in x["buckets"]:
                groups.setdefault(b, []).append(x["ret"])
    out = {}
    for b, xs in groups.items():
        n = len(xs)
        avg = sum(xs) / n
        win = sum(1 for v in xs if v > 0) / n * 100
        action = None
        if n >= LEARN_MIN and avg < 0 and win < 45:
            action = "evitar"
        elif n >= LEARN_MIN and avg > 0 and win >= 60:
            action = "preferir"
        out[b] = {"n": n, "avg": round(avg, 2), "win": round(win, 1), "action": action}
    st = {"at": datetime.now(timezone.utc).isoformat(), "rules": out}
    set_state(s, RULES, st)
    return st


def learned_view(st: dict) -> dict:
    rules = st.get("rules") or {}
    act = [{"bucket": b, "label": BUCKET_PT.get(b, b), **v} for b, v in rules.items() if v.get("action")]
    act.sort(key=lambda z: (z["action"] != "evitar", -z["n"]))
    watching = [{"bucket": b, "label": BUCKET_PT.get(b, b), **v} for b, v in rules.items() if not v.get("action")]
    watching.sort(key=lambda z: -z["n"])
    return {"at": st.get("at"), "rules": act, "watching": watching[:6], "min": LEARN_MIN}
