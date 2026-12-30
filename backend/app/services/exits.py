"""Níveis de saída de cada posição: vender se descer a X (proteção) e vender se subir a Y (alvo).

Não são números fixos: são recalculados sempre que a carteira é vista (a cada 15 segundos), com
- o gráfico do momento: variação média diária (ATR), suporte, resistência, máximo de 52 semanas, máximo desde a compra;
- a análise atual dos agentes (notícias, valor, potencial, previsões, gráfico): sinal forte de compra dá mais espaço
  e um alvo mais ambicioso; análise a enfraquecer aperta a proteção e aproxima o alvo;
- o preço-alvo dos analistas (ações).

Regras de memória (por utilizador e posição):
- a proteção nunca desce (só sobe, a acompanhar os ganhos), exceto se comprares mais (o custo médio muda);
- o alvo só sobe com análise forte; com análise fraca ou negativa só pode descer (realizar lucro mais cedo).
Ao chegar ao alvo: se a análise continuar forte, o alvo e a proteção sobem; senão, a indicação é vender.
Os níveis vêm na moeda e na bolsa onde compraste (ex.: Xetra em €), convertidos pela relação entre os preços.
"""
from __future__ import annotations

from datetime import datetime

from ..models import Signal, utcnow

FLOOR_PCT = {"crypto": 15.0}  # perda máxima sobre o custo médio
DEFAULT_FLOOR_PCT = 10.0
CAP_UP = {"crypto": 0.60}  # alvo no máximo +60% (cripto) / +35% (ações) acima do preço
DEFAULT_CAP_UP = 0.35


def _n(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def _mode(sig: Signal | None, fresh: bool) -> str:
    """strong (sinal forte de compra), positive, neutral, negative, sell (sinal forte de venda)."""
    if not sig or not fresh:
        return "neutral"
    if sig.signal == "BUY":
        return "strong"
    if sig.signal == "SELL":
        return "sell"
    comp = (sig.components or {}).get("composite") or 0
    news = (sig.components or {}).get("news_score")
    if comp <= -10 or (news is not None and news <= -25):
        return "negative"
    return "positive" if comp >= 10 else "neutral"


HORIZON_FLOOR = {"short": {"stock": 7.0, "crypto": 12.0}, "medium": {"stock": 10.0, "crypto": 15.0}, "long": {"stock": 20.0, "crypto": 30.0}}
HORIZON_K = {"short": -0.5, "medium": 0.0, "long": 1.5}


def compute(pos: dict, sig: Signal | None, tech: dict | None, fund: dict | None, parent_price: float | None,
            bars: list[tuple], prev: dict | None, fresh: bool, invalidation: float | None = None,
            now: datetime | None = None, horizon: str = "medium") -> dict | None:
    """Plano de saída da posição na moeda da cotação comprada. Devolve None sem preço ou custo."""
    now = now or utcnow()
    price, avg = pos.get("price"), pos.get("avg_cost")
    if not price or not avg:
        return None
    tech = dict(tech or {})
    if parent_price is None and tech.get("price") and abs(tech["price"] / price - 1) > 0.25:
        # histórico desatualizado face ao preço de agora: usa só a oscilação (ATR em %), não os níveis do gráfico
        tech = {"atr_pct": tech.get("atr_pct")}
    elif parent_price and tech.get("price") and abs(tech["price"] / parent_price - 1) > 0.25:
        tech = {"atr_pct": tech.get("atr_pct")}
    crypto = pos.get("asset_type") == "crypto"
    r = price / parent_price if parent_price else 1.0  # nível na cotação principal → cotação comprada
    atr = (tech.get("atr_pct") or (4.0 if crypto else 2.0)) / 100 * price
    mode = _mode(sig, fresh)
    same = bool(prev) and abs((prev.get("avg_cost") or 0) - avg) <= avg * 1e-6 and prev.get("horizon", "medium") == horizon

    # ---------------- proteção (vender se descer a X)
    horizon = horizon if horizon in HORIZON_FLOOR else "medium"
    floor_pct = HORIZON_FLOOR[horizon]["crypto" if crypto else "stock"]
    floor = avg * (1 - floor_pct / 100)
    k = (3.0 if crypto else 2.5) + HORIZON_K[horizon] + {"strong": 0.5, "positive": 0.0, "neutral": -0.25, "negative": -0.75, "sell": -1.0}[mode]
    since = pos.get("first_buy")
    day0 = since.date() if isinstance(since, datetime) else None
    hi = max([b[4] for b in bars if day0 is None or b[0] >= day0] or [0]) * r
    hi = max(hi, price)
    cands = {"cost": floor}
    if hi > avg * 1.02:  # só protege o lucro depois de o preço ter subido
        cands["trail"] = hi - k * atr
    sup = tech.get("support")
    if sup and sup * r < price - 0.5 * atr:
        cands["support"] = sup * r - 0.5 * atr
    if invalidation and invalidation < price:
        cands["signal"] = invalidation
    tech_best = max((v for key, v in cands.items() if key in ("trail", "support", "signal")), default=None)
    stop, basis = floor, "cost"
    if tech_best is not None:
        tech_best = min(tech_best, price - 1.0 * atr)  # nunca a menos de 1 dia normal de oscilação
        if tech_best > floor:
            stop = tech_best
            basis = max(("trail", "support", "signal"), key=lambda kk: cands.get(kk, -1e18))
    raised = False
    if same and prev.get("stop") and prev["stop"] > stop:
        stop, basis = prev["stop"], prev.get("stop_basis", basis)  # a proteção nunca desce
    elif same and prev.get("stop") and stop > prev["stop"] * 1.0005:
        raised = True

    # ---------------- alvo (vender se subir a Y)
    lv = {"resistance": (tech.get("resistance") or 0) * r, "high52": (tech.get("high52") or 0) * r}
    if not crypto and fund and fund.get("target_mean") and (fund.get("n_analysts") or 0) >= 3:
        lv["analysts"] = fund["target_mean"] * r
    if horizon == "long" and not crypto and fund and fund.get("target_high") and (fund.get("n_analysts") or 0) >= 3:
        lv["analysts"] = max(lv.get("analysts") or 0, fund["target_high"] * r)
    min_up = {"strong": 2.5, "positive": 1.5, "neutral": 1.25, "negative": 1.0, "sell": 0.75}[mode]
    valid = {kk: v for kk, v in lv.items() if v and v >= price + min_up * atr}
    cap = price * (1 + CAP_UP.get(pos["asset_type"], DEFAULT_CAP_UP) * {"short": 0.5, "medium": 1.0, "long": 1.8}[horizon])
    if mode == "strong":
        far = max([price + 3.5 * atr] + list(valid.values()))
        target = min(far, cap)
        tbasis = max(valid, key=valid.get) if valid and max(valid.values()) == far and far <= cap else "atr"
    else:
        if valid:
            tbasis = min(valid, key=valid.get)
            target = min(valid[tbasis], cap)
        else:
            tbasis, target = "atr", price + (min_up + 1.0) * atr
    hit = bool(same and prev.get("target") and price >= prev["target"])
    if same and prev.get("target") and not hit:
        if mode == "strong":
            if prev["target"] > target:
                target, tbasis = prev["target"], prev.get("target_basis", tbasis)
        elif mode in ("positive", "neutral"):
            target, tbasis = prev["target"], prev.get("target_basis", tbasis)  # mantém o plano
        else:
            if prev["target"] < target:
                target, tbasis = max(prev["target"], price + 0.5 * atr), prev.get("target_basis", tbasis)
    extend = hit and mode == "strong"
    if hit and not extend:  # o alvo foi atingido: fica no nível atingido até venderes
        target, tbasis = prev["target"], prev.get("target_basis", tbasis)
    if extend:  # chegou ao alvo com análise forte: deixa correr, mas guarda o lucro
        stop = max(stop, prev["target"] - 1.0 * atr)
        basis = "target"

    names = {"cost": f"perda máxima de {floor_pct:.0f}% sobre o teu preço de compra ({ {'short': 'curto', 'medium': 'médio', 'long': 'longo'}[horizon] } prazo)",
             "trail": f"o preço mais alto desde a compra ({_n(hi)}) menos {f"{k:.1f}".replace(".", ",")}× a oscilação diária normal: guarda parte do ganho",
             "support": f"logo abaixo do suporte ({_n(sup * r) if sup else '—'}), o nível onde o preço tem parado de cair",
             "signal": "o preço que invalida a análise atual",
             "target": "o alvo anterior foi atingido; a proteção subiu para guardar o lucro"}
    tnames = {"resistance": "a resistência, onde o preço tem parado de subir",
              "high52": "o máximo das últimas 52 semanas",
              "analysts": f"o preço-alvo médio de {fund.get('n_analysts') if fund else ''} analistas",
              "atr": "a subida típica para o momento (oscilação diária × análise atual)"}
    mode_txt = {
        "strong": "A análise está forte (sinal de compra): dá mais espaço à proteção e o alvo é mais ambicioso.",
        "positive": "A análise continua positiva: o plano mantém-se.",
        "neutral": "A análise está equilibrada: alvo no próximo nível do gráfico.",
        "negative": "A análise está a enfraquecer: a proteção apertou e o alvo ficou mais perto para realizar lucro mais cedo.",
        "sell": "A análise aponta para descida: proteção apertada e alvo curto.",
    }[mode]
    out = {
        "stop": round(stop, 6), "stop_basis": basis, "stop_why": names[basis],
        "stop_pct": round((stop / price - 1) * 100, 2), "stop_vs_cost_pct": round((stop / avg - 1) * 100, 2),
        "target": round(target, 6), "target_basis": tbasis, "target_why": tnames[tbasis],
        "target_pct": round((target / price - 1) * 100, 2), "target_vs_cost_pct": round((target / avg - 1) * 100, 2),
        "mode": mode, "mode_text": mode_txt, "horizon": horizon, "atr": round(atr, 6), "avg_cost": avg,
        "target_hit": hit and not extend, "target_extended": extend, "stop_raised": raised,
        "stop_hit": price <= stop, "updated_at": now.isoformat(timespec="seconds"),
        "since": (prev or {}).get("since") if same else now.isoformat(timespec="seconds"),
    }
    out["near"] = "stop" if (price - stop) <= 0.75 * atr and not out["stop_hit"] else ("target" if (target - price) <= 0.75 * atr else None)
    return out
