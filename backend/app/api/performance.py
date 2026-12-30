"""AI PERFORMANCE — métricas filtráveis, relatórios diários/semanais e simulação hipotética."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import Report, Signal, SignalEvaluation, Transaction, User, UserSettings, utcnow
from ..security import current_user
from ..services import evaluation
from ..services.portfolio import replay
from .common import evaluation_dict, ok

router = APIRouter(prefix="/api/performance", tags=["performance"])


def _held_at_signal(db: Session, user_id: str, rows):
    """Escopo pessoal: sinais sobre ativos que o utilizador detinha no momento do sinal."""
    txs = db.scalars(select(Transaction).where(Transaction.user_id == user_id)).all()
    by_asset: dict[int, list] = {}
    for t in txs:
        by_asset.setdefault(t.asset_id, []).append(t)
    out = []
    for sg, ev in rows:
        tl = [t for t in by_asset.get(sg.asset_id, []) if t.executed_at <= sg.created_at]
        try:
            if tl and replay(tl)[sg.asset_id].qty > 1e-9:
                out.append((sg, ev))
        except Exception:  # noqa: BLE001
            continue
    return out


def _filtered(db: Session, user: User, scope: str, start: date | None, end: date | None, asset_type: str | None,
              signal: str | None, horizon: str | None, outcome: str | None):
    stmt = select(Signal, SignalEvaluation).outerjoin(SignalEvaluation, SignalEvaluation.signal_id == Signal.id)
    if not get_settings().demo_mode:
        stmt = stmt.where(Signal.is_demo.is_(False))
    if start:
        stmt = stmt.where(Signal.created_at >= datetime.combine(start, datetime.min.time()))
    if end:
        stmt = stmt.where(Signal.created_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
    if asset_type:
        stmt = stmt.where(Signal.asset_type == asset_type)
    if signal:
        stmt = stmt.where(Signal.signal.in_([x.strip().upper() for x in signal.split(",")]))
    if horizon:
        stmt = stmt.where(Signal.horizon == horizon)
    rows = [(a, b) for a, b in db.execute(stmt.order_by(Signal.created_at.desc())).all()]
    if outcome == "positive":
        rows = [r for r in rows if r[1] and r[1].outcome == "correct"]
    elif outcome == "negative":
        rows = [r for r in rows if r[1] and r[1].outcome == "incorrect"]
    elif outcome == "pending":
        rows = [r for r in rows if not r[1] or r[1].status == "pending"]
    if scope == "personal":
        rows = _held_at_signal(db, user.id, rows)
    return rows


@router.get("")
def metrics(view: Literal["daily", "weekly", "all"] = "daily", scope: Literal["system", "personal"] = "system",
            start: date | None = None, end: date | None = None, asset_type: str | None = None,
            signal: str | None = Query(None, max_length=40), horizon: str | None = None,
            outcome: Literal["positive", "negative", "pending"] | None = None,
            user: User = Depends(current_user), db: Session = Depends(get_db)):
    if view == "daily" and not start:
        start = end or utcnow().date()
    if view == "weekly" and not start:
        start = (end or utcnow().date()) - timedelta(days=6)
    rows = _filtered(db, user, scope, start, end, asset_type, signal, horizon, outcome)
    m = evaluation.compute_metrics(rows)
    series_rows = _filtered(db, user, scope, None, end, asset_type, signal, horizon, outcome) if view != "all" else rows
    series = evaluation.accuracy_series(series_rows, "weekly" if view == "weekly" else "daily")[-60:]
    table = [{
        "id": sg.id, "symbol": sg.symbol, "asset_type": sg.asset_type, "signal": sg.signal, "score": sg.score,
        "confidence_label": sg.confidence_label, "horizon": sg.horizon, "created_at": sg.created_at,
        "ref_price": sg.ref_price, "currency": sg.currency, "main_reason": sg.main_reason, "version": sg.version,
        "evaluation": evaluation_dict(ev),
    } for sg, ev in rows[:500]]
    return ok({"view": view, "scope": scope, "period": {"start": start, "end": end}, "metrics": m, "series": series,
               "signals": table, "criteria": evaluation.__doc__})


@router.get("/simulation")
def simulation(scope: Literal["system", "personal"] = "system", start: date | None = None, end: date | None = None,
               asset_type: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = db.get(UserSettings, user.id) or UserSettings()
    rows = _filtered(db, user, scope, start, end, asset_type, None, None, None)
    res = evaluation.simulate(db, rows, st.sim_capital or 10000, st.sim_cost_bps if st.sim_cost_bps is not None else 10,
                              st.sim_max_positions or 10, st.base_currency or "EUR")
    for t in res.get("trades", []):
        t.pop("proceeds", None)
    return ok(res)


@router.get("/checkup")
def get_checkup(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Ponto de situação de hoje (a app está a acertar?) e o histórico de um registo por dia."""
    from ..services import checkup

    return ok({"today": checkup.today(db, user.id), "history": checkup.history(db, user.id)})


@router.get("/recommendations")
def get_recommendations(days: int = 30, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Todas as recomendações de compra e venda dos últimos dias, uma por ativo e por dia, com o resultado até agora."""
    from ..services import checkup

    days = max(1, min(180, days))
    recs = checkup.recommendation_list(db, days=days)
    return ok({"items": recs, "segments": checkup.segments(recs), "days": days})


@router.get("/hotday")
def get_hotday(days: int = 14, horizon: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Hot Assets de cada dia e quanto ganhavas ou perdias com cada um."""
    from ..services import hotday

    hz = horizon if horizon in ("short", "medium", "long") else None
    return ok(hotday.results(db, max(1, min(60, days)), hz))


@router.get("/learning")
def get_learning(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """O que a app aprendeu: taxa de acerto de cada análise e o peso que tem agora na decisão."""
    from ..services import calibration, experts
    from ..services.prices import get_state

    d = calibration.learn(db)
    db.commit()
    funds = (get_state(db, "experts:funds") or {}).get("funds") or {}
    d["top_firms"] = experts.top_firms(db, 10)
    d["investors"] = [{"fund": k, **v} for k, v in funds.items()]
    return ok(d)


@router.get("/reports")
def list_reports(kind: Literal["daily", "weekly"] | None = None, scope: Literal["system", "personal"] = "system",
                 start: date | None = None, end: date | None = None, limit: int = Query(60, le=400),
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    sc = "system" if scope == "system" else f"user:{user.id}"
    stmt = select(Report).where(Report.scope == sc)
    stmt = stmt.where(Report.kind == kind) if kind else stmt.where(Report.kind.in_(("daily", "weekly")))
    if start:
        stmt = stmt.where(Report.period_end >= start)
    if end:
        stmt = stmt.where(Report.period_start <= end)
    rows = db.scalars(stmt.order_by(Report.period_start.desc(), Report.kind).limit(limit)).all()
    return ok([{"id": r.id, "kind": r.kind, "scope": "personal" if r.scope != "system" else "system",
                "period_start": r.period_start, "period_end": r.period_end, "created_at": r.created_at,
                "directional": r.metrics.get("directional"), "evaluated": r.metrics.get("evaluated"),
                "pending": r.metrics.get("pending"), "summary": r.ai_summary[:280]} for r in rows])


@router.get("/reports/{report_id}")
def get_report(report_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(Report, report_id)
    if not r or r.scope not in ("system", f"user:{user.id}"):
        raise HTTPException(404, "Relatório não encontrado")
    return ok({"id": r.id, "kind": r.kind, "scope": "personal" if r.scope != "system" else "system",
               "period_start": r.period_start, "period_end": r.period_end, "created_at": r.created_at,
               "metrics": r.metrics, "ai_summary": r.ai_summary, "proposals": r.proposals, "model": r.model})
