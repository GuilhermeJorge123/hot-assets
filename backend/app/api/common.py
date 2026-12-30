"""Utilitários partilhados pelas rotas (serialização com datas UTC explícitas)."""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from typing import Any

from fastapi.responses import Response

from ..models import Signal, SignalEvaluation


def _default(o: Any):
    if isinstance(o, datetime):
        return o.isoformat(timespec="seconds") + "Z"  # todas as datas internas estão em UTC
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    raise TypeError(type(o))


def _clean(o: Any):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def ok(data: Any, status_code: int = 200) -> Response:
    return Response(json.dumps(_clean(data), default=_default, ensure_ascii=False), status_code=status_code,
                    media_type="application/json")


def signal_brief(sig: Signal) -> dict:
    return {
        "id": sig.id, "version": sig.version, "signal": sig.signal, "score": sig.score, "rank_score": sig.rank_score,
        "confidence": sig.confidence, "confidence_label": sig.confidence_label, "evidence_quality": sig.evidence_quality,
        "strength": sig.strength, "direction": sig.direction, "horizon": sig.horizon, "horizon_days": sig.horizon_days,
        "created_at": sig.created_at, "main_reason": sig.main_reason, "is_demo": sig.is_demo,
        "methodology_version": sig.methodology_version, "model_version": sig.model_version,
        "n_news": len(sig.evidence or []), "headline": headline(sig.main_reason),
        "view": _verdict(sig),
    }


def _verdict(sig):
    from ..services.pipeline import market_verdict

    return market_verdict(sig)


def clean_name(name: str) -> str:
    """Nome para mostrar: sem classes de ações ('-Cl A', 'Inc.-A') nem pontuação repetida."""
    from ..services.textfix import nice_name

    return nice_name(name, keep_suffix=True)


def headline(reason: str) -> str:
    """'Palo Alto Networks: previsões revistas em alta, segundo 26 notícias.' -> 'Previsões revistas em alta'"""
    import re

    r = (reason or "").split(": ", 1)[-1]
    r = re.sub(r",? segundo \d+ notícias\.?$", "", r).strip().rstrip(".")
    return r[:1].upper() + r[1:]


def signal_full(sig: Signal, ev: SignalEvaluation | None = None) -> dict:
    d = signal_brief(sig) | {
        "symbol": sig.symbol, "asset_type": sig.asset_type, "parent_id": sig.parent_id,
        "ref_price": sig.ref_price, "ref_price_ts": sig.ref_price_ts, "ref_price_status": sig.ref_price_status,
        "currency": sig.currency, "components": sig.components, "factors": sig.factors, "risks": sig.risks,
        "invalidation": sig.invalidation, "conclusion": sig.conclusion, "evidence": sig.evidence, "metrics": sig.metrics,
    }
    d["evaluation"] = evaluation_dict(ev)
    return d


def evaluation_dict(ev: SignalEvaluation | None) -> dict | None:
    if ev is None:
        return None
    return {"status": ev.status, "horizon_end": ev.horizon_end, "entry_price": ev.entry_price, "entry_ts": ev.entry_ts,
            "exit_price": ev.exit_price, "exit_ts": ev.exit_ts, "return_pct": ev.return_pct,
            "benchmark_return_pct": ev.benchmark_return_pct, "excess_return_pct": ev.excess_return_pct,
            "category": ev.category, "outcome": ev.outcome, "evaluated_at": ev.evaluated_at}


EU_EXCHANGE_NAMES = {"DE": "Xetra", "TG": "Tradegate", "F": "Frankfurt", "PA": "Euronext Paris", "AS": "Euronext Amesterdão",
                     "MI": "Borsa Italiana", "MC": "Bolsa de Madrid", "LS": "Euronext Lisboa", "BR": "Euronext Bruxelas",
                     "SG": "Estugarda", "MU": "Munique", "BE": "Berlim", "DU": "Düsseldorf", "HM": "Hamburgo", "HA": "Hanôver"}


def eu_view(db, a, now, with_spark: bool = False) -> dict:
    """Como mostrar o ativo na vista "Bolsa europeia": cotação real em euros, conversão (cripto) ou só EUA."""
    from datetime import timedelta

    from ..models import Quote
    from ..services import eulistings, fxrates, prices

    if a.asset_type == "crypto":
        try:
            fx = fxrates.rate(db, "USD", "EUR")
        except fxrates.FxUnavailable:
            fx = None
        return {"mode": "fx", "currency": "EUR", "fx": fx} if fx else {"mode": "us_only"}
    if eulistings.is_eu_listing(a):  # o próprio ativo já é a cotação europeia (ex.: compra registada na Xetra)
        sym, ea = a.symbol, a
    else:
        sym = eulistings.eu_symbol(db, a.symbol)
        ea = prices.get_asset(db, sym) if sym else None
    if not ea:
        return {"mode": "us_only"}
    out = {"mode": "listing", "symbol": ea.symbol, "currency": "EUR", "quote": prices.quote_dict(db.get(Quote, ea.id), ea, now),
           "exchange": EU_EXCHANGE_NAMES.get(ea.symbol.rsplit(".", 1)[-1], "Bolsa europeia")}
    if with_spark:
        out["spark"] = [round(c, 6) for _, c, _ in prices.daily_closes(db, ea.id, (now - timedelta(days=45)).date())][-30:]
    return out
