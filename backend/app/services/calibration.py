"""A app aprende com os resultados: cada análise (notícias, empresa, potencial, previsões, gráfico, mercado)
ganha ou perde peso conforme acertou no sentido do preço nas recomendações já avaliadas.

Prudente de propósito: só liga com pelo menos MIN_EVALS avaliações, puxa sempre para os pesos de base
(encolhimento com K observações fictícias a 50%) e nenhum peso sai de 0,5×–1,5× do valor de base.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Signal, SignalEvaluation, utcnow
from .agents import WEIGHTS
from .prices import get_state, set_state

KEY = "learned_weights"
MIN_EVALS = 30
SHRINK = 40  # observações fictícias a 50%: com poucos dados, o peso quase não mexe
MIN_VOTE = 20  # só conta uma análise quando tinha opinião clara (|nota| ≥ 20)
NAMES = {"news": "Notícias", "value": "Empresa / rede", "potential": "Potencial", "forecasts": "Previsões",
         "chart": "Gráfico", "market": "Mercado em geral", "insiders": "Gestores (compras)", "derivatives": "Futuros (cripto)", "experts": "Os melhores (analistas e investidores)"}


def _rows(s: Session, days: int):
    return s.execute(
        select(Signal, SignalEvaluation.return_pct)
        .join(SignalEvaluation, SignalEvaluation.signal_id == Signal.id)
        .where(SignalEvaluation.status == "evaluated", SignalEvaluation.return_pct.is_not(None), Signal.is_demo.is_(False),
               Signal.signal.in_(("BUY", "SELL")), Signal.created_at >= utcnow() - timedelta(days=days))
    ).all()


def _shrunk(hits: int, n: int) -> float:
    return (hits + 0.5 * SHRINK) / (n + SHRINK)


def regime_of(comp: dict) -> str:
    m = (comp or {}).get("market_score")
    return "down" if m is not None and m <= -30 else "up" if m is not None and m >= 30 else "flat"


REGIME_PT = {"down": "mercado a cair", "flat": "mercado sem direção", "up": "mercado a subir"}
TYPE_PT = {"stock": "ações", "crypto": "cripto"}
SIDE_PT = {"BUY": "compras", "SELL": "vendas"}


def learn(s: Session, days: int = 180) -> dict:
    rows = _rows(s, days)
    prev = get_state(s, KEY) or {}
    stats = {k: {"n": 0, "hits": 0} for k in WEIGHTS}
    src: dict[str, dict] = {}
    seg: dict[str, dict] = {}
    for sig, ret in rows:
        comp = sig.components or {}
        if abs(ret or 0) < 0.25:  # quase parado: não diz nada sobre quem acertou
            continue
        signed = ret if sig.signal == "BUY" else -ret
        # 1) cada análise: acertou no sentido do preço?
        for k in WEIGHTS:
            v = comp.get(f"{k}_score")
            if v is None or abs(v) < MIN_VOTE:
                continue
            stats[k]["n"] += 1
            stats[k]["hits"] += int((v > 0) == (ret > 0))
        # 2) cada fonte de notícias: as notícias em que a decisão se apoiou apontavam no sentido certo?
        nv = comp.get("news_score")
        if nv is not None and abs(nv) >= MIN_VOTE:
            for p in {(e.get("publisher") or "").strip() for e in (sig.evidence or []) if e.get("publisher")}:
                d = src.setdefault(p, {"n": 0, "hits": 0})
                d["n"] += 1
                d["hits"] += int((nv > 0) == (ret > 0))
        # 3) onde a app é forte ou fraca: tipo, compra/venda, estado do mercado e confiança
        for key in (f"type:{sig.asset_type}", f"side:{sig.signal}", f"regime:{regime_of(comp)}",
                    f"conf:{(sig.confidence_label or '').lower()}", f"rule:{sig.asset_type}:{sig.signal}",
                    f"rule:{sig.asset_type}:{sig.signal}:{regime_of(comp)}"):
            d = seg.setdefault(key, {"n": 0, "hits": 0, "sum": 0.0})
            d["n"] += 1
            d["hits"] += int(signed > 0)
            d["sum"] += signed
    total = len(rows)
    out_stats, raw = {}, {}
    for k, st in stats.items():
        acc = _shrunk(st["hits"], st["n"])
        raw[k] = WEIGHTS[k] * min(1.5, max(0.5, 1 + 2 * (acc - 0.5)))
        out_stats[k] = {"name": NAMES[k], "n": st["n"], "hits": st["hits"],
                        "rate": round(100 * st["hits"] / st["n"], 1) if st["n"] else None, "base": WEIGHTS[k]}
    norm = sum(raw.values()) or 1
    learned = {k: round(v / norm * sum(WEIGHTS.values()), 4) for k, v in raw.items()}
    active = total >= MIN_EVALS
    for k in out_stats:
        out_stats[k]["weight"] = learned[k] if active else WEIGHTS[k]
    # fontes: só com pelo menos 5 casos; fator de 0,7 a 1,3 sobre a credibilidade de base
    sources = {}
    for p, d in src.items():
        if d["n"] >= 5:
            acc = _shrunk(d["hits"], d["n"])
            sources[p] = {"n": d["n"], "hits": d["hits"], "rate": round(100 * d["hits"] / d["n"], 1),
                          "factor": round(min(1.3, max(0.7, 1 + (acc - 0.5) * 1.5)), 3)}
    # segmentos: taxa de acerto e média; regras automáticas de exigência para compra/venda por tipo de ativo
    segments, rules = {}, {}
    for key, d in seg.items():
        segments[key] = {"n": d["n"], "hits": d["hits"], "rate": round(100 * d["hits"] / d["n"], 1), "avg": round(d["sum"] / d["n"], 2)}
        if key.startswith("rule:") and d["n"] >= 15:
            r = d["hits"] / d["n"]
            rules[key[5:]] = 10 if r < 0.40 else 5 if r < 0.47 else -5 if r > 0.60 else 0
    data = {"active": active, "evaluated": total, "min": MIN_EVALS, "weights": learned if active else None,
            "stats": out_stats, "sources": sources, "segments": segments, "rules": {k: v for k, v in rules.items() if v},
            "updated_at": utcnow().isoformat()}
    data["log"] = _changes(prev, data) + (prev.get("log") or [])[:59]
    set_state(s, KEY, data)
    global _SRC_CACHE
    _SRC_CACHE = (utcnow(), {p: v["factor"] for p, v in sources.items()})
    return data


def _changes(prev: dict, now: dict) -> list[dict]:
    """O que a app aprendeu desde a última vez, em frases simples (só quando muda alguma coisa)."""
    day = utcnow().date().isoformat()
    msgs = []
    if now["active"] and not prev.get("active"):
        msgs.append(f"Com {now['evaluated']} recomendações avaliadas, a app passou a ajustar sozinha o peso de cada análise.")
    pw, nw = prev.get("weights") or {}, now.get("weights") or {}
    for k, w in nw.items():
        old = pw.get(k, WEIGHTS[k])
        rate = now["stats"][k]["rate"]
        if old and abs(w / old - 1) >= 0.08:
            why = f": acertou {str(rate).replace('.', ',')}% das vezes" if rate is not None else ""
            msgs.append(f"{NAMES[k]} passou a pesar {'mais' if w > old else 'menos'} na decisão ({(w / old - 1) * 100:+.0f}%){why}.")
    pr, nr = prev.get("rules") or {}, now.get("rules") or {}
    for k in set(pr) | set(nr):
        if pr.get(k, 0) != nr.get(k, 0):
            parts = k.split(":")
            t, side = parts[0], parts[1]
            v = nr.get(k, 0)
            what = f"{SIDE_PT[side]} em {TYPE_PT[t]}" + (f" com {REGIME_PT[parts[2]]}" if len(parts) > 2 else "")
            msgs.append(f"{what[:1].upper() + what[1:]}: " + ("a app passou a ser mais exigente, porque têm falhado mais do que acertado." if v > 0
                        else "a app passou a confiar um pouco mais, porque têm acertado bem." if v < 0 else "voltou à exigência normal."))
    ps, ns = prev.get("sources") or {}, now.get("sources") or {}
    for p, v in ns.items():
        o = (ps.get(p) or {}).get("factor", 1.0)
        if abs(v["factor"] - o) >= 0.1:
            msgs.append(f"Fonte {p}: {'mais' if v['factor'] > o else 'menos'} confiança ({v['hits']} de {v['n']} certas).")
    return [{"day": day, "text": m} for m in msgs]


_SRC_CACHE: tuple = (None, {})


def source_factor(publisher: str) -> float:
    """Fator aprendido para uma fonte de notícias (1,0 se ainda não há dados suficientes)."""
    global _SRC_CACHE
    at, m = _SRC_CACHE
    if at is None or (utcnow() - at).total_seconds() > 1800:
        try:
            from ..db import session_scope

            with session_scope() as s:
                d = get_state(s, KEY) or {}
            m = {p: v.get("factor", 1.0) for p, v in (d.get("sources") or {}).items()}
        except Exception:  # noqa: BLE001
            m = {}
        _SRC_CACHE = (utcnow(), m)
    return m.get((publisher or "").strip(), 1.0)


def current_rules(s: Session) -> dict[str, int]:
    """Exigência extra (pontos na opinião conjunta) por tipo de ativo e sentido, aprendida com os resultados."""
    return (get_state(s, KEY) or {}).get("rules") or {}


def current_weights(s: Session) -> dict[str, float] | None:
    """Pesos aprendidos, se já houver avaliações suficientes; senão None (usa os de base)."""
    d = get_state(s, KEY) or {}
    return d.get("weights") if d.get("active") else None


def summary(s: Session) -> dict:
    return get_state(s, KEY) or learn(s)


# ---------------------------------------------------------------- regras por estado do preço (aprendidas todos os dias)
# Cada recomendação é avaliada 3 dias de bolsa depois (sem esperar pelo fim do prazo), por estado do preço no momento:
#   "oversold"   = já tinha caído muito (RSI < 35, ou −15% em 20 dias, ou 7% abaixo da média de 20 dias)
#   "overbought" = já tinha subido muito (RSI > 70, ou +25% em 20 dias)
#   "normal"     = o resto
# Uma combinação (tipo, sentido, estado) que acerta menos de 45% fica bloqueada; se depois passar a acertar 55% ou mais,
# desbloqueia. Começa com o que os dados reais de novembro de 2026 mostraram (vendas depois de quedas fortes e compras
# depois de subidas fortes falharam a maior parte das vezes).
STATE_KEY = "state_rules"
STATE_DEFAULT_BLOCK = {"stock:SELL:oversold": True, "stock:BUY:overbought": True, "crypto:BUY:overbought": True}
STATE_MIN_N = 12


def price_state(m: dict | None, asset_type: str = "stock") -> str:
    m = m or {}
    rsi_, r20, sma = m.get("rsi14"), m.get("ret_20d"), m.get("sma20_dist")
    hot = 75 if asset_type == "crypto" else 70
    if (rsi_ is not None and rsi_ < 35) or (r20 is not None and r20 < -15) or (sma is not None and sma < -7):
        return "oversold"
    if (rsi_ is not None and rsi_ > hot) or (r20 is not None and r20 > (40 if asset_type == "crypto" else 25)):
        return "overbought"
    return "normal"


def learn_states(s: Session, days: int = 60) -> dict:
    import json as _json
    from datetime import timedelta as _td

    from ..models import PriceBar, Signal

    since = utcnow() - _td(days=days)
    rows = s.execute(select(Signal.asset_id, Signal.symbol, Signal.asset_type, Signal.signal, Signal.ref_price, Signal.created_at, Signal.metrics)
                     .where(Signal.created_at >= since, Signal.signal.in_(("BUY", "SELL")), Signal.is_demo.is_(False))
                     .order_by(Signal.created_at)).all()
    seen: dict[tuple, object] = {}
    buckets: dict[str, list[float]] = {}
    for aid, sym, at, sg, ref, ts, met in rows:
        k = (sym, sg, ts.isocalendar()[1])  # uma por ativo, sentido e semana (os sinais repetem-se ao longo do dia)
        if k in seen or not ref:
            continue
        seen[k] = 1
        bars = s.execute(select(PriceBar.close).where(PriceBar.asset_id == aid, PriceBar.interval == "1day", PriceBar.ts > ts)
                         .order_by(PriceBar.ts).limit(3)).scalars().all()
        if len(bars) < 3:
            continue
        ret = (bars[-1] / ref - 1) * 100 * (1 if sg == "BUY" else -1)
        m = met if isinstance(met, dict) else (_json.loads(met) if met else {})
        buckets.setdefault(f"{at}:{sg}:{price_state(m, at)}", []).append(ret)
    prev = (get_state(s, STATE_KEY) or {}).get("rules") or {}
    out = {}
    for key in set(buckets) | set(STATE_DEFAULT_BLOCK):
        xs = buckets.get(key, [])
        n = len(xs)
        rate = round(sum(1 for x in xs if x > 0) / n * 100, 1) if n else None
        was = prev.get(key, {}).get("block", STATE_DEFAULT_BLOCK.get(key, False))
        block = was
        if n >= STATE_MIN_N:
            if rate < 45:
                block = True
            elif rate >= 55:
                block = False
        out[key] = {"n": n, "rate": rate, "avg": round(sum(xs) / n, 2) if n else None, "block": block}
    set_state(s, STATE_KEY, {"at": utcnow().isoformat(), "rules": out})
    return out


def state_blocked(s: Session | None, key: str, rules: dict | None = None) -> bool:
    r = rules if rules is not None else ((get_state(s, STATE_KEY) or {}).get("rules") or {} if s is not None else {})
    return r.get(key, {}).get("block", STATE_DEFAULT_BLOCK.get(key, False))


def current_state_rules(s: Session) -> dict:
    return (get_state(s, STATE_KEY) or {}).get("rules") or {}
