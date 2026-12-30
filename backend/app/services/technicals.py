"""Análise técnica completa a partir das barras diárias (até ~400 dias).

Indicadores: médias móveis de 20, 50 e 200 dias (e cruzamentos), MACD, RSI(14), Estocástico(14,3), Bandas de
Bollinger(20,2), ATR(14), ADX(14) com +DI/−DI, OBV, volume face à média, variação a 1, 3, 6 e 12 meses,
distância aos máximos/mínimos de 52 semanas e suporte/resistência dos últimos 60 dias.
"""
from __future__ import annotations

from statistics import mean, pstdev


def sma(xs: list[float], n: int) -> float | None:
    return mean(xs[-n:]) if len(xs) >= n else None


def ema_series(xs: list[float], n: int) -> list[float]:
    a = 2 / (n + 1)
    out = [xs[0]]
    for x in xs[1:]:
        out.append(a * x + (1 - a) * out[-1])
    return out


def rsi(closes: list[float], n: int = 14) -> float | None:
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def true_ranges(h, l, c):
    return [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]


def adx(h, l, c, n: int = 14) -> tuple[float, float, float] | None:
    """(ADX, +DI, −DI) pelo método de Wilder."""
    if len(c) < 2 * n + 1:
        return None
    tr = true_ranges(h, l, c)
    pdm = [max(h[i] - h[i - 1], 0) if (h[i] - h[i - 1]) > (l[i - 1] - l[i]) else 0 for i in range(1, len(c))]
    mdm = [max(l[i - 1] - l[i], 0) if (l[i - 1] - l[i]) > (h[i] - h[i - 1]) else 0 for i in range(1, len(c))]

    def wilder(xs):
        s = sum(xs[:n])
        out = [s]
        for x in xs[n:]:
            s = s - s / n + x
            out.append(s)
        return out

    atr_, p_, m_ = wilder(tr), wilder(pdm), wilder(mdm)
    pdi = [100 * p / a if a else 0 for p, a in zip(p_, atr_)]
    mdi = [100 * m / a if a else 0 for m, a in zip(m_, atr_)]
    dx = [100 * abs(p - m) / (p + m) if (p + m) else 0 for p, m in zip(pdi, mdi)]
    if len(dx) < n:
        return None
    a = mean(dx[:n])
    for x in dx[n:]:
        a = (a * (n - 1) + x) / n
    return a, pdi[-1], mdi[-1]


def compute(bars: list[tuple]) -> dict:
    """bars: [(data, abertura, máximo, mínimo, fecho, volume)] por ordem cronológica."""
    if len(bars) < 21:
        return {"bars": len(bars)}
    h = [b[2] for b in bars]
    l = [b[3] for b in bars]
    c = [b[4] for b in bars]
    v = [b[5] or 0 for b in bars]
    p = c[-1]
    f: dict = {"bars": len(c), "price": p}
    for n in (20, 50, 200):
        m = sma(c, n)
        if m:
            f[f"sma{n}"] = m
            f[f"dist{n}"] = (p / m - 1) * 100
    if len(c) >= 220:
        f["sma200_slope"] = (sma(c, 200) / mean(c[-220:-20]) - 1) * 100
    if len(c) >= 220:  # precisa de 20 dias de médias de 200 completas
        s50 = [mean(c[i - 50:i]) for i in range(len(c) - 20, len(c) + 1)]
        s200 = [mean(c[i - 200:i]) for i in range(len(c) - 20, len(c) + 1)]
        f["golden"] = s50[-1] > s200[-1]
        f["cross_recent"] = (s50[0] > s200[0]) != (s50[-1] > s200[-1])
    if len(c) >= 35:
        e12, e26 = ema_series(c, 12), ema_series(c, 26)
        macd = [a - b for a, b in zip(e12, e26)]
        sig = ema_series(macd, 9)
        f["macd_hist"] = (macd[-1] - sig[-1]) / p * 100
        f["macd_hist_prev"] = (macd[-2] - sig[-2]) / c[-2] * 100
        f["macd_cross_up"] = macd[-1] > sig[-1] and macd[-4] <= sig[-4]
        f["macd_cross_down"] = macd[-1] < sig[-1] and macd[-4] >= sig[-4]
    f["rsi"] = rsi(c)
    if len(c) >= 17:
        ks = []
        for i in range(len(c) - 3, len(c)):
            hh, ll = max(h[i - 13:i + 1]), min(l[i - 13:i + 1])
            ks.append(100 * (c[i] - ll) / (hh - ll) if hh > ll else 50)
        f["stoch_k"], f["stoch_d"] = ks[-1], mean(ks)
    if len(c) >= 20:
        m, sd = mean(c[-20:]), pstdev(c[-20:])
        if sd:
            f["boll_b"] = (p - (m - 2 * sd)) / (4 * sd)
            f["boll_width"] = 4 * sd / m * 100
    tr = true_ranges(h, l, c)
    if len(tr) >= 14:
        f["atr_pct"] = mean(tr[-14:]) / p * 100
    a = adx(h, l, c)
    if a:
        f["adx"], f["pdi"], f["mdi"] = a
    if len(c) >= 41 and any(v):
        obv = [0.0]
        for i in range(1, len(c)):
            obv.append(obv[-1] + (v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0))
        span = max(abs(x) for x in obv[-40:]) or 1
        f["obv_trend"] = (obv[-1] - obv[-21]) / span  # −1..1 aprox.
        f["price_trend20"] = (c[-1] / c[-21] - 1) * 100
        v20, v60 = mean(v[-20:]), mean(v[-60:]) if len(v) >= 60 else mean(v)
        f["vol_ratio"] = v20 / v60 if v60 else None
    for n, k in ((21, "roc1m"), (63, "roc3m"), (126, "roc6m"), (252, "roc12m")):
        if len(c) > n:
            f[k] = (p / c[-n - 1] - 1) * 100
    if len(c) >= 253:
        f["mom12_1"] = (c[-22] / c[-253] - 1) * 100  # momento de 12 meses sem o último mês (usado por profissionais)
    w = c[-252:]
    f["high52"], f["low52"] = max(h[-252:]), min(l[-252:])
    f["from_high52"] = (p / f["high52"] - 1) * 100
    f["from_low52"] = (p / f["low52"] - 1) * 100
    if len(c) >= 65:
        f["resistance"], f["support"] = max(h[-65:-5]), min(l[-65:-5])
    f["weeks52_full"] = len(w) >= 240
    return f
