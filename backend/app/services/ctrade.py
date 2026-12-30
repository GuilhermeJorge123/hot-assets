"""Trading de cripto em USDC (pensado para a Revolut X): entradas em ordem limite, lucros em escada, stop-loss sempre.

Regras (as mesmas para todas as criptos, para se poderem medir):
- Velas de 1 hora dos últimos 30 dias, agregadas em velas de 4 horas. Tendência pelas médias exponenciais de 20 e 50
  (4h), volatilidade pelo ATR(14) de 4h, suportes e resistências pelos mínimos e máximos de 3 e 7 dias.
- Só há trade quando há uma entrada com vantagem: recuo numa tendência a subir, ou ressalto num suporte com o RSI baixo.
  Em queda forte (tendência a descer e sinal diário de venda) não se compra: o dinheiro fica em USDC.
- Entrada: ordem LIMITE abaixo do preço (comissão 0% na Revolut X). Válida 24 horas.
- Lucros em escada ajustada à volatilidade de cada cripto: 40% no 1.º alvo, 30% no 2.º, 30% no 3.º.
  Depois do 1.º alvo, o stop sobe para o preço de entrada (o trade já não pode dar perda).
- Stop-loss abaixo do suporte, em ordem TPSL (executa a mercado: 0,09% de comissão).
- Tamanho: perder no máximo o risco escolhido (1% do dinheiro de trading) se o stop for atingido; máx. 35% por trade.
- Se em 72 horas não tocar no 1.º alvo, o trade é revisto (sair ou manter conforme a análise).
A app não coloca ordens: diz exatamente o que colocar e regista o que fizeres.
"""
from __future__ import annotations

import copy
import math
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, PriceBar, Quote
from .prices import get_state, set_state
from .technicals import ema_series, rsi, true_ranges

MAKER, TAKER = 0.0, 0.0009  # comissões Revolut X (ordem limite que espera / ordem que executa logo)
LADDER = (0.4, 0.3, 0.3)  # parte vendida em cada alvo
TP_MULT = (1.0, 2.0, 3.5)  # alvos em múltiplos do ATR de 4h
TP_MIN = (0.008, 0.016, 0.028)  # mínimos: +0,8%, +1,6%, +2,8%
ENTRY_HOURS, REVIEW_HOURS = 24, 72
MAX_SHARE = 0.35
DEFAULT = {"capital_usdc": 1000.0, "risk_pct": 1.0, "exchange": "Revolut X", "quote": "USDC"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- preços e arredondamentos
def price_decimals(p: float) -> int:
    if p >= 1000:
        return 2
    if p >= 10:
        return 3
    if p >= 1:
        return 4
    if p <= 0:
        return 2
    return min(10, max(4, -int(math.floor(math.log10(p))) + 3))  # 4 algarismos significativos


def rp(p: float) -> float:
    return round(p, price_decimals(p))


def fp(p: float) -> str:
    """Preço em formato português, com as casas decimais certas para a cripto."""
    return f"{p:,.{price_decimals(p)}f}".replace(",", " ").replace(".", ",")


def fpc(x: float, sign: bool = True) -> str:
    return (f"{x:+.1f}%" if sign else f"{abs(x):.1f}%").replace(".", ",").replace("-", "−")


def qty_decimals(p: float) -> int:
    return 6 if p >= 10000 else 4 if p >= 100 else 2 if p >= 1 else 0


def rq(q: float, p: float) -> float:
    d = qty_decimals(p)
    f = 10 ** d
    return math.floor(q * f) / f  # para baixo: nunca mais do que o saldo


# ---------------------------------------------------------------- velas
def hourly(s: Session, asset_id: int, days: int = 30) -> list[tuple]:
    rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                     .where(PriceBar.asset_id == asset_id, PriceBar.interval == "1h", PriceBar.ts >= _now() - timedelta(days=days))
                     .order_by(PriceBar.ts)).all()
    return [tuple(r) for r in rows]


def to4h(h: list[tuple]) -> list[tuple]:
    out, cur = [], None
    for ts, o, hi, lo, c, v in h:
        k = ts.replace(hour=ts.hour - ts.hour % 4, minute=0, second=0, microsecond=0)
        if cur and cur[0] == k:
            cur = (k, cur[1], max(cur[2], hi), min(cur[3], lo), c, cur[5] + (v or 0))
        else:
            if cur:
                out.append(cur)
            cur = (k, o, hi, lo, c, v or 0)
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------- o plano de um trade
def setup(symbol: str, h1: list[tuple], price: float | None, daily_signal: str | None = None, moment: float | None = None,
          market_down: bool = False) -> dict | None:
    """Analisa uma cripto e devolve o trade (ou o motivo para não haver trade).
    market_down: o Bitcoin está em queda (o mercado cripto quase todo segue o Bitcoin) -> regras mais exigentes e metade do tamanho."""
    if len(h1) < 24 * 8:
        return {"symbol": symbol, "ok": False, "why": "pouco histórico de preços (menos de 8 dias)"}
    b4 = to4h(h1)
    c4 = [x[4] for x in b4]
    hi4, lo4 = [x[2] for x in b4], [x[3] for x in b4]
    price = price or h1[-1][4]
    trs = true_ranges(hi4, lo4, c4)
    atr = sum(trs[-14:]) / 14 if len(trs) >= 14 else None
    if not atr or price <= 0:
        return {"symbol": symbol, "ok": False, "why": "sem dados de volatilidade"}
    atr_pct = atr / price
    e20, e50 = ema_series(c4, 20)[-1], ema_series(c4, 50)[-1]
    c1 = [x[4] for x in h1]
    r1 = rsi(c1[-200:], 14)
    low3 = min(x[3] for x in h1[-72:])
    low7 = min(x[3] for x in h1[-168:])
    high7 = max(x[2] for x in h1[-168:])
    slope = (ema_series(c4, 20)[-1] / ema_series(c4, 20)[-7] - 1) if len(c4) > 7 else 0
    up = price > e50 and e20 > e50
    down = price < e50 and e20 < e50 and slope < 0
    if down and daily_signal == "SELL":
        return {"symbol": symbol, "ok": False, "why": "em queda (tendência de 4 horas e sinal diário de venda): fica em USDC", "trend": "queda"}
    if r1 is not None and r1 > 72:
        return {"symbol": symbol, "ok": False, "why": "subiu demasiado depressa (RSI alto): esperar por um recuo", "trend": "subida" if up else "lateral"}

    low12 = min(x[3] for x in h1[-12:])
    bounced = price > low12 + 0.4 * atr and c1[-1] > c1[-3]  # já começou a recuperar do mínimo das últimas 12 horas
    r_prev = rsi(c1[-203:-3], 14)
    rsi_turn = r1 is not None and r_prev is not None and r1 > r_prev
    if up and not market_down:
        kind = "Recuo numa tendência a subir"
        entry = max(e20, low3 + 0.25 * atr)
        entry = min(entry, price * (1 - max(0.003, 0.35 * atr_pct)))
    elif r1 is not None and r1 < 40 and price <= low7 + 1.5 * atr and bounced and rsi_turn and (not down or r1 < 32):
        kind = "Ressalto num suporte"
        entry = max(low7 + 0.1 * atr, price * (1 - max(0.004, 0.5 * atr_pct)))
    else:
        if down:
            return {"symbol": symbol, "ok": False, "why": "tendência a descer e ainda sem sinais de recuperação: esperar", "trend": "queda"}
        if market_down and up:
            return {"symbol": symbol, "ok": False, "why": "sobe, mas o Bitcoin está em queda: esperar que o mercado estabilize", "trend": "subida"}
        if r1 is not None and r1 < 40 and not bounced:
            return {"symbol": symbol, "ok": False, "why": "perto do suporte, mas ainda sem recuperar: esperar pelo ressalto", "trend": "lateral"}
        return {"symbol": symbol, "ok": False, "why": "sem uma entrada com vantagem agora (nem tendência clara, nem suporte próximo)", "trend": "lateral"}
    entry = min(entry, price * 0.999)  # sempre abaixo do preço: a ordem fica à espera (comissão 0%)
    stop = min(low3, entry - atr) - 0.3 * atr
    dist = (entry - stop) / entry
    dist = min(max(dist, max(0.012, 1.0 * atr_pct)), min(0.08, 2.5 * atr_pct + 0.01))
    stop = entry * (1 - dist)
    tps = [entry * (1 + max(mn, k * atr_pct)) for k, mn in zip(TP_MULT, TP_MIN)]
    room = None
    if high7 > entry:  # resistência: o último alvo não vai muito além do máximo de 7 dias
        room = high7 / entry - 1
        tps[2] = min(tps[2], max(tps[1] * 1.004, high7 * 0.998)) if room > (tps[1] / entry - 1) else tps[2]
    gain = sum(w * (t / entry - 1) for w, t in zip(LADDER, tps))
    rr = gain / dist
    if rr < 1.05:
        return {"symbol": symbol, "ok": False, "why": "o lucro possível não compensa o risco (alvos perto, stop longe)", "trend": "subida" if up else "lateral"}
    # nota do trade (0-100): relação lucro/risco, tendência, mercado, sinal diário, força do ressalto e espaço até à resistência
    score = 40 + min(18, (rr - 1) * 22)
    score += 12 if up else -6 if down else 3
    score += -8 if market_down else 4
    score += 8 if daily_signal == "BUY" else -8 if daily_signal == "SELL" else 0
    if kind.startswith("Ressalto") and r1 is not None:
        score += min(6, (40 - r1) / 2) + 3
    if moment is not None:
        score += (moment - 50) * 0.2
    if room is not None and room < (tps[0] / entry - 1):
        score -= 10
    vol = [x[5] or 0 for x in h1[-48:]]
    vol_prev = [x[5] or 0 for x in h1[-168:-48]]
    if vol_prev and sum(vol_prev) > 0 and (sum(vol) / len(vol)) > 1.3 * (sum(vol_prev) / len(vol_prev)) and price > c1[-24]:
        score += 4  # volume a entrar a favor
    score = max(5, min(92, round(score)))
    risk_mult = 0.5 if (market_down or down) else 1.0
    return {
        "symbol": symbol, "ok": True, "kind": kind, "trend": "subida" if up else "lateral", "price": price,
        "entry": rp(entry), "stop": rp(stop), "tps": [rp(t) for t in tps], "ladder": list(LADDER),
        "stop_pct": round(-dist * 100, 2), "tp_pcts": [round((t / entry - 1) * 100, 2) for t in tps],
        "avg_gain_pct": round(gain * 100, 2), "rr": round(rr, 2), "atr_pct": round(atr_pct * 100, 2), "rsi": round(r1, 0) if r1 is not None else None,
        "entry_gap_pct": round((entry / price - 1) * 100, 2), "score": score, "risk_mult": risk_mult,
        "note": "Mercado cripto em queda: metade do tamanho habitual." if risk_mult < 1 else None,
    }


def size(plan: dict, equity: float, cash: float, risk_pct: float) -> dict:
    """Quantidade para perder no máximo risk_pct do dinheiro de trading se o stop for atingido."""
    e, st = plan["entry"], plan["stop"]
    per_unit = (e - st) + st * TAKER
    q = (equity * risk_pct * plan.get("risk_mult", 1.0) / 100) / per_unit if per_unit > 0 else 0
    q = min(q, equity * MAX_SHARE / e, cash / e)
    q = rq(q, e)
    cost = q * e
    legs = []
    left = q
    for i, (w, t) in enumerate(zip(LADDER, plan["tps"])):
        qi = left if i == len(LADDER) - 1 else rq(q * w, e)
        left = round(left - qi, 10)
        legs.append({"n": i + 1, "price": t, "qty": qi, "pct": plan["tp_pcts"][i], "profit": round(qi * (t - e) - qi * t * MAKER, 2)})
    loss = round(q * (e - st) + q * st * TAKER, 2)
    return {"qty": q, "cost": round(cost, 2), "max_loss": loss, "max_loss_pct": round(loss / equity * 100, 2) if equity else None,
            "max_profit": round(sum(l["profit"] for l in legs), 2), "legs": legs, "too_small": cost < 10}


def orders(plan: dict, sz: dict, quote: str = "USDC") -> list[dict]:
    """As ordens exatamente como se colocam na Revolut X."""
    pair = f"{plan['symbol']}/{quote}"
    out = [{"step": 1, "what": "Compra", "type": "Limite", "side": "Comprar", "pair": pair, "price": plan["entry"], "qty": sz["qty"],
            "total": sz["cost"], "note": f"Válida {ENTRY_HOURS} horas. Fica à espera no livro de ordens: comissão 0%."}]
    for l in sz["legs"]:
        out.append({"step": 1 + l["n"], "what": f"Lucro {l['n']}", "type": "Limite", "side": "Vender", "pair": pair, "price": l["price"], "qty": l["qty"],
                    "total": round(l["price"] * l["qty"], 2), "note": f"{fpc(l['pct'])} · lucro ≈ {l['profit']:.2f} {quote}".replace(".", ",")})
    out.append({"step": 5, "what": "Stop-loss", "type": "TPSL (Stop Loss)", "side": "Vender", "pair": pair, "price": plan["stop"], "qty": sz["qty"],
                "total": round(plan["stop"] * sz["qty"], 2), "note": f"{fpc(plan['stop_pct'])} · perda máxima ≈ {sz['max_loss']:.2f} {quote}".replace("ima ≈ ", "ima ≈ ").replace(".", ",")})
    return out


# ---------------------------------------------------------------- conta (por utilizador, em USDC)
def _key(uid: str) -> str:
    return f"ctrade:{uid}"


def account(s: Session, uid: str) -> dict:
    a = copy.deepcopy(get_state(s, _key(uid)) or {})
    a.setdefault("settings", dict(DEFAULT))
    a.setdefault("cash", a["settings"]["capital_usdc"])
    a.setdefault("deposits", a["settings"]["capital_usdc"])
    a.setdefault("trades", [])
    return a


def save(s: Session, uid: str, a: dict) -> None:
    set_state(s, _key(uid), a)


def committed(a: dict) -> float:
    """USDC reservado em ordens de compra colocadas e ainda não executadas."""
    return sum(t["qty"] * t["entry"] for t in a["trades"] if t["status"] == "pending")


def equity(a: dict, prices_now: dict[str, float]) -> float:
    held = sum(t["open_qty"] * prices_now.get(t["symbol"], t["entry"]) for t in a["trades"] if t["status"] == "open")
    return round(a["cash"] + held, 2)


def new_trade(a: dict, plan: dict, sz: dict) -> dict:
    t = {"id": uuid.uuid4().hex[:12], "symbol": plan["symbol"], "pair": f"{plan['symbol']}/USDC", "status": "pending",
         "created": _now().isoformat(), "expires": (_now() + timedelta(hours=ENTRY_HOURS)).isoformat(),
         "entry": plan["entry"], "qty": sz["qty"], "stop": plan["stop"], "stop0": plan["stop"],
         "legs": [{"n": l["n"], "price": l["price"], "qty": l["qty"], "filled": False} for l in sz["legs"]],
         "open_qty": 0.0, "filled_at": None, "fees": 0.0, "pnl": 0.0, "events": [], "kind": plan.get("kind"), "score": plan.get("score")}
    a["trades"].insert(0, t)
    return t


def fill(a: dict, t: dict, leg: str, price: float | None = None, qty: float | None = None) -> dict:
    """Regista uma execução: 'entry', 'tp1'..'tp3', 'stop' ou 'manual' (venda à mão do que resta)."""
    now = _now().isoformat()
    if leg == "entry":
        if t["status"] != "pending":
            raise ValueError("a compra já foi registada")
        p = price or t["entry"]
        q = qty or t["qty"]
        cost = p * q
        if cost > a["cash"] + 1e-6:
            raise ValueError("não há USDC suficiente na conta de trading")
        a["cash"] = round(a["cash"] - cost, 6)
        t.update(status="open", entry=p, qty=q, open_qty=q, filled_at=now)
        t["events"].append({"at": now, "what": f"Compra executada: {q:g} a {fp(p)}"})
        return t
    if t["status"] != "open":
        raise ValueError("este trade não está aberto")
    if leg.startswith("tp"):
        n = int(leg[2:])
        L = next(l for l in t["legs"] if l["n"] == n)
        if L["filled"]:
            raise ValueError("esse alvo já foi registado")
        p, q = price or L["price"], min(qty or L["qty"], t["open_qty"])
        fee = p * q * MAKER
        L.update(filled=True, at=now, fill_price=p)
        if n == 1 and t["stop"] < t["entry"]:  # depois do 1.º lucro, o stop passa para o preço de entrada
            t["stop"] = t["entry"]
            t["events"].append({"at": now, "what": "Stop subiu para o preço de entrada: este trade já não pode dar perda"})
    else:  # stop ou manual: vende tudo o que resta
        p, q = price or t["stop"], t["open_qty"]
        fee = p * q * TAKER
    a["cash"] = round(a["cash"] + p * q - fee, 6)
    t["open_qty"] = round(t["open_qty"] - q, 10)
    t["fees"] = round(t["fees"] + fee, 6)
    t["pnl"] = round(t["pnl"] + q * (p - t["entry"]) - fee, 6)
    t["events"].append({"at": now, "what": f"{'Lucro ' + leg[2:] if leg.startswith('tp') else 'Stop-loss' if leg == 'stop' else 'Venda'}: {q:g} a {fp(p)}"})
    if t["open_qty"] <= 1e-9:
        t.update(status="closed", closed_at=now, open_qty=0.0)
    return t


def cancel(a: dict, t: dict) -> dict:
    if t["status"] != "pending":
        raise ValueError("só se cancela uma compra ainda não executada")
    t.update(status="cancelled", closed_at=_now().isoformat())
    return t


def watch(t: dict, price: float | None) -> dict:
    """O que fazer agora com um trade (pelo preço ao vivo)."""
    if price is None:
        return {"tone": "neutral", "text": "Sem preço ao vivo."}
    if t["status"] == "pending":
        if _now() > datetime.fromisoformat(t["expires"]):
            return {"tone": "warn", "text": "Passaram 24 horas sem executar: cancela a ordem de compra na Revolut X e vê a nova entrada."}
        if price <= t["entry"]:
            return {"tone": "act", "text": "O preço chegou à tua compra: confirma na Revolut X se foi executada e marca aqui."}
        return {"tone": "neutral", "text": f"À espera: falta descer {fpc((price / t['entry'] - 1) * 100, False)} até à tua compra ({fp(t['entry'])})."}
    if t["status"] != "open":
        return {"tone": "neutral", "text": ""}
    nxt = next((l for l in t["legs"] if not l["filled"]), None)
    if price <= t["stop"]:
        return {"tone": "sell", "text": "Tocou no stop: confirma na Revolut X se vendeu e marca aqui."}
    if nxt and price >= nxt["price"]:
        return {"tone": "act", "text": f"Chegou ao lucro {nxt['n']}: confirma se a venda foi executada e marca aqui."}
    age = (_now() - datetime.fromisoformat(t["filled_at"])).total_seconds() / 3600 if t.get("filled_at") else 0
    if age > REVIEW_HOURS and not any(l["filled"] for l in t["legs"]):
        return {"tone": "warn", "text": "Já passaram 3 dias sem chegar ao 1.º lucro: revê o trade (a app sugere sair se a análise piorou)."}
    pnl = (price / t["entry"] - 1) * 100
    if nxt:
        return {"tone": "pos" if pnl >= 0 else "neutral", "text": f"Em curso ({fpc(pnl)}). Próximo lucro a {fp(nxt['price'])} (falta {fpc((nxt['price'] / price - 1) * 100, False)})."}
    return {"tone": "pos", "text": f"Em curso ({fpc(pnl)})."}


def stats(a: dict) -> dict:
    closed = [t for t in a["trades"] if t["status"] == "closed"]
    wins = [t for t in closed if t["pnl"] > 0]
    pnl = sum(t["pnl"] for t in a["trades"] if t["status"] in ("closed", "open"))
    return {"closed": len(closed), "wins": len(wins), "win_rate": round(len(wins) / len(closed) * 100) if closed else None,
            "pnl": round(pnl, 2), "fees": round(sum(t["fees"] for t in a["trades"]), 2),
            "avg_win": round(sum(t["pnl"] for t in wins) / len(wins), 2) if wins else None,
            "avg_loss": round(sum(t["pnl"] for t in closed if t["pnl"] <= 0) / max(1, len(closed) - len(wins)), 2) if len(closed) > len(wins) else None}


# ---------------------------------------------------------------- oportunidades
def btc_down(s: Session) -> bool:
    """O Bitcoin manda no mercado cripto: em queda nas 4 horas (preço e média de 20 abaixo da de 50)."""
    a = s.scalar(select(Asset).where(Asset.symbol == "BTC"))
    h = hourly(s, a.id) if a else []
    if len(h) < 24 * 9:
        return False
    c4 = [x[4] for x in to4h(h)]
    e20, e50 = ema_series(c4, 20)[-1], ema_series(c4, 50)[-1]
    return c4[-1] < e50 and e20 < e50


def scan(s: Session, moments: dict | None = None, signals: dict | None = None) -> list[dict]:
    out = []
    mdown = btc_down(s)
    for a in s.scalars(select(Asset).where(Asset.asset_type == "crypto", Asset.is_demo.is_(False))).all():
        if a.symbol in ("USDC", "USDT", "EURC", "DAI"):
            continue
        q = s.get(Quote, a.id)
        h = hourly(s, a.id)
        p = setup(a.symbol, h, q.price if q else None, (signals or {}).get(a.symbol), (moments or {}).get(a.symbol), mdown)
        if p:
            p["name"] = a.name
            out.append(p)
    out.sort(key=lambda x: (not x["ok"], -(x.get("score") or 0)))
    return out


# ---------------------------------------------------------------- a app avalia as próprias ideias (aprende)
def record_ideas(s: Session, ideas: list[dict]) -> None:
    """Guarda cada ideia de trade uma vez por cripto e por dia, para depois ver se teria dado lucro."""
    st = get_state(s, "ctrade_ideas") or {"items": []}
    day = _now().date().isoformat()
    have = {(x["symbol"], x["day"]) for x in st["items"]}
    for p in ideas:
        if p.get("ok") and (p["symbol"], day) not in have:
            st["items"].append({"symbol": p["symbol"], "day": day, "at": _now().isoformat(), "entry": p["entry"], "stop": p["stop"],
                                "tps": p["tps"], "kind": p["kind"], "score": p["score"], "result": None})
    st["items"] = st["items"][-1500:]
    set_state(s, "ctrade_ideas", st)


def simulate(idea: dict, h1: list[tuple]) -> dict | None:
    """Com as velas de 1h depois da ideia: entrou? Chegou aos lucros ou ao stop primeiro? (conta o pior caso na mesma vela)"""
    t0 = datetime.fromisoformat(idea["at"])
    bars = [b for b in h1 if b[0] >= t0.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)]
    if not bars:
        return None
    entered = None
    for i, b in enumerate(bars):
        if b[0] > t0 + timedelta(hours=ENTRY_HOURS):
            break
        if b[3] <= idea["entry"]:
            entered = i
            break
    if entered is None:
        return {"status": "not_filled"} if bars[-1][0] > t0 + timedelta(hours=ENTRY_HOURS) else None
    e, stop, tps = idea["entry"], idea["stop"], idea["tps"]
    got, pnl, filled = 0, 0.0, 0.0
    for b in bars[entered:]:
        if b[0] > t0 + timedelta(hours=ENTRY_HOURS + REVIEW_HOURS):
            rest = 1 - filled
            pnl += rest * (b[1] / e - 1)
            return {"status": "timeout", "tps": got, "ret": round(pnl * 100, 2)}
        if b[3] <= stop:  # pior caso: o stop conta antes dos alvos na mesma vela
            rest = 1 - filled
            pnl += rest * (stop / e - 1 - TAKER)
            return {"status": "stop" if got == 0 else "partial", "tps": got, "ret": round(pnl * 100, 2)}
        while got < 3 and b[2] >= tps[got]:
            pnl += LADDER[got] * (tps[got] / e - 1)
            filled += LADDER[got]
            got += 1
            if got == 1:
                stop = e  # stop para a entrada depois do 1.º lucro
        if got == 3:
            return {"status": "win", "tps": 3, "ret": round(pnl * 100, 2)}
    return None  # ainda a decorrer


def evaluate(s: Session) -> dict:
    st = get_state(s, "ctrade_ideas") or {"items": []}
    ids = {a.symbol: a.id for a in s.scalars(select(Asset).where(Asset.asset_type == "crypto")).all()}
    cache: dict[str, list] = {}
    done = 0
    for it in st["items"]:
        if it.get("result") or it["symbol"] not in ids:
            continue
        h = cache.setdefault(it["symbol"], hourly(s, ids[it["symbol"]], 40))
        r = simulate(it, h)
        if r:
            it["result"] = r
            done += 1
    set_state(s, "ctrade_ideas", st)
    return {"evaluated": done}


def track_record(s: Session) -> dict:
    items = [x for x in (get_state(s, "ctrade_ideas") or {}).get("items", []) if x.get("result") and x["result"]["status"] != "not_filled"]
    if not items:
        return {"n": 0}
    rets = [x["result"]["ret"] for x in items]
    pos = [r for r in rets if r > 0]
    filled_all = [x for x in (get_state(s, "ctrade_ideas") or {}).get("items", []) if x.get("result")]
    by_kind: dict[str, list] = {}
    for x in items:
        by_kind.setdefault(x["kind"], []).append(x["result"]["ret"])
    return {"n": len(items), "win_rate": round(len(pos) / len(items) * 100), "avg_ret": round(sum(rets) / len(rets), 2),
            "tp1_rate": round(sum(1 for x in items if x["result"]["tps"] >= 1) / len(items) * 100),
            "fill_rate": round(len(items) / len(filled_all) * 100) if filled_all else None,
            "by_kind": {k: {"n": len(v), "avg_ret": round(sum(v) / len(v), 2), "win_rate": round(sum(1 for r in v if r > 0) / len(v) * 100)} for k, v in by_kind.items()}}
