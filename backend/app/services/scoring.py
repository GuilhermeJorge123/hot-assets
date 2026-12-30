"""Metodologia de scoring transparente, configurável e reproduzível.

Os pesos e limiares são HIPÓTESES METODOLÓGICAS iniciais (não validadas empiricamente).
Cada sinal guarda a versão da metodologia e os componentes usados, para auditoria.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import MethodologyVersion

DEFAULT_VERSION = "m4.0"
DEFAULT_WEIGHTS = {
    # componentes direcionais (somam 1): a direção vem das NOTÍCIAS; o preço passado não decide a direção
    "news_impact": 0.75,
    "sentiment": 0.25,
    "momentum": 0.0,
    # se o preço já se moveu muito no sentido das notícias, parte do efeito está incorporado: reduz a força
    "priced_in_penalty": 0.0,  # m3.0: o preço do momento não reduz a força do sinal
    # moduladores da força
    "volume_confirmation": 0.30,
    "catalyst_relevance": 0.40,
    # penalização de risco no score final
    "risk_penalty": 0.20,
}
DEFAULT_THRESHOLDS = {
    "direction_min": 25.0,  # |direção| mínima para BUY/SELL
    "min_score": 25.0,  # score mínimo para entrar no ranking
    "watch_catalyst": 60.0,  # relevância de catalisador que justifica WATCH
    "min_catalyst": 45.0,  # BUY/SELL exigem um acontecimento concreto (não só notícias sobre o preço)
    "min_data_quality": 45.0,
    "max_ranking": 15,
    "type_weight_buy": 1.0,
    "type_weight_sell": 0.85,
    "type_weight_watch": 0.6,
    "type_weight_hold": 0.3,
    # avaliação
    "eval_min_move_pct": 0.0,  # BUY correto se retorno > este valor
    "hold_band_pct": 3.0,  # HOLD "estável" se |retorno| < banda
    "watch_move_pct": 3.0,  # WATCH "catalisador materializado" se |retorno| >= valor
}
NOVELTY = {"new": 1.0, "partially_priced": 0.7, "priced_in": 0.35, "unclear": 0.6}
PRICE_STATUS_Q = {"realtime": 1.0, "last_close": 1.0, "delayed": 0.8, "stale": 0.3, "none": 0.0, "demo": 1.0}


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


@dataclass
class Methodology:
    version: str = DEFAULT_VERSION
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    thresholds: dict = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))


def active_methodology(s: Session) -> Methodology:
    row = s.scalar(select(MethodologyVersion).where(MethodologyVersion.is_active.is_(True)))
    if row is not None and row.created_by == "system" and row.version != DEFAULT_VERSION:
        row.is_active = False  # nova versão de origem: as antigas ficam guardadas, os sinais antigos não mudam
        row = s.get(MethodologyVersion, DEFAULT_VERSION)
        if row is not None:
            row.is_active = True
    if row is None:
        row = MethodologyVersion(version=DEFAULT_VERSION, weights=DEFAULT_WEIGHTS, thresholds=DEFAULT_THRESHOLDS,
                                 notes="m4.0: equipa de agentes como um investidor completo — notícias de todo o mundo (30%), valor (20%), potencial (15%), "
                                       "previsões (10%), análise técnica completa (15%) e mercado (10%). Sinal forte só com a maioria a favor. "
                                       "Pesos são hipóteses, não calibradas: a taxa de acerto real está em Resultados.", is_active=True)
        s.add(row)
        s.flush()
    return Methodology(row.version, {**DEFAULT_WEIGHTS, **row.weights}, {**DEFAULT_THRESHOLDS, **row.thresholds})


def momentum_score(f: dict) -> float:
    """-100..100: retorno a 5 sessões normalizado pela volatilidade + distância à média de 20."""
    vol = f.get("vol_daily")
    if not vol or f.get("ret_5d") is None:
        return 0.0
    z = f["ret_5d"] / (vol * math.sqrt(5))
    trend = clamp((f.get("sma20_dist") or 0) / (vol * 4), -1, 1)
    return clamp(z / 2, -1, 1) * 70 + trend * 30


def volume_score(f: dict) -> float:
    r = f.get("volume_ratio")
    if r is None:
        return 0.0
    return clamp((r - 1) / 2, 0, 1) * 100


def evidence_quality(events: list[dict]) -> tuple[float, dict]:
    """events: [{"credibility": 0..1, "age_h": float, "articles": int}] — um por acontecimento independente."""
    if not events:
        return 0.0, {"independent_events": 0}
    cred_sum = sum(e["credibility"] for e in events)
    newest = min(e["age_h"] for e in events)
    fresh = 1.0 if newest <= 24 else 0.8 if newest <= 72 else 0.6 if newest <= 168 else 0.3
    q = 100 * (1 - math.exp(-0.6 * cred_sum)) * fresh
    return round(q, 1), {"independent_events": len(events), "credibility_sum": round(cred_sum, 2),
                         "newest_age_h": round(newest, 1), "top_credibility": max(e["credibility"] for e in events)}


def data_quality(price_status: str, bars: int, llm_ok: bool, valid_evidence_ratio: float) -> float:
    q = PRICE_STATUS_Q.get(price_status, 0) * 40
    q += 30 if bars >= 21 else 15 if bars >= 6 else 0
    q += (30 * clamp(valid_evidence_ratio, 0, 1)) if llm_ok else 10
    return round(q, 1)


def confidence_label(c: float) -> str:
    return "Alta" if c >= 70 else "Média" if c >= 45 else "Baixa"


def compute_signal(m: Methodology, feats: dict, llm: dict | None, events: list[dict], price_status: str,
                   valid_evidence_ratio: float = 1.0, max_confidence: float | None = None) -> dict:
    w, t = m.weights, m.thresholds
    eq, ev_stats = evidence_quality(events)
    dq = data_quality(price_status, feats.get("bars", 0), llm is not None, valid_evidence_ratio)
    mom = momentum_score(feats)
    vol = volume_score(feats)
    news = sent = 0.0
    cat = 0.0
    llm_risk = 0.5
    novelty = "unclear"
    stance = "unclear"
    speculative = True
    if llm:
        novelty = llm.get("novelty", "unclear")
        news = clamp(float(llm.get("news_impact", 0)), -1, 1) * NOVELTY.get(novelty, 0.6) * 100
        sent = clamp(float(llm.get("sentiment", 0)), -1, 1) * 100
        cat = clamp(float(llm.get("catalyst_relevance", 0)), 0, 1) * 100
        llm_risk = clamp(float(llm.get("risk_level", 0.5)), 0, 1)
        stance = llm.get("stance", "unclear")
        speculative = bool(llm.get("speculative", False))
        if not llm.get("asset_relevant", True):
            news = sent = cat = 0.0
    direction = w["news_impact"] * news + w["sentiment"] * sent + w["momentum"] * mom
    strength = abs(direction) * ((1 - w["volume_confirmation"]) + w["volume_confirmation"] * vol / 100) \
        * ((1 - w["catalyst_relevance"]) + w["catalyst_relevance"] * cat / 100)
    priced_in = 0.0
    if direction * mom > 0:  # o preço já andou no mesmo sentido das notícias
        priced_in = w.get("priced_in_penalty", 0.0) * min(1.0, abs(mom) / 100)
        strength *= 1 - priced_in
    risk = clamp((feats.get("vol_ann") or 40) / 80, 0, 1) * 60 + llm_risk * 40
    conf = clamp(0.5 * eq + 0.5 * dq - (0.15 * (risk - 60) if risk > 60 else 0), 0, 100)
    if llm is None:
        conf = min(conf, 40.0)  # sem interpretação das notícias a confiança é sempre baixa
    if max_confidence is not None:
        conf = min(conf, max_confidence)  # motor local por regras: nunca "Alta"
    score = clamp(strength * (0.5 + 0.5 * conf / 100) * (1 - w["risk_penalty"] * risk / 100), 0, 100)

    n_ev = ev_stats["independent_events"]
    confirmed = n_ev >= 2 or (n_ev == 1 and vol >= 50 and ev_stats.get("top_credibility", 0) >= 0.75 and not speculative)
    agrees_up = stance == "bullish" and direction > 0
    agrees_down = stance == "bearish" and direction < 0
    reasons = []
    if llm is None:
        sig = "WATCH" if (n_ev and abs(mom) >= 50) else "HOLD"
        reasons.append("Sem análise de IA disponível: não é emitido sinal direcional.")
    elif dq < t["min_data_quality"]:
        sig = "WATCH" if cat >= t["watch_catalyst"] else "HOLD"
        reasons.append("Qualidade de dados insuficiente para sinal direcional.")
    elif abs(direction) >= t["direction_min"] and confirmed and (agrees_up or agrees_down) and cat >= t["min_catalyst"]:
        sig = "BUY" if direction > 0 else "SELL"
    else:
        if abs(direction) >= t["direction_min"] and not confirmed:
            reasons.append("Direção relevante mas sem confirmação independente (evento único/especulativo).")
        if abs(direction) >= t["direction_min"] and confirmed and not (agrees_up or agrees_down):
            reasons.append("Análise qualitativa e quantitativa divergem.")
        if abs(direction) >= t["direction_min"] and confirmed and (agrees_up or agrees_down) and cat < t["min_catalyst"]:
            reasons.append("Movimento sem catalisador concreto: as notícias só relatam a variação do preço.")
        sig = "WATCH" if (cat >= t["watch_catalyst"] or reasons) else "HOLD"
    type_w = t[f"type_weight_{sig.lower()}"]
    return {
        "signal": sig,
        "score": round(score, 1),
        "rank_score": round(score * type_w, 2),
        "direction": round(direction, 1),
        "strength": round(strength, 1),
        "evidence_quality": eq,
        "confidence": round(conf, 1),
        "confidence_label": confidence_label(conf),
        "components": {
            "news_impact": round(news, 1), "market_sentiment": round(sent, 1), "price_momentum": round(mom, 1),
            "volume_confirmation": round(vol, 1), "catalyst_relevance": round(cat, 1), "risk": round(risk, 1),
            "data_quality": dq, "evidence_quality": eq, "novelty": novelty, "stance": stance,
            "priced_in_discount": round(priced_in * 100, 1),
            "confirmed": confirmed, **ev_stats,
        },
        "notes": reasons,
    }
