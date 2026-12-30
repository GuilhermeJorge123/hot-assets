"""Trading de cripto SEM stop na Revolut X, sempre em USDC (nunca volta a euros).

A regra do utilizador: compra a melhor moeda do momento, põe logo uma ordem de venda (limite, 0% de taxa) com um lucro
pequeno e só vende com lucro. Se o preço descer, deixa estar até chegar ao alvo.

O que a app mede, em velas de 1 hora desde 2021 (23 moedas da Revolut X com par USDC):
- quantas vezes o alvo chegou em 24 horas, 7 dias, 30 dias e 60 dias;
- quanto tempo demorou normalmente;
- quanto chegou a cair antes de vender (o "pior momento" enquanto se espera);
- quantas vezes ficou preso mais de 60 dias (o risco real de não usar stop).
Escolhe, para cada moeda, o alvo que dá mais lucro numa semana (alvo × probabilidade de chegar em 7 dias).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import cryptoh

log = logging.getLogger(__name__)

KEY, NOW_KEY = "nostop_stats", "nostop_now"
VERSION = 2
# alvo em múltiplos da variação normal de 1 hora da própria moeda (ATR de 24 h): numa moeda calma 1,5× pode ser +1%,
# numa agitada +3%. Assim o alvo adapta-se a cada moeda e a cada momento, em vez de ser sempre a mesma %.
K = (1.0, 1.5, 2.0, 3.0, 4.0)
PROFILES = {"certo": 1.0, "equilibrado": 1.5, "lucro": 3.0}
PROFILE_PT = {"certo": "mais certo", "equilibrado": "equilibrado", "lucro": "mais lucro por venda"}
MAXH = 1440  # 60 dias
STEP = 8
BUF = 0.0002


def study(symbols: list[str]) -> dict:
    """Para cada situação (e fase da Bitcoin): com cada alvo, quantas vezes chegou em 24 h, 7 dias, 30 e 60 dias,
    quanto tempo demorou e quanto desceu antes de chegar."""
    btc = cryptoh.load("BTC")
    reg = cryptoh.btc_regime(btc) if btc else {}
    agg: dict = {}
    for sym in symbols:
        rows = cryptoh.load(sym)
        if len(rows) < 3000:
            continue
        x = cryptoh.ind(rows)
        h, l_, c = x["h"], x["l"], x["c"]
        n = len(c)
        for i in range(200, n - MAXH - 3, STEP):
            if x["v24"][i] < cryptoh.MIN_VOL24:
                continue
            b = cryptoh.bucket(x, i)
            if b is None:
                continue
            ap = x["atr"][i] / c[i]
            e = c[i] * (1 - BUF)
            fi = i + 1 if l_[i + 1] <= e else (i + 2 if l_[i + 2] <= e else None)
            if fi is None:
                continue
            lv = [e * (1 + k * ap) for k in K]
            hit = [None] * len(K)
            mae, q = 0.0, 0
            for j in range(fi + 1, fi + MAXH):
                lo = l_[j] / e - 1
                if lo < mae:
                    mae = lo
                while q < len(K) and h[j] >= lv[q]:
                    hit[q] = (j - fi, mae)
                    q += 1
                if q == len(K):
                    break
            rg = reg.get(x["t"][i], "?")
            for key in ((b, rg), (b, "all"), ("ALL", "all")):
                g = agg.setdefault(key, {"n": 0, "t": [[0, 0, 0, 0, [], []] for _ in K]})
                g["n"] += 1
                for z, hv in enumerate(hit):
                    tt = g["t"][z]
                    if hv is None:
                        continue
                    hrs, m = hv
                    tt[0] += hrs <= 24
                    tt[1] += hrs <= 168
                    tt[2] += hrs <= 720
                    tt[3] += 1
                    tt[4].append(hrs)
                    tt[5].append(m)
    out: dict = {}
    for (b, rg), g in agg.items():
        n = g["n"]
        if n < 60:
            continue
        opts = []
        for z, tt in enumerate(g["t"]):
            hs, ms = sorted(tt[4]), sorted(tt[5])
            opts.append({"k": K[z], "p24": round(tt[0] / n * 100, 1), "p7d": round(tt[1] / n * 100, 1), "p30d": round(tt[2] / n * 100, 1),
                         "p60d": round(tt[3] / n * 100, 1), "median_hours": hs[len(hs) // 2] if hs else None,
                         "dip_median": round(ms[len(ms) // 2] * 100, 1) if ms else None, "dip_bad": round(ms[len(ms) // 10] * 100, 1) if ms else None})
        out[f"{b}:{rg}"] = {"n": n, "opts": opts}
    return {"at": datetime.now(timezone.utc).isoformat(), "version": VERSION, "situations": out}


def now(stats: dict, symbols: list[str], profile: str = "equilibrado") -> dict:
    """Cada moeda, na situação em que está agora: as opções de alvo (com a % certa para essa moeda) e a recomendada."""
    sits = stats.get("situations") or {}
    btc = cryptoh.load("BTC")
    reg = cryptoh.btc_regime(btc) if btc else {}
    rnow = reg[max(reg)] if reg else None
    kp = PROFILES.get(profile, 1.5)
    items = []
    for sym in symbols:
        rows = cryptoh.load(sym)
        if len(rows) < 300:
            continue
        x = cryptoh.ind(rows[-200:])
        i = len(x["c"]) - 1
        if x["v24"][i] < cryptoh.MIN_VOL24:
            continue
        b = cryptoh.bucket(x, i)
        st = None
        for key in ((f"{b}:{rnow}", 150), (f"{b}:all", 150), ("ALL:all", 0)):
            s_ = sits.get(key[0])
            if s_ and s_["n"] >= key[1]:
                st = s_
                break
        if not st:
            continue
        ap = x["atr"][i] / x["c"][i] * 100
        opts = [{**o, "pct": round(o["k"] * ap, 2)} for o in st["opts"]]
        rec = min(opts, key=lambda o: abs(o["k"] - kp))
        price = x["c"][i]
        buy = price * (1 - BUF)
        miss60 = round(100 - rec["p60d"], 1)
        # nota: chegar depressa e quase sempre (e não ficar preso), com lucro que valha a pena
        score = round(max(0.0, min(1.0, (rec["p7d"] - 60) / 35)) * 45 + max(0.0, min(1.0, (rec["p24"] - 20) / 60)) * 25
                      + max(0.0, 1 - miss60 / 20) * 15 + max(0.0, min(1.0, rec["pct"] / 3)) * 15)
        if ap > 1.5:  # moeda muito agitada: se ficar presa, a queda costuma ser muito maior (menos nota)
            score = max(0, score - round(min(25, (ap - 1.5) * 12)))
        items.append({"symbol": sym, "price": price, "score": score, "target_pct": rec["pct"], "buy": buy, "sell": buy * (1 + rec["pct"] / 100),
                      "p24": rec["p24"], "p7d": rec["p7d"], "p30d": rec["p30d"], "p60d": rec["p60d"], "miss60": miss60,
                      "median_hours": rec["median_hours"], "dip_median": rec["dip_median"], "dip_bad": rec["dip_bad"], "n": st["n"],
                      "situation": cryptoh.describe(b) if b else None, "atr_pct": round(ap, 2), "regime": rnow, "options": opts})
    items.sort(key=lambda r: (r["score"], r["p7d"]), reverse=True)
    return {"at": datetime.now(timezone.utc).isoformat(), "regime": rnow, "profile": profile, "items": items}


def hold_odds(stats: dict, sym: str, down_pct: float, target_pct: float) -> dict | None:
    """Para quem já está dentro: no histórico geral, quantas compras chegaram a um alvo destes em 30 e 60 dias."""
    st = (stats.get("situations") or {}).get("ALL:all")
    if not st:
        return None
    o = st["opts"][1]
    return {"p30d": o["p30d"], "p60d": o["p60d"], "median_hours": o["median_hours"]}
