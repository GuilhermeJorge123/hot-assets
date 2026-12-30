"""Plano de estratégia para um investimento: quando comprar, quando vender com prejuízo e quando vender com lucro,
para o prazo que escolheres (curto, médio ou longo).

Os níveis vêm do gráfico de agora (oscilação diária ATR, suportes, resistências, médias de 50 e 200 dias, máximo de
52 semanas), do preço-alvo dos analistas (ações) e da análise atual dos agentes. Cada prazo usa os agentes que mais
contam para ele:
- curto (dias a 4 semanas): notícias e gráfico;
- médio (1 a 6 meses): a opinião conjunta de todos;
- longo (6 meses a anos): valor da empresa, potencial e previsões.

O montante sugerido limita a perda, se a proteção for atingida, a 1% (curto), 1,5% (médio) ou 2% (longo) da carteira,
nunca mais de 25% da carteira num só ativo. Não é uma ordem: a app não executa operações.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..models import Quote, Signal
from .prices import get_state, tech_cached

HORIZONS = {
    "short": {"label": "Curto prazo", "span": "dias a 4 semanas", "review": "2 semanas", "risk": 0.010,
              "entry": 0.5, "cap": {"stock": 0.15, "crypto": 0.30}, "floor": {"stock": 0.07, "crypto": 0.12}},
    "medium": {"label": "Médio prazo", "span": "1 a 6 meses", "review": "1 mês", "risk": 0.015,
               "entry": 1.0, "cap": {"stock": 0.35, "crypto": 0.60}, "floor": {"stock": 0.12, "crypto": 0.20}},
    "long": {"label": "Longo prazo", "span": "6 meses a vários anos", "review": "3 meses", "risk": 0.020,
             "entry": 1.5, "cap": {"stock": 0.60, "crypto": 1.20}, "floor": {"stock": 0.22, "crypto": 0.35}},
}
MAX_WEIGHT = 0.25


def _n(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def fit(sig: Signal | None, horizon: str) -> float:
    """Quão bem a análise atual serve este prazo (−100 a 100)."""
    c = (sig.components or {}) if sig else {}
    g = lambda k: c.get(k) if c.get(k) is not None else None  # noqa: E731
    parts = {
        "short": [(g("news_score"), 0.5), (g("chart_score"), 0.5)],
        "medium": [(c.get("composite"), 1.0)],
        "long": [(g("value_score"), 0.4), (g("potential_score"), 0.4), (g("forecasts_score"), 0.2)],
    }[horizon]
    have = [(v, w) for v, w in parts if v is not None]
    if not have:
        return float(c.get("composite") or 0.0)
    return sum(v * w for v, w in have) / sum(w for _, w in have)


def best_horizon(sig: Signal | None) -> str:
    return max(HORIZONS, key=lambda h: fit(sig, h))


def plan(s: Session, sig: Signal, horizon: str = "medium", portfolio_value: float | None = None,
         price: float | None = None, tech: dict | None = None) -> dict:
    """Plano completo para comprar agora com este prazo, nos preços da cotação principal do ativo."""
    horizon = horizon if horizon in HORIZONS else "medium"
    H = HORIZONS[horizon]
    kind = "crypto" if sig.asset_type == "crypto" else "stock"
    if price is None:
        q = s.get(Quote, sig.asset_id)
        price = q.price if q and q.price else sig.ref_price
    if not price:
        return {"horizon": horizon, "available": False}
    if tech is None:
        tech = tech_cached(s, sig.asset_id)
    tp = tech.get("price") or price
    if abs(tp / price - 1) > 0.25:  # histórico desatualizado: só a oscilação conta
        tech, tp = {"atr_pct": tech.get("atr_pct")}, price
    sc = price / tp
    atr_pct = tech.get("atr_pct") or (4.0 if kind == "crypto" else 2.0)
    atr = atr_pct / 100 * price
    lv = lambda k: (tech.get(k) or 0) * sc  # noqa: E731
    fund = get_state(s, f"fund:{sig.symbol}") or {}
    analysts = kind == "stock" and (fund.get("n_analysts") or 0) >= 3

    # ---- vender se descer (proteção)
    floor = price * (1 - H["floor"][kind])
    cands: list[tuple[float, str]] = []
    sup = lv("support")
    if horizon == "short":
        cands.append((price - 1.5 * atr, "1,5× a oscilação diária abaixo do preço"))
        if price - 3 * atr < sup < price - 0.5 * atr:
            cands.append((sup - 0.3 * atr, "logo abaixo do suporte do gráfico"))
    elif horizon == "medium":
        cands.append((price - 3 * atr, "3× a oscilação diária abaixo do preço"))
        s50 = lv("sma50")
        if price * 0.8 < s50 < price:
            cands.append((s50 * 0.97, "abaixo da média dos últimos 50 dias"))
    else:
        s200 = lv("sma200")
        if price * 0.65 < s200 < price:
            cands.append((s200 * 0.95, "abaixo da média dos últimos 200 dias (tendência de fundo)"))
        cands.append((price - 6 * atr, "6× a oscilação diária abaixo do preço"))
    stop, stop_why = max(cands, key=lambda x: x[0])
    if stop < floor:
        stop, stop_why = floor, f"perda máxima de {H['floor'][kind] * 100:.0f}% para este prazo"
    stop = min(stop, price - 0.75 * atr)

    # ---- vender se subir (alvo)
    cap = price * (1 + H["cap"][kind])
    ups: list[tuple[float, str]] = []
    if horizon == "short":
        r = lv("resistance")
        if r > price + 1.5 * atr:
            ups.append((r, "a resistência do gráfico, onde o preço tem parado de subir"))
        ups.append((price + 3 * atr, "3× a oscilação diária acima do preço"))
        target, target_why = min(ups, key=lambda x: x[0])
    elif horizon == "medium":
        if analysts and fund.get("target_mean", 0) > price * 1.03:
            ups.append((fund["target_mean"], f"o preço-alvo médio de {fund['n_analysts']} analistas"))
        h52 = lv("high52")
        if h52 > price * 1.03:
            ups.append((h52, "o máximo das últimas 52 semanas"))
        ups.append((price + 6 * atr, "6× a oscilação diária acima do preço"))
        target, target_why = max(ups, key=lambda x: x[0])
    else:
        if analysts and fund.get("target_high", 0) > price * 1.05:
            ups.append((fund["target_high"], "o preço-alvo mais alto dos analistas"))
        ups.append((price * (1 + H["cap"][kind] * 0.6), "o crescimento esperado para quem fica vários anos"))
        target, target_why = max(ups, key=lambda x: x[0])
    if target > cap:
        target, target_why = cap, target_why + f" (limitado a +{H['cap'][kind] * 100:.0f}%)"

    up_pct, down_pct = (target / price - 1) * 100, (1 - stop / price) * 100
    rr = up_pct / down_pct if down_pct > 0 else None
    entry_max = price * (1 + H["entry"] * atr_pct / 100)
    amount = loss = None
    # modo defensivo: com o mercado em geral a cair, arrisca-se metade em cada compra
    mk = (sig.components or {}).get("market_score")
    defensive = mk is not None and mk <= -30
    risk = H["risk"] * (0.5 if defensive else 1.0)
    if portfolio_value and portfolio_value > 0 and down_pct > 0:
        amount = min(portfolio_value * risk / (down_pct / 100), portfolio_value * MAX_WEIGHT * (0.6 if defensive else 1.0))
        loss = amount * down_pct / 100
    f = fit(sig, horizon)
    best = best_horizon(sig)
    ccy = {"USD": "US$", "EUR": "€", "GBP": "£"}.get(sig.currency or "", sig.currency or ("US$" if kind == "stock" else "€"))
    pc = lambda x: f"{x:.1f}".replace(".", ",")  # noqa: E731
    rules = [
        f"Comprar até {_n(entry_max)} {ccy}. Se o preço subir acima disso antes de comprares, espera por uma descida.",
        f"Vender com prejuízo se descer a {_n(stop)} {ccy} (−{pc(down_pct)}%): {stop_why}.",
        f"Vender com lucro se subir a {_n(target)} {ccy} (+{pc(up_pct)}%): {target_why}. "
        "Se nessa altura a análise continuar forte, a app sobe o alvo e a proteção em vez de mandar vender.",
        f"Rever a decisão ao fim de {H['review']}, ou antes se a app mudar a indicação (a Faísca avisa).",
    ]
    if amount:
        rules.insert(1, f"Investir no máximo {_n(amount)} €: se a proteção for atingida, perdes cerca de {_n(loss)} € "
                        f"({pc(risk * 100)}% da carteira)."
                        + (" Montante reduzido para metade porque o mercado em geral está a cair (modo defensivo)." if defensive else ""))
    ne = fund.get("next_earnings")
    if kind == "stock" and ne:
        try:
            d = datetime.fromtimestamp(ne, tz=timezone.utc)
            days = (d - datetime.now(timezone.utc)).days
            if 0 <= days <= {"short": 30, "medium": 120, "long": 400}[horizon]:
                rules.append(f"Atenção aos resultados de {d:%d/%m}: o preço pode mexer muito nesse dia.")
        except (OverflowError, OSError, ValueError):
            pass
    return {
        "horizon": horizon, "label": H["label"], "span": H["span"], "available": True, "currency": ccy, "price": round(price, 6),
        "entry_max": round(entry_max, 6), "stop": round(stop, 6), "stop_pct": round(-down_pct, 2), "stop_why": stop_why,
        "target": round(target, 6), "target_pct": round(up_pct, 2), "target_why": target_why,
        "reward_risk": round(rr, 2) if rr else None, "amount": round(amount, 2) if amount else None, "max_loss": round(loss, 2) if loss else None,
        "fit": round(f, 1), "best_horizon": best, "best_label": HORIZONS[best]["label"], "rules": rules,
        "review": H["review"], "risk_pct": risk * 100, "defensive": defensive,
        "earnings": next((r for r in rules if r.startswith("Atenção aos resultados")), None),
    }


def all_horizons(s: Session, sig: Signal, portfolio_value: float | None = None) -> dict:
    tech = tech_cached(s, sig.asset_id)
    return {h: plan(s, sig, h, portfolio_value, tech=dict(tech)) for h in HORIZONS}
