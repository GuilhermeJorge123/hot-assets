"""Compras rápidas com a maior probabilidade de lucro, em QUALQUER fase do mercado.

Em vez de esperar por um padrão específico, cada ativo, todos os dias, é posto numa "situação" (a tendência dele,
quanto caiu ou subiu nos últimos 5 dias e o RSI de 2 dias). Para cada situação a app viu, em 20 anos, o que aconteceu
a seguir com vários planos de venda rápida (alvo pequeno, stop, até 5 sessões) e guarda o plano que mais vezes deu lucro.

Só passa uma situação se, nos anos que NÃO serviram para a escolher (teste), o alvo chegou na maioria das vezes
E o ganho médio por operação ficou positivo depois dos custos (acertar muito com prejuízo no total não conta).
"""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import date, datetime, timezone

from . import edge

log = logging.getLogger(__name__)

KEY = "quick_stats"
VERSION = 1
TARGETS = (0.5, 0.75, 1.0)  # alvo em múltiplos da variação diária normal (ATR)
STOPS = (1.5, 2.0, 3.0)
HOLD = 5  # sessões (cripto: dias)
STEP = {"stock": 3, "etf": 1, "crypto": 2}  # amostra um dia em cada N (o histórico é enorme)
MAX_STOCKS = 320  # ações usadas para aprender (as situações são iguais para todas)
MIN_TRAIN = {"stock": 400, "etf": 150, "crypto": 200}
MIN_TEST = {"stock": 150, "etf": 60, "crypto": 80}
MIN_HIT = 55.0
MIN_MEAN = 0.10  # % por operação, depois dos custos
TEST_FRACTION = 0.3


def bucket(x: dict, i: int) -> tuple | None:
    c, s200, r2, atr = x["c"][i], x["sma200"][i], x["rsi2"][i], x["atr"][i]
    if s200 is None or r2 is None or not atr or i < 5:
        return None
    trend = "up" if c > s200 else "dn"
    rb = 0 if r2 < 10 else 1 if r2 < 30 else 2 if r2 < 70 else 3 if r2 < 90 else 4
    z = (c / x["c"][i - 5] - 1) / (atr / c * math.sqrt(5))
    zb = 0 if z < -1.5 else 1 if z < -0.5 else 2 if z < 0.5 else 3 if z < 1.5 else 4
    return (trend, rb, zb)


TREND_PT = {"up": "está acima da sua média de 200 dias (tendência de subida)", "dn": "está abaixo da sua média de 200 dias (tendência de descida)"}
RSI_PT = ["o RSI de 2 dias está muito baixo (vendido em excesso)", "o RSI de 2 dias está baixo", "o RSI de 2 dias está a meio",
          "o RSI de 2 dias está alto", "o RSI de 2 dias está muito alto"]
MOVE_PT = ["caiu muito nos últimos 5 dias", "caiu nos últimos 5 dias", "pouco mexeu nos últimos 5 dias", "subiu nos últimos 5 dias",
           "subiu muito nos últimos 5 dias"]


def describe(b: tuple, what: str) -> str:
    t, rb, zb = b
    return f"{what[0].upper() + what[1:]} {TREND_PT[t]}, {MOVE_PT[zb]} e {RSI_PT[rb]}."


def _pick_stocks(syms: list[str]) -> set[str]:
    if len(syms) <= MAX_STOCKS:
        return set(syms)
    return set(sorted(syms, key=lambda s: hashlib.md5(s.encode()).hexdigest())[:MAX_STOCKS])


def study(data: dict) -> dict:
    """Aprende, para cada situação, o plano rápido com mais probabilidade de lucro (1x por dia)."""
    by_type: dict[str, list[str]] = {}
    for sym, (typ, _b) in data.items():
        by_type.setdefault(typ, []).append(sym)
    use = set()
    for typ, syms in by_type.items():
        use |= _pick_stocks(syms) if typ == "stock" else set(syms)
    # limites de datas por tipo (para o teste e para os 4 períodos)
    span: dict[str, list[date]] = {}
    for sym in use:
        typ, bars = data[sym]
        if len(bars) > 220:
            sp = span.setdefault(typ, [bars[210][0], bars[-1][0]])
            sp[0], sp[1] = min(sp[0], bars[210][0]), max(sp[1], bars[-1][0])
    agg: dict = {}
    plans = [(t, s) for t in TARGETS for s in STOPS]
    for sym in use:
        typ, bars = data[sym]
        if typ not in span or len(bars) < 230:
            continue
        lo, hi = span[typ]
        tot = (hi - lo).days or 1
        cut = date.fromordinal(lo.toordinal() + int(tot * (1 - TEST_FRACTION)))
        x = edge.indicators(bars)
        o, h, l, c = x["o"], x["h"], x["l"], x["c"]
        fee = edge.FEE[typ]
        n = len(bars)
        for i in range(210, n - HOLD - 1, STEP.get(typ, 2)):
            if not edge.tradable(x, i, typ):
                continue
            b = bucket(x, i)
            if b is None:
                continue
            e = o[i + 1]
            a = x["atr"][i] / c[i]
            if not e or a <= 0 or a * 100 > edge.MAX_ATR[typ]:
                continue
            d = x["d"][i]
            split = 1 if d >= cut else 0
            fold = min(3, int((d - lo).days / tot * 4))
            # primeiro dia em que toca cada alvo / cada stop (dia 0 = dia da compra)
            tdays, sdays, sfill = [], [], []
            for k in TARGETS:
                tp = e * (1 + k * a)
                tdays.append(next((j for j in range(HOLD) if h[i + 1 + j] >= tp), None))
            for k in STOPS:
                sp_ = e * (1 - k * a)
                jj = next((j for j in range(HOLD) if l[i + 1 + j] <= sp_), None)
                sdays.append(jj)
                sfill.append(min(sp_, o[i + 1 + jj]) if jj is not None and jj > 0 else sp_)
            last = c[i + HOLD]
            for pi, (tk, sk) in enumerate(plans):
                td, sd = tdays[TARGETS.index(tk)], sdays[STOPS.index(sk)]
                stopped = 0
                if sd is not None and (td is None or sd <= td):
                    r, hit, dd, stopped = (sfill[STOPS.index(sk)] / e - 1) * 100 - fee, 0, None, 1
                elif td is not None:
                    r, hit, dd = tk * a * 100 - fee, 1, td + 1
                else:
                    r, hit, dd = (last / e - 1) * 100 - fee, 0, None
                key = (typ, b, pi)
                g = agg.get(key)
                if g is None:
                    g = agg[key] = {"tr": [0, 0.0, 0, 0, 0, 0], "te": [0, 0.0, 0, 0, 0, 0], "f": [[0, 0.0] for _ in range(4)]}
                part = g["te" if split else "tr"]
                part[0] += 1
                part[1] += r
                part[2] += hit
                part[3] += dd or 0
                part[4] += 1 if (hit and dd <= 5) else 0
                part[5] += stopped
                g["f"][fold][0] += 1
                g["f"][fold][1] += r
    # escolhe, para cada situação, o plano com mais acertos no treino (com ganho médio positivo)
    best: dict = {}
    # 1.º: entre os planos com lucro no treino, o que mais acerta; se nenhum teve lucro, o "menos mau" (fica inativo)
    for (typ, b, pi), g in sorted(agg.items(), key=lambda kv: 0 if kv[1]["tr"][0] and kv[1]["tr"][1] / kv[1]["tr"][0] >= 0.05 else 1):
        tr = g["tr"]
        if tr[0] < MIN_TRAIN.get(typ, 200):
            continue
        hit_tr = tr[2] / tr[0] * 100
        good = tr[1] / tr[0] >= 0.05
        k = (typ, b)
        cur = best.get(k)
        if cur is not None and cur["_good"] and not good:
            continue
        better = cur is None or (good and (not cur["_good"] or hit_tr > cur["train_hit"])) or \
            (not good and not cur["_good"] and tr[1] / tr[0] > cur["train_mean"])
        if better:
            te = g["te"]
            best[k] = {"type": typ, "bucket": list(b), "plan": pi, "k2": plans[pi][0], "stop": plans[pi][1], "hold": HOLD,
                       "train_hit": round(hit_tr, 1), "train_mean": round(tr[1] / tr[0], 3), "train_n": tr[0],
                       "n": te[0], "hit": round(te[2] / te[0] * 100, 1) if te[0] else None,
                       "mean": round(te[1] / te[0], 3) if te[0] else None,
                       "days_to_target": round(te[3] / te[2]) if te[2] else None,
                       "stop_rate": round(te[5] / te[0] * 100, 1) if te[0] else None,
                       "folds_good": sum(1 for f in g["f"] if f[0] and f[1] / f[0] > 0), "_good": good}
    out = {}
    for (typ, b), v in best.items():
        good = v.pop("_good")
        v["active"] = bool(good and v["n"] >= MIN_TEST.get(typ, 100) and v["hit"] is not None and v["hit"] >= MIN_HIT
                           and v["train_hit"] >= MIN_HIT and (v["mean"] or 0) >= MIN_MEAN and v["folds_good"] >= 3)
        out[f"{typ}:{b[0]}:{b[1]}:{b[2]}"] = v
    return {"at": datetime.now(timezone.utc).isoformat(), "version": VERSION, "situations": out,
            "cut": {t: date.fromordinal(sp[0].toordinal() + int(((sp[1] - sp[0]).days or 1) * (1 - TEST_FRACTION))).isoformat()
                    for t, sp in span.items()}}


def scan_now(stats: dict, data: dict, skip: set[str], usdc: set[str], today: date | None = None) -> list[dict]:
    """Os ativos que, agora, estão numa situação que passou no teste. Formato igual ao dos Hot Assets."""
    sits = {k: v for k, v in (stats.get("situations") or {}).items() if v.get("active")}
    if not sits:
        return []
    today = today or datetime.now(timezone.utc).date()
    out = []
    for sym, (typ, bars) in data.items():
        if sym in skip or len(bars) < 220:
            continue
        x = edge.indicators(bars)
        i = len(bars) - 1
        if not edge.tradable(x, i, typ):
            continue
        b = bucket(x, i)
        v = sits.get(f"{typ}:{b[0]}:{b[1]}:{b[2]}") if b else None
        if not v:
            continue
        atr_pct = x["atr"][i] / x["c"][i] * 100
        if atr_pct > edge.MAX_ATR[typ] or v["stop"] * atr_pct > edge.MAX_STOP_SHORT[typ]:
            continue
        st = {"k1": v["k2"], "k2": v["k2"], "stop": v["stop"], "hold": v["hold"]}
        lv = edge.levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ)
        eu_lv = None
        if typ == "etf" and edge._UCITS.get(sym):
            u = edge._UCITS[sym]
            ep = u["price"]
            eu_lv = {"symbol": u["symbol"], "entry": ep, "take2": ep * (1 + lv["take2_pct"] / 100), "stop": ep * (1 + lv["stop_pct"] / 100), "premarket": False}
        elif typ == "stock":
            e = edge._EU_NOW.get(sym)
            if e and e.get("eurusd"):
                ep = e["price"]
                eu_lv = {"symbol": e["eu"], "entry": ep, "take2": ep * (1 + lv["take2_pct"] / 100), "stop": ep * (1 + lv["stop_pct"] / 100), "premarket": False}
            elif edge._FX.get("EURUSD"):
                ep = x["c"][i] / edge._FX["EURUSD"]
                eu_lv = {"symbol": sym, "entry": ep, "take2": ep * (1 + lv["take2_pct"] / 100), "stop": ep * (1 + lv["stop_pct"] / 100), "premarket": False, "fx": True}
        what = {"crypto": "a moeda", "etf": "o ETF"}.get(typ, "a ação")
        etf_name = None
        if typ == "etf":
            from .etfs import name_of

            etf_name = name_of(sym)
        out.append({"symbol": sym, "type": typ, "etf_name": etf_name, "usdc": sym in usdc, "eu": eu_lv, "setup": "situacao",
                    "setup_label": "Situação com alta probabilidade de lucro rápido",
                    "setup_why": describe(tuple(v["bucket"]), what) + " Em situações iguais no passado, o preço subiu um pouco nos dias seguintes na maioria das vezes.",
                    "signal_date": bars[i][0].isoformat(), "atr_pct": round(atr_pct, 2), "rsi14": round(x["rsi14"][i] or 0, 1),
                    "trend": "a subir" if v["bucket"][0] == "up" else "a descer", "also": [], "levels": lv,
                    "proof": {"n": v["n"], "mean": v["mean"], "win": v["hit"], "win_low": v["hit"], "excess": 0.0, "avg_days": v["days_to_target"],
                              "since": (stats.get("cut") or {}).get(typ), "folds_good": v["folds_good"], "hit": v["hit"], "hit_all": v["hit"],
                              "stop_rate": v.get("stop_rate"), "days_to_target": v["days_to_target"], "hit_5d": v["hit"], "regime": None, "regime_stats": None},
                    "hi252_dist": None,
                    "drop5": round((x["c"][i] / x["c"][i - 5] - 1) * 100, 1),
                    "drop20": round((x["c"][i] / x["c"][i - 20] - 1) * 100, 1)})
    return out


def rank_all(stats: dict, data: dict, usdc: set[str], today: date | None = None) -> list[dict]:
    """TODOS os ativos avaliados agora para uma compra rápida (até 5 sessões), com a nota de 0 a 100.
    Os que não passam no teste (lucro médio negativo, poucos casos ou poucos acertos) ficam com nota abaixo de 35
    e com o motivo: assim a lista inteira é coerente com os Hot Assets."""
    sits = stats.get("situations") or {}
    today = today or datetime.now(timezone.utc).date()
    out = []
    for sym, (typ, bars) in data.items():
        if len(bars) < 220 or (typ == "crypto" and sym not in usdc):
            continue
        x = edge.indicators(bars)
        i = len(bars) - 1
        if not edge.tradable(x, i, typ):
            continue
        b = bucket(x, i)
        key = f"{typ}:{b[0]}:{b[1]}:{b[2]}" if b else None
        v = sits.get(key) if key else None
        atr_pct = x["atr"][i] / x["c"][i] * 100
        what = {"crypto": "a moeda", "etf": "o ETF"}.get(typ, "a ação")
        row = {"symbol": sym, "type": typ, "price": x["c"][i], "situation": describe(b, what) if b else None}
        if not v or v.get("hit") is None:
            row.update(score=0, ok=False, reason="Nesta situação o histórico não tem um plano rápido com lucro.")
            out.append(row)
            continue
        st = {"k1": v["k2"], "k2": v["k2"], "stop": v["stop"], "hold": v["hold"]}
        lv = edge.levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ)
        o = {"type": typ, "usdc": sym in usdc, "quality": None, "levels": lv,
             "proof": {"hit": v["hit"], "mean": v["mean"], "folds_good": v["folds_good"]}}
        sc, _parts = edge.opportunity_score(o)
        reasons = []
        if (v["mean"] or 0) < MIN_MEAN:
            reasons.append(f"chega ao alvo em {round(v['hit'])}% das vezes, mas no total dá {v['mean']:+.2f}% por compra (os stops apagam os lucros)".replace(".", ","))
        if v["hit"] < MIN_HIT:
            reasons.append(f"só chega ao alvo em {round(v['hit'])}% das vezes")
        if v["n"] < MIN_TEST.get(typ, 100):
            reasons.append(f"poucos casos no teste ({v['n']})")
        if v["folds_good"] < 3:
            reasons.append("não funcionou na maior parte dos períodos do histórico")
        if atr_pct > edge.MAX_ATR[typ] or v["stop"] * atr_pct > edge.MAX_STOP_SHORT[typ]:
            reasons.append(f"o stop ficaria muito longe ({lv['stop_pct']}%)".replace(".", ","))
        ok_ = v.get("active") and not reasons
        if not ok_:
            sc = min(sc, 34)
        row.update(score=sc, ok=bool(ok_), hit=v["hit"], mean=v["mean"], n=v["n"], days=v["days_to_target"],
                   take2_pct=lv["take2_pct"], stop_pct=lv["stop_pct"],
                   reason=("Passa no teste: probabilidade alta e lucro no total." if ok_ else ("Não passa: " + "; ".join(reasons) + ".")))
        out.append(row)
    out.sort(key=lambda r: (r["score"], r.get("hit") or 0), reverse=True)
    return out
