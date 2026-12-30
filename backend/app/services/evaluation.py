"""Avaliação objetiva dos sinais, métricas de acerto e simulação hipotética.

Critérios (versão eval-1, definidos antes da avaliação):
- Entrada: preço executável APÓS a emissão do sinal. Se o preço de referência era em tempo real, é esse
  o preço de entrada; caso contrário, usa-se a primeira barra de 5 min posterior ou a abertura da sessão seguinte.
- Saída: fecho da sessão que completa o horizonte (ações) ou preço no fim do horizonte em dias corridos (cripto).
- BUY correto se retorno > eval_min_move_pct; SELL correto se retorno < -eval_min_move_pct.
- HOLD (estabilidade) correto se |retorno| < hold_band_pct.
- WATCH (catalisador) "materializado" se |retorno| >= watch_move_pct.
HOLD e WATCH nunca entram no denominador da precisão direcional.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..models import Asset, PriceBar, Quote, Signal, SignalEvaluation, utcnow
from . import fxrates
from .market import add_sessions, is_trading_day, session_close_utc, session_open_utc, to_ny
from .scoring import active_methodology

log = logging.getLogger("evaluation")
CATEGORY = {"BUY": "directional", "SELL": "directional", "HOLD": "stability", "WATCH": "catalyst"}


# ------------------------------------------------------------------ calendário do horizonte
def _entry_plan(sig: Signal) -> tuple[str, date | datetime]:
    """('ref', created_at) | ('next_bar', created_at) | ('open', data_da_sessão)"""
    if sig.asset_type == "crypto":
        return ("ref", sig.created_at) if sig.ref_price_status in ("realtime", "delayed") else ("next_bar", sig.created_at)
    if sig.ref_price_status == "realtime":
        return "ref", sig.created_at
    ny = to_ny(sig.created_at)
    d = ny.date()
    if is_trading_day(d) and sig.created_at < session_open_utc(d):
        return "open", d
    if is_trading_day(d) and sig.created_at < session_close_utc(d):
        return "next_bar", sig.created_at
    return "open", add_sessions(d, 1)


def horizon_end(sig: Signal) -> datetime:
    if sig.asset_type == "crypto":
        return sig.created_at + timedelta(days=sig.horizon_days)
    kind, ref = _entry_plan(sig)
    if kind == "open":
        exit_day = add_sessions(ref, sig.horizon_days - 1) if sig.horizon_days > 1 else ref
    else:
        exit_day = add_sessions(to_ny(sig.created_at).date(), sig.horizon_days)
    return session_close_utc(exit_day)


def ensure_evaluation_row(s: Session, sig: Signal) -> SignalEvaluation:
    ev = s.scalar(select(SignalEvaluation).where(SignalEvaluation.signal_id == sig.id))
    if ev is None:
        ev = SignalEvaluation(signal_id=sig.id, status="pending", category=CATEGORY[sig.signal], horizon_end=horizon_end(sig))
        s.add(ev)
    return ev


# ------------------------------------------------------------------ preços para a avaliação
def _bar(s: Session, asset_id: int, interval: str, ts: datetime, after: bool = True) -> PriceBar | None:
    stmt = select(PriceBar).where(PriceBar.asset_id == asset_id, PriceBar.interval == interval)
    stmt = stmt.where(PriceBar.ts >= ts).order_by(PriceBar.ts) if after else stmt.where(PriceBar.ts <= ts).order_by(PriceBar.ts.desc())
    return s.scalar(stmt.limit(1))


def _daily(s: Session, asset_id: int, d: date) -> PriceBar | None:
    return s.scalar(select(PriceBar).where(PriceBar.asset_id == asset_id, PriceBar.interval == "1day",
                                           PriceBar.ts == datetime.combine(d, datetime.min.time())))


def entry_price(s: Session, sig: Signal) -> tuple[float, datetime] | None:
    kind, ref = _entry_plan(sig)
    if kind == "ref":
        return sig.ref_price, sig.created_at
    if kind == "next_bar":
        b = _bar(s, sig.asset_id, "5min", ref, after=True)
        if b and (sig.asset_type == "crypto" or to_ny(b.ts).date() == to_ny(ref).date()):
            return b.open, b.ts
        if sig.asset_type == "crypto":
            b = _bar(s, sig.asset_id, "1h", ref, after=True)
            return (b.open, b.ts) if b else None
        ref = add_sessions(to_ny(ref).date(), 1)
    b = _daily(s, sig.asset_id, ref)  # type: ignore[arg-type]
    return (b.open, session_open_utc(ref)) if b else None  # type: ignore[arg-type]


def exit_price(s: Session, sig: Signal, end: datetime) -> tuple[float, datetime] | None:
    if sig.asset_type == "crypto":
        for interval in ("5min", "1h"):
            b = _bar(s, sig.asset_id, interval, end, after=False)
            if b and end - b.ts <= timedelta(hours=2):
                return b.close, end
        b = _daily(s, sig.asset_id, end.date())
        return (b.close, end) if b else None
    b = _daily(s, sig.asset_id, to_ny(end).date())
    return (b.close, end) if b else None


def _benchmark_return(s: Session, start: datetime, end: datetime) -> float | None:
    bench = s.scalar(select(Asset).where(Asset.symbol == get_settings().benchmark_symbol))
    if not bench:
        return None
    b0 = _bar(s, bench.id, "1day", datetime.combine(to_ny(start).date(), datetime.min.time()) - timedelta(days=1), after=False)
    b1 = _bar(s, bench.id, "1day", datetime.combine(to_ny(end).date(), datetime.min.time()), after=False)
    if not b0 or not b1 or b1.ts <= b0.ts:
        return None
    return (b1.close / b0.close - 1) * 100


def judge(signal: str, ret: float, thresholds: dict) -> str:
    if signal == "BUY":
        return "correct" if ret > thresholds["eval_min_move_pct"] else "incorrect"
    if signal == "SELL":
        return "correct" if ret < -thresholds["eval_min_move_pct"] else "incorrect"
    if signal == "HOLD":
        return "correct" if abs(ret) < thresholds["hold_band_pct"] else "incorrect"
    return "correct" if abs(ret) >= thresholds["watch_move_pct"] else "incorrect"  # WATCH


def evaluate_pending(now: datetime | None = None) -> dict:
    now = now or utcnow()
    done = waiting = nodata = 0
    with session_scope() as s:
        t = active_methodology(s).thresholds
        rows = s.execute(select(SignalEvaluation, Signal).join(Signal, Signal.id == SignalEvaluation.signal_id)
                         .where(SignalEvaluation.status == "pending")).all()
        for ev, sig in rows:
            end = ev.horizon_end or horizon_end(sig)
            if end + timedelta(minutes=30) > now:
                waiting += 1
                continue
            ent = entry_price(s, sig)
            ex = exit_price(s, sig, end)
            if not ent or not ex:
                if now - end > timedelta(days=5):
                    ev.status = "no_data"  # sem dados reais suficientes: não conta como acerto nem erro
                    nodata += 1
                else:
                    waiting += 1
                continue
            ret = (ex[0] / ent[0] - 1) * 100
            bench = _benchmark_return(s, ent[1], end)
            ev.entry_price, ev.entry_ts, ev.exit_price, ev.exit_ts = ent[0], ent[1], ex[0], ex[1]
            ev.return_pct = round(ret, 4)
            ev.benchmark_return_pct = None if bench is None else round(bench, 4)
            ev.excess_return_pct = None if bench is None else round(ret - bench, 4)
            ev.outcome = judge(sig.signal, ret, t)
            ev.status, ev.evaluated_at = "evaluated", now
            done += 1
    return {"evaluated": done, "waiting": waiting, "no_data": nodata}


# ------------------------------------------------------------------ métricas
def _rate(correct: int, n: int) -> dict:
    return {"correct": correct, "n": n, "rate": round(100 * correct / n, 1) if n else None}


def signed_return(signal: str, ret: float | None) -> float | None:
    if ret is None:
        return None
    return -ret if signal == "SELL" else ret


def compute_metrics(rows: list[tuple[Signal, SignalEvaluation | None]]) -> dict:
    ev_rows = [(sg, ev) for sg, ev in rows if ev and ev.status == "evaluated"]
    directional = [(sg, ev) for sg, ev in ev_rows if sg.signal in ("BUY", "SELL")]
    by_signal = {}
    for kind in ("BUY", "SELL", "HOLD", "WATCH"):
        items = [(sg, ev) for sg, ev in ev_rows if sg.signal == kind]
        rets = [ev.return_pct for _, ev in items if ev.return_pct is not None]
        by_signal[kind] = {
            "issued": sum(1 for sg, _ in rows if sg.signal == kind),
            **_rate(sum(1 for _, ev in items if ev.outcome == "correct"), len(items)),
            "avg_return_pct": round(sum(rets) / len(rets), 2) if rets else None,
            "metric": {"BUY": "precisão direcional", "SELL": "precisão direcional",
                       "HOLD": "estabilidade (|retorno| < banda)", "WATCH": "catalisador materializado (movimento ≥ limiar)"}[kind],
        }

    def group(keyf):
        g = defaultdict(list)
        for sg, ev in directional:
            g[keyf(sg)].append(ev)
        return {k: _rate(sum(1 for e in v if e.outcome == "correct"), len(v)) for k, v in g.items()}

    ranked = sorted(((sg, ev, signed_return(sg.signal, ev.return_pct)) for sg, ev in directional), key=lambda x: x[2])
    fmt = lambda sg, ev, sr: {"signal_id": sg.id, "symbol": sg.symbol, "signal": sg.signal, "created_at": sg.created_at,  # noqa: E731
                             "return_pct": ev.return_pct, "signed_return_pct": round(sr, 2), "outcome": ev.outcome,
                             "main_reason": sg.main_reason}
    by_asset_ret = sorted(((sg, ev) for sg, ev in ev_rows if ev.return_pct is not None), key=lambda x: x[1].return_pct)
    excess = [ev.excess_return_pct for sg, ev in directional if ev.excess_return_pct is not None and sg.signal == "BUY"]
    return {
        "issued": len(rows),
        "evaluated": len(ev_rows),
        "pending": sum(1 for _, ev in rows if ev is None or ev.status == "pending"),
        "no_data": sum(1 for _, ev in rows if ev and ev.status == "no_data"),
        "directional": _rate(sum(1 for _, ev in directional if ev.outcome == "correct"), len(directional)),
        "by_signal": by_signal,
        "by_asset_type": group(lambda sg: sg.asset_type),
        "by_horizon": group(lambda sg: sg.horizon),
        "best": [fmt(*x) for x in ranked[::-1][:5]],
        "worst": [fmt(*x) for x in ranked[:5]],
        "top_gainers": [{"symbol": sg.symbol, "return_pct": ev.return_pct, "signal": sg.signal} for sg, ev in by_asset_ret[::-1][:5]],
        "top_losers": [{"symbol": sg.symbol, "return_pct": ev.return_pct, "signal": sg.signal} for sg, ev in by_asset_ret[:5]],
        "avg_excess_buy_pct": round(sum(excess) / len(excess), 2) if excess else None,
    }


def accuracy_series(rows: list[tuple[Signal, SignalEvaluation | None]], period: str) -> list[dict]:
    g: dict[str, list] = defaultdict(list)
    for sg, ev in rows:
        d = to_ny(sg.created_at).date()
        key = d.isoformat() if period == "daily" else (d - timedelta(days=d.weekday())).isoformat()
        g[key].append((sg, ev))
    out = []
    for k in sorted(g):
        items = g[k]
        dirs = [ev for sg, ev in items if ev and ev.status == "evaluated" and sg.signal in ("BUY", "SELL")]
        c = sum(1 for e in dirs if e.outcome == "correct")
        out.append({"period": k, "issued": len(items), "evaluated": len(dirs), "correct": c,
                    "rate": round(100 * c / len(dirs), 1) if dirs else None})
    return out


# ------------------------------------------------------------------ simulação hipotética
def simulate(s: Session, rows: list[tuple[Signal, SignalEvaluation | None]], capital: float, cost_bps: float,
             max_positions: int, base_currency: str = "USD", now: datetime | None = None) -> dict:
    """Regras MVP: alocação igual por posição (capital/max_posições), sem alavancagem, sem short.
    SELL fecha uma posição hipotética aberta no mesmo ativo (nunca abre short). Entrada só após o sinal."""
    now = now or utcnow()
    sigs = sorted([r for r in rows if r[0].signal in ("BUY", "SELL")], key=lambda r: r[0].created_at)
    if not sigs:
        return {"trades": [], "equity": [], "summary": None}
    start_day = to_ny(sigs[0][0].created_at).date()

    def fx(day: date) -> float:
        try:
            return fxrates.rate(s, "USD", base_currency, day)
        except fxrates.FxUnavailable:
            return 1.0 if base_currency == "USD" else float("nan")

    fx0 = fx(start_day)
    cash = capital / fx0 if fx0 == fx0 else capital  # capital em USD
    slot = cash / max(1, max_positions)
    cost = cost_bps / 10000
    open_pos: dict[int, dict] = {}
    trades, skipped = [], 0
    events = []
    for sg, ev in sigs:
        ent = (ev.entry_price, ev.entry_ts) if ev and ev.entry_price else entry_price(s, sg)
        if ent:
            events.append((ent[1], sg, ev, ent))
    events.sort(key=lambda e: e[0])
    for ts, sg, ev, ent in events:
        _close_expired(s, open_pos, trades, ts, cost)
        cash += sum(t["proceeds"] for t in trades if t.get("_new"))
        for t in trades:
            t.pop("_new", None)
        if sg.signal == "BUY":
            if sg.asset_id in open_pos:
                continue
            if cash < slot * 0.999:
                skipped += 1
                continue
            qty = slot * (1 - cost) / ent[0]
            cash -= slot
            open_pos[sg.asset_id] = {"symbol": sg.symbol, "qty": qty, "entry": ent[0], "entry_ts": ent[1],
                                     "end": (ev.horizon_end if ev else horizon_end(sg)), "invested": slot, "signal_id": sg.id}
        elif sg.signal == "SELL" and sg.asset_id in open_pos:
            p = open_pos.pop(sg.asset_id)
            proceeds = p["qty"] * ent[0] * (1 - cost)
            trades.append(_trade(p, ent[0], ent[1], proceeds, "sinal SELL"))
    _close_expired(s, open_pos, trades, now, cost)
    cash += sum(t["proceeds"] for t in trades if t.get("_new"))
    for t in trades:
        t.pop("_new", None)
    # posições ainda abertas: marcadas ao último preço disponível (não realizadas)
    open_list = []
    for aid, p in open_pos.items():
        q = s.get(Quote, aid)
        px = q.price if q else p["entry"]
        open_list.append({"symbol": p["symbol"], "entry": p["entry"], "entry_ts": p["entry_ts"], "last": px,
                          "value_usd": p["qty"] * px, "return_pct": round((px / p["entry"] - 1) * 100, 2), "ends": p["end"]})
    equity = _equity_curve(s, sigs, trades, open_pos, capital / fx0 if fx0 == fx0 else capital, start_day, fx)
    fxn = fx(to_ny(now).date())
    final_usd = cash + sum(o["value_usd"] for o in open_list)
    final = final_usd * fxn if fxn == fxn else final_usd
    realized = sum(t["pnl_usd"] for t in trades)
    bench = equity[-1]["benchmark"] if equity and equity[-1].get("benchmark") is not None else None
    return {
        "rules": {"capital": capital, "currency": base_currency, "cost_bps": cost_bps, "max_positions": max_positions,
                  "allocation": "igual por posição", "short": False, "leverage": False},
        "trades": trades, "open_positions": open_list, "equity": equity,
        "summary": {"final_value": round(final, 2), "return_pct": round((final / capital - 1) * 100, 2),
                    "realized_pnl_usd": round(realized, 2), "closed_trades": len(trades), "open_positions": len(open_list),
                    "skipped_no_cash": skipped,
                    "win_rate": _rate(sum(1 for t in trades if t["pnl_usd"] > 0), len(trades)),
                    "benchmark_return_pct": None if bench is None else round((bench / capital - 1) * 100, 2)},
    }


def _trade(p: dict, px: float, ts: datetime, proceeds: float, reason: str) -> dict:
    return {"symbol": p["symbol"], "signal_id": p["signal_id"], "entry": p["entry"], "entry_ts": p["entry_ts"],
            "exit": px, "exit_ts": ts, "return_pct": round((px / p["entry"] - 1) * 100, 2),
            "pnl_usd": round(proceeds - p["invested"], 2), "proceeds": proceeds, "qty": p["qty"],
            "invested": p["invested"], "reason": reason, "_new": True}


def _close_expired(s: Session, open_pos: dict, trades: list, upto: datetime, cost: float) -> None:
    for aid in [a for a, p in open_pos.items() if p["end"] and p["end"] + timedelta(minutes=30) <= upto]:
        p = open_pos[aid]
        a = s.get(Asset, aid)
        fake = Signal(asset_id=aid, asset_type=a.asset_type if a else "stock")
        ex = exit_price(s, fake, p["end"])
        if not ex:
            continue  # sem dados ainda: mantém aberta
        open_pos.pop(aid)
        trades.append(_trade(p, ex[0], p["end"], p["qty"] * ex[0] * (1 - cost), "fim do horizonte"))


def _equity_curve(s, sigs, trades, open_pos, capital_usd, start_day, fx) -> list[dict]:
    """Valor diário (moeda base) reconstruído a partir das operações; benchmark = S&P 500 (SPY) buy & hold."""
    closes: dict[str, dict[date, float]] = {}

    def close_on(symbol: str, d: date) -> float | None:
        if symbol not in closes:
            a = s.scalar(select(Asset).where(Asset.symbol == symbol))
            closes[symbol] = {} if not a else {r.ts.date(): r.close for r in s.scalars(
                select(PriceBar).where(PriceBar.asset_id == a.id, PriceBar.interval == "1day"))}
        series = closes[symbol]
        for k in range(6):
            v = series.get(d - timedelta(days=k))
            if v:
                return v
        return None

    all_pos = [{"symbol": t["symbol"], "entry_ts": t["entry_ts"], "exit_ts": t["exit_ts"], "entry": t["entry"],
                "qty": t["qty"], "invested": t["invested"], "proceeds": t["proceeds"]} for t in trades]
    for p in open_pos.values():
        all_pos.append({"symbol": p["symbol"], "entry_ts": p["entry_ts"], "exit_ts": None, "entry": p["entry"],
                        "qty": p["qty"], "invested": p["invested"], "proceeds": None})
    bench0 = close_on(get_settings().benchmark_symbol, start_day - timedelta(days=1))
    out = []
    d = start_day
    today = to_ny(utcnow()).date()
    while d <= today:
        end_of_day = datetime.combine(d, datetime.max.time())
        cash = capital_usd
        value = 0.0
        for p in all_pos:
            if p["entry_ts"] > end_of_day:
                continue
            cash -= p["invested"]
            if p["exit_ts"] and p["exit_ts"] <= end_of_day:
                cash += p["proceeds"]
            else:
                px = close_on(p["symbol"], d) or p["entry"]
                value += p["qty"] * px
        f = fx(d)
        total = (cash + value) * (f if f == f else 1)
        bench = None
        b = close_on(get_settings().benchmark_symbol, d)
        if bench0 and b:
            bench = capital_usd * (b / bench0) * (f if f == f else 1)
        out.append({"date": d.isoformat(), "value": round(total, 2), "benchmark": None if bench is None else round(bench, 2)})
        d += timedelta(days=1)
    return out
