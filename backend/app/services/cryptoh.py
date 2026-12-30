"""Trading rápido de cripto na Revolut X, em USDC, com velas de 1 hora.

- Dados: velas de 1 hora da Binance (grátis) das moedas que a Revolut X tem com par USDC, desde 2022.
- Custos reais da Revolut X: ordem limite (maker) 0%; ordem a mercado / stop (taker) 0,09%.
  O plano usa compra e venda no alvo com ordem limite (0%); só o stop e a saída por tempo pagam 0,09%.
- A cada hora, cada moeda está numa "situação" (tendência da última semana, RSI de 2 horas, movimento das
  últimas 6 horas). Para cada situação a app guarda, de 4 anos de histórico, o plano rápido (alvo pequeno,
  stop, máximo de horas) que mais vezes deu lucro, e mede-o à parte quando a Bitcoin está a subir e a descer.
- Só passa se, nos anos de teste, chegou ao alvo muitas vezes E deu lucro no total, também na fase atual da Bitcoin.
"""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from ..config import BASE_DIR

log = logging.getLogger(__name__)

URL = "https://data-api.binance.vision/api/v3/klines"
START_MS = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
KEY, NOW_KEY = "cryptoh_stats", "cryptoh_now"
VERSION = 1
TAKER, MAKER, BUF = 0.09, 0.0, 0.02
TARGETS = (0.5, 0.75, 1.0)  # alvo em múltiplos da variação normal de 1 hora (ATR de 24 h)
STOPS = (2.0, 3.0, 4.0)
HOLDS = (12, 24, 48)  # horas
STEP = 2
TEST_FRACTION = 0.35
MIN_TRAIN, MIN_TEST = 300, 150
MIN_HIT, MIN_MEAN = 70.0, 0.05
MIN_VOL24 = 2_000_000.0  # US$ negociados nas últimas 24 h


def folder() -> Path:
    d = BASE_DIR / "data" / "crypto_h1"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _f(sym: str) -> Path:
    return folder() / f"{sym}.json"


def load(sym: str) -> list[list]:
    f = _f(sym)
    try:
        return json.loads(f.read_text()) if f.exists() else []
    except Exception:  # noqa: BLE001
        return []


def sync(symbols: list[str], max_requests: int = 120) -> dict:
    """Descarrega/atualiza as velas de 1 hora (aos poucos: no máximo `max_requests` pedidos por chamada)."""
    used, done = 0, 0
    with httpx.Client(timeout=30, headers={"User-Agent": "HotAssetsAI/1.0"}) as c:
        for sym in symbols:
            rows = load(sym)
            t = (rows[-1][0] + 3_600_000) if rows else START_MS
            changed = False
            while used < max_requests and t < time.time() * 1000 - 3_600_000:
                r = None
                for _ in range(3):  # a Binance por vezes corta a ligação: tenta de novo em vez de falhar tudo
                    try:
                        r = c.get(URL, params={"symbol": f"{sym}USDT", "interval": "1h", "limit": 1000, "startTime": t})
                        break
                    except httpx.HTTPError:
                        time.sleep(1)
                if r is None:
                    break
                used += 1
                if r.status_code != 200:
                    break
                k = r.json()
                if not k:
                    break
                rows += [[x[0], float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[7])] for x in k if x[6] < time.time() * 1000]
                changed = True
                if len(k) < 1000:
                    break
                t = k[-1][0] + 3_600_000
            if changed:
                _f(sym).write_text(json.dumps(rows))
            if rows and rows[-1][0] >= time.time() * 1000 - 3 * 3_600_000:
                done += 1
    return {"requests": used, "up_to_date": done, "coins": len(symbols)}


# ---------------------------------------------------------------- indicadores
def _ema(x, n):
    a, e, out = 2 / (n + 1), None, [None] * len(x)
    for i, v in enumerate(x):
        e = v if e is None else e + a * (v - e)
        out[i] = e if i >= n else None
    return out


def _rsi(c, n):
    out, g, l_ = [None] * len(c), 0.0, 0.0
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        up, dn = max(d, 0), max(-d, 0)
        if i <= n:
            g += up / n
            l_ += dn / n
        else:
            g, l_ = (g * (n - 1) + up) / n, (l_ * (n - 1) + dn) / n
        if i >= n:
            out[i] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    return out


def _atr(h, l_, c, n=24):
    out, a = [None] * len(c), None
    for i in range(1, len(c)):
        tr = max(h[i] - l_[i], abs(h[i] - c[i - 1]), abs(l_[i] - c[i - 1]))
        a = tr if a is None else a + (tr - a) / n
        if i >= n:
            out[i] = a
    return out


def ind(rows: list[list]) -> dict:
    c = [r[4] for r in rows]
    h = [r[2] for r in rows]
    l_ = [r[3] for r in rows]
    v24, s = [0.0] * len(rows), 0.0
    for i, r in enumerate(rows):
        s += r[5]
        if i >= 24:
            s -= rows[i - 24][5]
        v24[i] = s
    return {"t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": h, "l": l_, "c": c, "e168": _ema(c, 168),
            "r2": _rsi(c, 2), "atr": _atr(h, l_, c), "v24": v24}


def bucket(x: dict, i: int) -> str | None:
    c, e, r2, a = x["c"][i], x["e168"][i], x["r2"][i], x["atr"][i]
    if e is None or r2 is None or not a or i < 6:
        return None
    ap = a / c
    z = (c / x["c"][i - 6] - 1) / (ap * math.sqrt(6))
    rb = 0 if r2 < 10 else 1 if r2 < 30 else 2 if r2 < 70 else 3 if r2 < 90 else 4
    zb = 0 if z < -1.5 else 1 if z < -0.5 else 2 if z < 0.5 else 3 if z < 1.5 else 4
    return f"{'U' if c > e else 'D'}{rb}{zb}"


def btc_regime(btc: list[list]) -> dict[int, str]:
    """Fase da Bitcoin a cada hora: acima ('up') ou abaixo ('down') da sua média de 50 dias."""
    c = [r[4] for r in btc]
    e = _ema(c, 1200)
    return {btc[i][0]: ("up" if c[i] > e[i] else "down") for i in range(len(btc)) if e[i]}


def study(symbols: list[str]) -> dict:
    btc = load("BTC")
    reg = btc_regime(btc) if btc else {}
    agg: dict = {}
    allt = [r[0] for s in symbols for r in load(s)[:1]]
    lo = min(allt) if allt else START_MS
    hi = int(time.time() * 1000)
    cut = lo + int((hi - lo) * (1 - TEST_FRACTION))
    plans = [(k, s_, hd) for k in TARGETS for s_ in STOPS for hd in HOLDS]
    for sym in symbols:
        rows = load(sym)
        if len(rows) < 2000:
            continue
        x = ind(rows)
        o, h, l_, c = x["o"], x["h"], x["l"], x["c"]
        n = len(rows)
        for i in range(200, n - max(HOLDS) - 3, STEP):
            if x["v24"][i] < MIN_VOL24:
                continue
            b = bucket(x, i)
            if b is None:
                continue
            ap = x["atr"][i] / c[i]
            lim = c[i] * (1 - BUF / 100)
            fi = i + 1 if l_[i + 1] <= lim else (i + 2 if l_[i + 2] <= lim else None)  # ordem limite: só enche se o preço descer até lá
            if fi is None:
                continue
            e = lim
            # primeira hora em que toca cada alvo e cada stop
            tt = [None] * len(TARGETS)
            ss = [None] * len(STOPS)
            sfill = [None] * len(STOPS)
            tps = [e * (1 + k * ap) for k in TARGETS]
            sps = [e * (1 - k * ap) for k in STOPS]
            for j in range(fi, min(n, fi + max(HOLDS) + 1)):
                for q, sp in enumerate(sps):
                    if ss[q] is None and l_[j] <= sp:
                        ss[q] = j - fi
                        sfill[q] = min(sp, o[j]) if j > fi else sp
                for q, tp in enumerate(tps):
                    if tt[q] is None and j > fi and h[j] >= tp:
                        tt[q] = j - fi
                if all(v is not None for v in ss) or all(v is not None for v in tt):
                    break
            ts = x["t"][i]
            part = 1 if ts >= cut else 0
            fold = min(3, int((ts - lo) / ((hi - lo) or 1) * 4))
            rg = reg.get(ts)
            for pi, (k, sk, hd) in enumerate(plans):
                qi, si = TARGETS.index(k), STOPS.index(sk)
                td, sd = tt[qi], ss[si]
                td = td if td is not None and td <= hd else None
                sd = sd if sd is not None and sd <= hd else None
                if sd is not None and (td is None or sd <= td):
                    r, hit, hrs = (sfill[si] / e - 1) * 100 - TAKER - BUF, 0, sd
                elif td is not None:
                    r, hit, hrs = k * ap * 100 - MAKER, 1, td
                else:
                    end = min(n - 1, fi + hd)
                    r, hit, hrs = (c[end] / e - 1) * 100 - TAKER - BUF, 0, hd
                key = (b, pi)
                g = agg.get(key)
                if g is None:
                    g = agg[key] = {"p": [[0, 0.0, 0, 0], [0, 0.0, 0, 0]], "f": [[0, 0.0] for _ in range(4)],
                                    "rg": {"up": [0, 0.0, 0], "down": [0, 0.0, 0]}}
                p = g["p"][part]
                p[0] += 1
                p[1] += r
                p[2] += hit
                p[3] += hrs if hit else 0
                g["f"][fold][0] += 1
                g["f"][fold][1] += r
                if rg and part:  # fase da Bitcoin, medida só no período de teste
                    gg = g["rg"][rg]
                    gg[0] += 1
                    gg[1] += r
                    gg[2] += hit
    best: dict = {}
    for (b, pi), g in agg.items():
        tr, te = g["p"]
        if tr[0] < MIN_TRAIN or te[0] < 30:
            continue
        good = tr[1] / tr[0] >= MIN_MEAN
        hit_tr = tr[2] / tr[0] * 100
        cur = best.get(b)
        better = cur is None or (good and (not cur["_good"] or hit_tr > cur["train_hit"])) or \
            (not good and not cur["_good"] and tr[1] / tr[0] > cur["train_mean"])
        if better:
            k, sk, hd = plans[pi]
            best[b] = {"bucket": b, "k": k, "stop": sk, "hours": hd, "_good": good,
                       "train_hit": round(hit_tr, 1), "train_mean": round(tr[1] / tr[0], 3), "train_n": tr[0],
                       "n": te[0], "hit": round(te[2] / te[0] * 100, 1), "mean": round(te[1] / te[0], 3),
                       "hours_to_target": round(te[3] / te[2], 1) if te[2] else None,
                       "folds_good": sum(1 for f in g["f"] if f[0] and f[1] / f[0] > 0),
                       "regime": {k_: ({"n": v[0], "mean": round(v[1] / v[0], 3), "hit": round(v[2] / v[0] * 100, 1)} if v[0] else None)
                                  for k_, v in g["rg"].items()}}
    for v in best.values():
        good = v.pop("_good")
        v["active"] = bool(good and v["n"] >= MIN_TEST and v["hit"] >= MIN_HIT and v["train_hit"] >= MIN_HIT
                           and v["mean"] >= MIN_MEAN and v["folds_good"] >= 3)
    return {"at": datetime.now(timezone.utc).isoformat(), "version": VERSION, "situations": best,
            "cut": datetime.fromtimestamp(cut / 1000, tz=timezone.utc).date().isoformat()}


SIT_PT = {"U": "a subir na última semana", "D": "a descer na última semana"}
RSI_PT = ["muito vendida nas últimas horas", "vendida nas últimas horas", "a meio", "comprada nas últimas horas", "muito comprada nas últimas horas"]
MOV_PT = ["caiu muito nas últimas 6 horas", "caiu nas últimas 6 horas", "pouco mexeu nas últimas 6 horas", "subiu nas últimas 6 horas",
          "subiu muito nas últimas 6 horas"]


def describe(b: str) -> str:
    return f"Está {SIT_PT[b[0]]}, {MOV_PT[int(b[2])]} e está {RSI_PT[int(b[1])]}."


def now(stats: dict, symbols: list[str]) -> dict:
    """Todas as moedas avaliadas na última hora fechada, da melhor para a pior, com o plano em USDC."""
    from .edge import _clamp

    sits = stats.get("situations") or {}
    btc = load("BTC")
    reg = btc_regime(btc) if btc else {}
    rnow = reg[max(reg)] if reg else None
    out = []
    for sym in symbols:
        rows = load(sym)
        if len(rows) < 300:
            continue
        x = ind(rows[-400:])
        i = len(x["c"]) - 1
        b = bucket(x, i)
        v = sits.get(b) if b else None
        price = x["c"][i]
        row = {"symbol": sym, "price": price, "at": datetime.fromtimestamp(x["t"][i] / 1000 + 3600, tz=timezone.utc).isoformat(),
               "situation": describe(b) if b else None, "regime": rnow}
        if not v or x["v24"][i] < MIN_VOL24:
            row.update(score=0, ok=False, reason="Pouco negociada nas últimas 24 h." if v else "Sem plano rápido com histórico suficiente nesta situação.")
            out.append(row)
            continue
        ap = x["atr"][i] / price
        rs = (v.get("regime") or {}).get(rnow) if rnow else None
        hit = min(v["hit"], rs["hit"]) if rs and rs["n"] >= 60 else v["hit"]
        mean_now = rs["mean"] if rs and rs["n"] >= 60 else v["mean"]
        reasons = []
        if not v["active"]:
            if v["mean"] < MIN_MEAN:
                reasons.append(f"no total deu {v['mean']:+.2f}% por compra".replace(".", ","))
            if v["hit"] < MIN_HIT:
                reasons.append(f"só chegou ao alvo em {round(v['hit'])}% das vezes")
            if v["folds_good"] < 3:
                reasons.append("não funcionou na maior parte dos períodos")
        if rs and rs["n"] >= 60 and rs["mean"] <= 0:
            reasons.append(f"com a Bitcoin {'a subir' if rnow == 'up' else 'a descer'} (como agora) deu {rs['mean']:+.2f}% por compra".replace(".", ","))
        ok = not reasons
        tgt, stp = v["k"] * ap * 100, -v["stop"] * ap * 100
        eff = (mean_now or 0) / abs(stp) if stp else 0
        score = round(_clamp((hit - 50) / 40) * 60 + _clamp(eff / 0.05) * 25 + v["folds_good"] / 4 * 15)
        if not ok:
            score = min(score, 34)
        lim = price * (1 - BUF / 100)
        row.update(score=score, ok=ok, hit=hit, mean=mean_now, n=v["n"], hours=v["hours"], hours_to_target=v["hours_to_target"],
                   buy=lim, target=lim * (1 + tgt / 100), stop=lim * (1 + stp / 100), target_pct=round(tgt, 2), stop_pct=round(stp, 2),
                   until=(datetime.now(timezone.utc) + timedelta(hours=v["hours"])).isoformat(),
                   reason=("Passa no teste: acerta muito e dá lucro no total, também com a Bitcoin como está agora." if ok
                           else "Não passa: " + "; ".join(reasons) + "."))
        out.append(row)
    out.sort(key=lambda r: (r["score"], r.get("hit") or 0), reverse=True)
    return {"at": datetime.now(timezone.utc).isoformat(), "regime": rnow, "items": out}
