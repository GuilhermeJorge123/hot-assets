"""Indicadores quantitativos calculados a partir de barras diárias reais."""
from __future__ import annotations

import math
from statistics import mean, pstdev


def rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) <= period:
        return None
    gains, losses = [], []
    for a, b in zip(closes[-period - 1 : -1], closes[-period:]):
        d = b - a
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag, al = mean(gains), mean(losses)
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def _ema(xs: list[float], k: int) -> list[float]:
    a = 2 / (k + 1)
    out = [xs[0]]
    for x in xs[1:]:
        out.append(a * x + (1 - a) * out[-1])
    return out


def compute(closes: list[float], volumes: list[float] | None = None) -> dict:
    """closes/volumes em ordem cronológica; o último elemento é a sessão mais recente."""
    n = len(closes)
    f: dict = {"bars": n}
    if n < 2:
        return f

    def ret(k: int) -> float | None:
        return (closes[-1] / closes[-1 - k] - 1) * 100 if n > k and closes[-1 - k] else None

    f["ret_1d"], f["ret_5d"], f["ret_20d"] = ret(1), ret(5), ret(20)
    rets = [(closes[i] / closes[i - 1] - 1) * 100 for i in range(max(1, n - 20), n) if closes[i - 1]]
    if len(rets) >= 5:
        f["vol_daily"] = pstdev(rets)
        f["vol_ann"] = f["vol_daily"] * math.sqrt(252)
    if n >= 20:
        sma = mean(closes[-20:])
        f["sma20_dist"] = (closes[-1] / sma - 1) * 100
    f["rsi14"] = rsi(closes)
    # indicadores para o agente do gráfico
    if n >= 50:
        f["sma50_dist"] = (closes[-1] / mean(closes[-50:]) - 1) * 100
    if n >= 25:
        f["sma20_slope"] = (mean(closes[-20:]) / mean(closes[-25:-5]) - 1) * 100  # inclinação da média de 20 em 5 dias
    if n >= 35:
        e12, e26 = _ema(closes, 12), _ema(closes, 26)
        macd = [a - b for a, b in zip(e12[-len(e26):], e26)]
        sig = _ema(macd, 9)
        f["macd_hist"] = (macd[-1] - sig[-1]) / closes[-1] * 100  # em % do preço
        f["macd_hist_prev"] = (macd[-2] - sig[-2]) / closes[-2] * 100
    if n >= 21:
        f["high20_dist"] = (closes[-1] / max(closes[-21:-1]) - 1) * 100  # >0: rompeu o máximo de 20 dias
        f["low20_dist"] = (closes[-1] / min(closes[-21:-1]) - 1) * 100  # <0: perdeu o mínimo de 20 dias
    window = closes[-250:]
    f["drawdown"] = (closes[-1] / max(window) - 1) * 100  # distância ao máximo do último ano (ou do histórico disponível)
    if volumes and len(volumes) >= 6:
        # ignora a sessão corrente se ainda não tem volume (barra ao vivo)
        vols = volumes if volumes[-1] > 0 else volumes[:-1]
        hist = [v for v in vols[-21:-1] if v > 0]
        if hist and vols[-1] > 0:
            f["volume_ratio"] = vols[-1] / mean(hist)
    return f
