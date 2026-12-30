"""Nota Hot Assets (0–100): a única nota da app. Junta a empresa (Raio-X: qualidade e preço) e o momento.

O momento junta quatro partes, todas já calculadas pela app:
Junta quatro partes, todas já calculadas pela app:
- Opinião dos agentes (40%): a opinião conjunta de notícias, valor, potencial, previsões, gráfico e mercado.
- Confirmação (25%): a certeza do sinal (fontes independentes e credíveis, força do sinal).
- Margem (20%): quanto pode subir até ao alvo (analistas, resistência ou máximo de 52 semanas) face a quanto pode
  descer até à proteção (suporte ou 2,5× a oscilação diária). 3 para 1 ou melhor = nota máxima.
- Risco (15%): o inverso do risco medido pelo agente de risco (volatilidade, dívida, resultados próximos…).

A nota final pesa empresa, preço e momento conforme o prazo (curto: o momento manda; longo: a empresa manda).
Sem sinal de compra nunca passa a "Comprar": uma boa empresa fica em "Esperar", as restantes em "Não comprar".
Não é uma probabilidade de ganhar: é uma forma de ordenar as opções com os mesmos critérios.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Signal
from .prices import tech_cached

WEIGHTS = {"opinion": 0.40, "confirmation": 0.25, "margin": 0.20, "risk": 0.15}
NAMES = {"opinion": "Agentes", "confirmation": "Confirmação", "margin": "Margem", "risk": "Risco baixo"}


# peso de (empresa, preço, momento) por prazo
BLEND = {"short": (0.15, 0.15, 0.70), "medium": (0.25, 0.20, 0.55), "long": (0.35, 0.30, 0.35)}


def label(score: float) -> str:
    """A palavra da nota é a ação: nunca há uma nota que diga uma coisa e uma palavra que diga outra."""
    if score >= 70:
        return "Comprar"
    if score >= 55:
        return "Comprar aos poucos"
    if score >= 45:
        return "Esperar"
    return "Não comprar"


def moment_label(score: float) -> str:
    return "Bom" if score >= 60 else "Razoável" if score >= 45 else "Mau"


def blend(moment: float, quality: float | None, valuation: float | None, horizon: str, is_buy: bool) -> float:
    wq, wv, wm = BLEND.get(horizon, BLEND["medium"])
    parts = [(quality, wq), (valuation, wv), (moment, wm)]
    tot = sum(w for x, w in parts if x is not None)
    f = sum(x * w for x, w in parts if x is not None) / tot if tot else moment
    if not is_buy:  # sem sinal de compra: no máximo "Esperar" (boa empresa) ou "Não comprar"
        good = quality is not None and quality >= 65 and (valuation is None or valuation >= 45)
        f = min(f, 54.0 if good else 44.0)
    elif moment < 45:  # sinal de compra fraco: não chega a "Comprar"
        f = min(f, 54.0)
    from .quality import soft

    return round(soft(max(0.0, min(100.0, f))))


def compute(s: Session, sig: Signal, tech: dict | None = None, horizon: str = "medium", portfolio_value: float | None = None) -> dict:
    from .pipeline import market_verdict
    from .strategy import fit, plan

    c = sig.components or {}
    v = market_verdict(sig)
    opinion = max(0.0, min(100.0, fit(sig, horizon) * 1.6))  # os agentes que mais contam para este prazo
    confirmation = float(v["certainty"]) if v["signal"] == "BUY" else 0.0
    risk_raw = c.get("risk_agent")
    risk = 100.0 - float(risk_raw) if risk_raw is not None else 50.0
    if tech is None:
        tech = tech_cached(s, sig.asset_id)
    pl = plan(s, sig, horizon, portfolio_value, tech=dict(tech))
    rr = pl.get("reward_risk")
    margin = max(0.0, min(100.0, (rr or 0) / 3 * 100)) if pl.get("available") else 40.0

    parts = {"opinion": opinion, "confirmation": confirmation, "margin": margin, "risk": max(0.0, min(100.0, risk))}
    moment = sum(parts[k] * w for k, w in WEIGHTS.items())
    strong = v["signal"] == "BUY" and v["strength"] == "forte"  # o mesmo critério da frase "Agora: …"
    if v["signal"] != "BUY":
        moment = min(moment, 40.0)  # sem sinal de compra nunca é um bom momento
    elif not strong:
        moment = min(moment, 54.0)  # sinal de compra fraco: momento razoável, no máximo
    from .quality import soft

    moment = round(soft(max(0.0, min(100.0, moment))))  # nenhum momento é perfeito: máx. 97
    q, val = company(s, sig.symbol)
    score = blend(moment, q, val, horizon, strong)
    return {
        "score": score, "label": label(score), "horizon": horizon,
        "moment": moment, "moment_label": moment_label(moment), "quality": q, "valuation": val,
        "parts": [{"key": k, "name": NAMES[k], "value": round(parts[k]), "weight": int(w * 100)} for k, w in WEIGHTS.items()],
        "upside_pct": pl.get("target_pct"), "downside_pct": abs(pl["stop_pct"]) if pl.get("available") else None,
        "reward_risk": rr, "plan": pl,
    }


def compute_all(s: Session, sig: Signal, portfolio_value: float | None = None) -> dict:
    """Nota e plano para os três prazos de uma vez (a página muda de prazo sem esperar pelo servidor)."""
    tech = tech_cached(s, sig.asset_id)
    return {h: compute(s, sig, tech=dict(tech), horizon=h, portfolio_value=portfolio_value) for h in ("short", "medium", "long")}


def company(s: Session, symbol: str) -> tuple[float | None, float | None]:
    """Notas da empresa (qualidade, preço) do Radar; (None, None) para ETFs ou sem dados."""
    try:
        from .radar import company_scores

        return company_scores(s).get(symbol, (None, None))
    except Exception:  # noqa: BLE001
        return None, None
