"""Motor de oportunidades testadas no histórico ("Melhor oportunidade agora").

Ideia: cada estratégia técnica é posta à prova no histórico diário real de TODAS as ações/cripto da app.
- Os parâmetros (alvos de lucro e stop, em múltiplos da volatilidade ATR, e prazo máximo) são escolhidos
  só na parte antiga do histórico (treino).
- A estratégia só fica ATIVA se também ganhar na parte recente (teste) — dados que não foram usados para a afinar —
  e se ganhar mais do que entrar num dia qualquer com as mesmas regras de saída (a "base").
- Hoje: os ativos onde uma estratégia ativa dispara são as oportunidades; a melhor é a da estratégia com
  maior ganho médio comprovado (desempate pela Nota Hot Assets). Se nenhuma dispara: "esperar".

Saída em escada (lucros pequenos aos poucos): metade no 1.º alvo, depois o stop sobe para o preço de entrada,
o resto no 2.º alvo; se nada acontecer até ao prazo, sai e espera pela próxima.
Tudo em Python puro (sem numpy) para correr no Mac do utilizador.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, PriceBar, Quote
from .prices import get_state, set_state

log = logging.getLogger(__name__)

KEY = "edge_stats"
TRACK = "edge_track"
VERSION = 11

SETUPS = {
    "pullback": ("Recuo curto numa tendência a subir",
                 "Está acima da média de 200 dias (tendência de fundo a subir) e caiu forte nos últimos 2 dias."),
    "oversold_uptrend": ("Sobrevendida dentro de uma tendência a subir",
                         "Continua acima da média de 200 dias, mas o RSI caiu abaixo de 35: queda exagerada num ativo que sobe."),
    "deep_dip": ("Queda forte (RSI abaixo de 30)",
                 "Caiu muito em poucas semanas; historicamente estes exageros tendem a recuperar parte."),
    "breakout": ("Rompeu o máximo de 55 dias",
                 "Fechou acima do máximo dos últimos 55 dias, com a média de 50 dias acima da de 200."),
    "trend_cross": ("Início de tendência (EMA20 cruzou a EMA50)",
                    "A média curta cruzou para cima da média média, acima da média de 200 dias."),
    "rsi2_5": ("Recuo muito forte numa tendência a subir",
               "Tendência de fundo a subir e RSI de 2 dias abaixo de 5: uma das quedas curtas mais fortes do ano."),
    "pullback_ibs": ("Recuo a fechar no mínimo do dia",
                     "Tendência a subir, 2 dias a cair e fechou perto do mínimo do dia (IBS baixo): vendedores esgotados."),
    "boll_low": ("Abaixo da banda de Bollinger inferior",
                 "Fechou mais de 2 desvios abaixo da média de 20 dias, mantendo-se acima da média de 200 dias."),
    "low10": ("Novo mínimo de 10 dias numa tendência a subir",
              "Fechou abaixo do mínimo dos últimos 10 dias, com as médias de 50 e 200 dias a subir."),
    "down3": ("3 dias seguidos a cair",
              "Três fechos seguidos a descer, acima da média de 200 dias."),
    "down4": ("4 dias seguidos a cair numa tendência a subir",
              "Quatro fechos seguidos a descer, com a tendência de fundo a subir."),
    "capitulation": ("Queda com volume muito alto",
                     "Caiu mais de 3% com o dobro do volume habitual, acima da média de 200 dias: venda em pânico."),
    "gap_down": ("Abriu muito abaixo do dia anterior",
                 "Abriu 2% abaixo do mínimo da véspera, acima da média de 200 dias."),
    "macd_low": ("MACD a virar para cima",
                 "O MACD cruzou para cima da linha de sinal ainda abaixo de zero, acima da média de 200 dias."),
    "near_high": ("Perto do máximo de 52 semanas",
                  "Está a menos de 2% do máximo do último ano, com tendência a subir."),
}
# (1.º alvo, 2.º alvo) em ATR, stop em ATR, prazo em sessões
# Saída única (abordagem agressiva): entra com o montante todo e vende TUDO quando chega ao alvo.
# Alvo e stop em múltiplos da volatilidade (ATR), prazo em sessões. O teste escolhe a melhor combinação.
TARGETS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0)
LADDERS = tuple((k, k) for k in TARGETS)
STOPS = (1.5, 2.0, 3.0)
HOLDS = (5, 10, 20)
MIN_BARS = 260
MIN_TEST = {"stock": 150, "crypto": 100, "etf": 120}
MIN_TRAIN = {"stock": 150, "crypto": 100, "etf": 120}
TEST_FRACTION = 0.3
MAX_ATR = {"stock": 4.5, "crypto": 12.0, "etf": 4.5}  # volatilidade diária máxima (%): acima disto o stop fica largo demais
MIN_PRICE = {"stock": 5.0, "crypto": 0.0, "etf": 5.0}
MIN_EXCESS = 0.05  # tem de ganhar pelo menos +0,05 pp por operação acima de entrar num dia qualquer
MIN_HIT = 0.30  # o alvo de venda tem de ser atingido em pelo menos 30% das operações (no treino)
MIN_HIT_H = {"short": 0.55}  # no curto prazo (rápido) o alvo tem de chegar na maioria das vezes
# acertar muitas vezes não chega: com custos, o ganho médio por operação tem de ser claramente positivo
MIN_MEAN_H = {"short": 0.15}
MAX_STOP_SHORT = {"stock": 8.0, "crypto": 10.0, "etf": 6.0}  # perda máxima no stop (%) aceite no curto prazo


# Cripto (Revolut X): lucros pequenos e frequentes. Alvos mais curtos, prazos curtos, comissões descontadas.
CRYPTO_TARGETS = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0)
CRYPTO_STOPS = (1.0, 1.5, 2.0, 3.0)
CRYPTO_HOLDS = (3, 5, 10)
# custos reais por operação completa (compra + venda), em %:
# ações: diferença compra/venda e escorregamento na Trading 212 (sem comissão); quem compra a cotação americana
# em euros paga ainda 0,15% de câmbio em cada sentido (mostrado à parte, porque depende da bolsa escolhida).
# cripto: Revolut X 0% maker na compra + até 0,09% taker na venda + margem.
FEE = {"stock": 0.20, "crypto": 0.10, "etf": 0.20}  # ETF: compra-se a versão europeia em euros (sem câmbio)
FX_FEE = 0.30
# liquidez mínima (média de 20 dias, em US$ negociados por dia): evita diferenças grandes entre compra e venda
MIN_LIQ = {"stock": 10_000_000.0, "crypto": 1_000_000.0, "etf": 0.0}


def tradable(x: dict, i: int, typ: str) -> bool:
    c, a = x["c"][i], x["atr"][i]
    if not (bool(a) and c >= MIN_PRICE[typ] and a / c * 100 <= MAX_ATR[typ]):
        return False
    if MIN_LIQ[typ]:
        v = x["v"][max(0, i - 20):i]
        if typ == "stock":  # nas ações o volume vem em n.º de ações: passa a US$
            v = [q * p for q, p in zip(v, x["c"][max(0, i - 20):i]) if q]
        if not v or sum(v) / len(v) < MIN_LIQ[typ]:
            return False
    return True


# ---------------------------------------------------------------- indicadores
def _sma(c: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(c)
    acc = 0.0
    for i, v in enumerate(c):
        acc += v
        if i >= n:
            acc -= c[i - n]
        if i >= n - 1:
            out[i] = acc / n
    return out


def _ema(c: list[float], n: int) -> list[float]:
    k, out, e = 2 / (n + 1), [], c[0]
    for v in c:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def _rsi(c: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(c)
    up = dn = 0.0
    a = 1 / n
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        up = up * (1 - a) + max(d, 0) * a
        dn = dn * (1 - a) + max(-d, 0) * a
        if i >= n:
            out[i] = 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)
    return out


def indicators(bars: list[tuple]) -> dict:
    """bars: [(data, o, h, l, c, v)] cronológico."""
    o = [b[1] for b in bars]; h = [b[2] for b in bars]; l = [b[3] for b in bars]; c = [b[4] for b in bars]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    n = len(c)
    v = [b[5] or 0 for b in bars]
    hi55: list[float | None] = [None] * n
    lo10: list[float | None] = [None] * n
    hi252: list[float | None] = [None] * n
    for i in range(55, n):
        hi55[i] = max(h[i - 55:i])
    for i in range(10, n):
        lo10[i] = min(l[i - 10:i])
    for i in range(251, n):
        hi252[i] = max(h[i - 251:i + 1])
    sma20 = _sma(c, 20)
    sd20: list[float | None] = [None] * n
    for i in range(19, n):
        m = sma20[i]
        sd20[i] = math.sqrt(sum((q - m) ** 2 for q in c[i - 19:i + 1]) / 20)
    e12, e26 = _ema(c, 12), _ema(c, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    return {"o": o, "h": h, "l": l, "c": c, "v": v, "d": [b[0] for b in bars], "sma200": _sma(c, 200), "sma50": _sma(c, 50),
            "sma20": sma20, "sd20": sd20, "ema20": _ema(c, 20), "ema50": _ema(c, 50), "rsi2": _rsi(c, 2), "rsi14": _rsi(c, 14),
            "atr": _sma(tr, 14), "hi55": hi55, "lo10": lo10, "hi252": hi252, "vavg": _sma(v, 20), "macd": macd, "macd_sig": _ema(macd, 9)}


def fired(x: dict, i: int) -> list[str]:
    c, s200, s50 = x["c"][i], x["sma200"][i], x["sma50"][i]
    r2, r14, hi = x["rsi2"][i], x["rsi14"][i], x["hi55"][i]
    if s200 is None or s50 is None or r14 is None or r2 is None or not x["atr"][i]:
        return []
    out = []
    if c > s200 and s50 > s200 and r2 < 10:
        out.append("pullback")
    if c > s200 and r14 < 35:
        out.append("oversold_uptrend")
    if r14 < 30:
        out.append("deep_dip")
    if hi is not None and c > hi and s50 > s200:
        out.append("breakout")
    if i > 0 and c > s200 and x["ema20"][i] > x["ema50"][i] and x["ema20"][i - 1] <= x["ema50"][i - 1]:
        out.append("trend_cross")
    if i < 5 or x["sd20"][i] is None:
        return out
    cc, o, h, l = x["c"], x["o"], x["h"], x["l"]
    up, trend = c > s200, c > s200 and s50 > s200
    rng = h[i] - l[i]
    ibs = (c - l[i]) / rng if rng > 0 else 0.5
    if trend and r2 < 5:
        out.append("rsi2_5")
    if trend and r2 < 10 and ibs < 0.25:
        out.append("pullback_ibs")
    if up and c < x["sma20"][i] - 2 * x["sd20"][i]:
        out.append("boll_low")
    if trend and x["lo10"][i] is not None and c < x["lo10"][i]:
        out.append("low10")
    if up and c < cc[i - 1] < cc[i - 2] < cc[i - 3]:
        out.append("down3")
    if trend and c < cc[i - 1] < cc[i - 2] < cc[i - 3] < cc[i - 4]:
        out.append("down4")
    va = x["vavg"][i - 1]
    if up and va and x["v"][i] > 2 * va and c < cc[i - 1] * 0.97:
        out.append("capitulation")
    if up and o[i] < l[i - 1] * 0.98:
        out.append("gap_down")
    if up and x["macd"][i] > x["macd_sig"][i] and x["macd"][i - 1] <= x["macd_sig"][i - 1] and x["macd"][i] < 0:
        out.append("macd_low")
    if x["hi252"][i] and c >= x["hi252"][i] * 0.98 and s50 > s200:
        out.append("near_high")
    return out


# ---------------------------------------------------------------- simulação de uma operação
def simulate(x: dict, i: int, k1: float, k2: float, m: float, hold: int, entry: float | None = None) -> dict | None:
    """Entra na abertura da sessão seguinte (ou a `entry`). Metade sai em k1·ATR, stop passa para a entrada,
    o resto sai em k2·ATR; stop inicial m·ATR; no prazo sai ao fecho. Se stop e alvo tocam no mesmo dia, conta o stop
    (pior caso). Devolve None se ainda não acabou."""
    o, h, l, c = x["o"], x["h"], x["l"], x["c"]
    n = len(c)
    if entry is None:
        if i + 1 >= n:
            return None
        e, start = o[i + 1], i + 1
    else:
        e, start = entry, i + 1
    if not e or e <= 0:
        return None
    a = x["atr"][i] / x["c"][i]
    t1, t2, sl = e * (1 + k1 * a), e * (1 + k2 * a), e * (1 - m * a)
    half = False
    got = 0.0
    for j in range(start, min(n, start + hold)):
        stop = e if half else sl
        if l[j] <= stop:
            fill = min(stop, o[j]) if j > start else stop  # se abriu abaixo do stop, vende à abertura (pior que o stop)
            r = (fill / e - 1) * 100
            return {"r": (got + r * (0.5 if half else 1.0)), "days": j - start + 1, "exit": "stop" if not half else "protegido", "j": j}
        if not half and h[j] >= t1:
            half, got = True, (t1 / e - 1) * 100 * 0.5
        if half and h[j] >= t2:
            return {"r": got + (t2 / e - 1) * 100 * 0.5, "days": j - start + 1, "exit": "alvo", "j": j}
    j = start + hold - 1
    if j >= n:
        return None
    r = (c[j] / e - 1) * 100
    return {"r": got + r * (0.5 if half else 1.0), "days": hold, "exit": "prazo", "j": j}


# ---------------------------------------------------------------- estatística
def _stats(rs: list[float]) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0, "mean": 0.0, "win": 0.0, "win_low": 0.0}
    w = sum(1 for r in rs if r > 0) / n
    z = 1.96
    low = (w + z * z / (2 * n) - z * math.sqrt(w * (1 - w) / n + z * z / (4 * n * n))) / (1 + z * z / n)
    return {"n": n, "mean": round(sum(rs) / n, 3), "win": round(w * 100, 1), "win_low": round(low * 100, 1)}


# Prazos: cada um tem a sua grelha de alvos, stops e duração (em sessões; na cripto, dias).
HORIZONS = ("short", "medium", "long")
HORIZON_PT = {"short": "curto prazo", "medium": "médio prazo", "long": "longo prazo"}
GRID = {
    # curto = rápido: lucros pequenos que chegam depressa (até 1 a 2 semanas), alvo atingido na maioria das vezes
    ("stock", "short"): ((0.5, 0.75, 1.0, 1.5, 2.0), (1.5, 2.0, 3.0), (5, 10)),
    ("stock", "medium"): ((2.0, 3.0, 4.0, 6.0), (2.0, 3.0, 4.0), (20, 40)),
    ("stock", "long"): ((4.0, 6.0, 8.0, 12.0), (3.0, 4.0, 6.0), (60, 120)),
    ("crypto", "short"): ((0.5, 0.75, 1.0, 1.5), (1.5, 2.0, 3.0), (3, 5, 7)),
    ("etf", "short"): ((0.5, 0.75, 1.0, 1.5, 2.0), (1.5, 2.0, 3.0), (5, 10)),
    ("etf", "medium"): ((2.0, 3.0, 4.0, 6.0), (2.0, 3.0, 4.0), (20, 40)),
    ("etf", "long"): ((4.0, 6.0, 8.0, 12.0), (3.0, 4.0, 6.0), (60, 120)),
    ("crypto", "medium"): ((1.0, 1.5, 2.0, 3.0, 4.0), (2.0, 3.0, 4.0), (10, 20)),
    ("crypto", "long"): ((3.0, 5.0, 8.0), (3.0, 4.0, 6.0), (40, 90)),
}


def key_for(base: str, horizon: str = "short") -> str:
    return base if horizon in (None, "", "short") else f"{base}:{horizon}"


def _combos(typ: str = "stock", horizon: str = "short"):
    tg, sp, hd_ = GRID[(typ, horizon)]
    for k in tg:
        for m in sp:
            for hd in hd_:
                yield (k, k, m, hd)


_EU_NOW: dict[str, dict] = {}  # ação dos EUA -> cotação europeia em € (para comprar em euros, ex.: Trading 212)
_FX: dict[str, float] = {}  # EUR->USD de agora
_UCITS: dict[str, dict] = {}  # ETF americano -> ETF europeu equivalente (símbolo, preço em €)


def _eu_quotes(s: Session) -> dict[str, dict]:
    """Cotações europeias (Xetra/Frankfurt) das ações americanas, em €, e a taxa EUR→USD de agora."""
    try:
        from . import fxrates
        from .eulistings import listing_map

        eurusd = fxrates.rate(s, "EUR", "USD")
        lm = listing_map(s)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    from .eulistings import tradable_eu

    syms = {v["eu"]: us for us, v in lm.items() if tradable_eu(v.get("eu"))}  # só Xetra e bolsas principais
    if not syms:
        return {}
    rows = s.execute(select(Asset.symbol, Quote.price, Quote.provider_ts, Quote.is_demo).join(Quote, Quote.asset_id == Asset.id)
                     .where(Asset.symbol.in_(list(syms)))).all()
    fresh = datetime.now(timezone.utc) - timedelta(days=5)
    for eu, px, ts, demo in rows:
        if px and ts and not demo and ts.replace(tzinfo=timezone.utc) >= fresh:  # cotação parada há dias = não negoceia
            out[syms[eu]] = {"eu": eu, "price": px, "ts": ts, "eurusd": eurusd}
    return out


def load_bars(s: Session) -> dict[str, tuple[str, list[tuple]]]:
    out: dict[str, tuple[str, list[tuple]]] = {}
    try:
        from . import etfs

        _UCITS.clear()
        _UCITS.update(etfs.ucits_quotes(s))
    except Exception:  # noqa: BLE001
        pass
    eu = _eu_quotes(s)
    _EU_NOW.clear()
    _EU_NOW.update(eu)
    try:
        from . import fxrates

        _FX["EURUSD"] = fxrates.rate(s, "EUR", "USD")
    except Exception:  # noqa: BLE001
        _FX.pop("EURUSD", None)
    now = datetime.now(timezone.utc)
    try:  # cripto: todas as moedas da Revolut X com histórico diário da Binance (desde 2020, volume real)
        from . import cryptox

        cx = cryptox.load(MIN_BARS)
    except Exception:  # noqa: BLE001
        cx = {}
    out.update(cx)
    types = ("stock", "etf") if cx else ("stock", "crypto", "etf")
    assets = s.execute(select(Asset.id, Asset.symbol, Asset.asset_type).where(Asset.asset_type.in_(types))).all()
    for aid, sym, typ in assets:
        rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                         .where(PriceBar.asset_id == aid, PriceBar.interval == "1day").order_by(PriceBar.ts)).all()
        bars = [(r[0].date(), r[1], r[2], r[3], r[4], r[5]) for r in rows if r[1] and r[2] and r[3] and r[4]]
        if typ == "etf":
            from . import etfs

            if sym not in etfs.MAP:  # só os ETFs americanos com equivalente europeu (o sinal vem deles)
                continue
        if typ in ("stock", "etf") and bars:  # histórico longo (até 20 anos, com as crises) antes das barras da base de dados
            try:
                from . import deephist

                bars = deephist.merge(deephist.load_one(sym), bars)
            except Exception:  # noqa: BLE001
                pass
        q = s.get(Quote, aid)
        if bars and q and not q.is_demo and q.price and q.provider_ts:  # junta o preço ao vivo (a barra do dia pode faltar)
            qd = q.provider_ts.date()
            if qd > bars[-1][0] and (typ == "crypto" or qd.weekday() < 5):
                bars.append((qd, q.prev_close or q.price, max(q.day_high or q.price, q.price), min(q.day_low or q.price, q.price), q.price, q.volume or 0))
            elif qd == bars[-1][0]:
                d0, o0, h0, l0, _, v0 = bars[-1]
                bars[-1] = (d0, o0, max(h0, q.price), min(l0, q.price), q.price, v0)
        e = eu.get(sym) if typ == "stock" else None
        if bars and e and now.weekday() < 5:
            # Antes da abertura dos EUA (e no pré-mercado), a cotação europeia já mexe: estima o preço de hoje em US$.
            fresh = (now - e["ts"].replace(tzinfo=timezone.utc)).total_seconds() < 45 * 60
            today = now.date()
            if fresh and bars[-1][0] < today:
                implied = e["price"] * e["eurusd"]
                if abs(implied / bars[-1][4] - 1) < 0.2:
                    bars.append((today, bars[-1][4], max(bars[-1][4], implied), min(bars[-1][4], implied), implied, 0))
                    e["premarket"] = True
        if len(bars) >= MIN_BARS:
            out[sym] = (typ, bars)
    return out


REGIME_MIN = 100  # casos mínimos num regime para a app poder dizer "nesta fase do mercado não funciona"
REGIME_PT = {"up": "mercado a subir", "down": "mercado a cair"}


def regimes(s: Session | None, data: dict) -> dict[str, dict]:
    """Fase do mercado em cada dia: 'up' se o índice está acima da sua média de 200 dias, 'down' se está abaixo.
    Ações: S&P 500 (SPY). Cripto: Bitcoin. Serve para ver se cada estratégia funciona com o mercado a cair."""
    out: dict[str, dict] = {}
    src = {}
    if s is not None:
        a = s.scalar(select(Asset).where(Asset.symbol == "SPY"))
        if a:
            rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                             .where(PriceBar.asset_id == a.id, PriceBar.interval == "1day").order_by(PriceBar.ts)).all()
            src["stock"] = [(r[0].date(), r[1], r[2], r[3], r[4], r[5]) for r in rows if r[4]]
            try:  # 20 anos do mercado americano, para as fases de mercado cobrirem as crises
                from . import deephist

                src["stock"] = deephist.merge(deephist.load_one("SPY"), src["stock"])
            except Exception:  # noqa: BLE001
                pass
    if "BTC" in data:
        src["crypto"] = data["BTC"][1]
    if "stock" in src:
        src["etf"] = src["stock"]
    for typ, bars in src.items():
        if len(bars) < 210:
            continue
        x = indicators(bars)
        out[typ] = {d: ("up" if c > s2 else "down") for d, c, s2 in zip(x["d"], x["c"], x["sma200"]) if s2}
    return out


_EXS = ("prazo", "alvo", "stop", "protegido")
_EXI = {k: i for i, k in enumerate(_EXS)}


class _Rows:
    """Operações simuladas guardadas de forma compacta (o teste com 20 anos de histórico cria milhões)."""
    __slots__ = ("d", "r", "n", "x")

    def __init__(self):
        from array import array

        self.d: list = []
        self.r = array("f")
        self.n = array("H")
        self.x = array("b")

    def append(self, row: tuple) -> None:
        d, r, n, x = row
        self.d.append(d)
        self.r.append(r)
        self.n.append(min(n, 65535))
        self.x.append(_EXI[x])

    def __len__(self) -> int:
        return len(self.d)

    def __iter__(self):
        for d, r, n, x in zip(self.d, self.r, self.n, self.x):
            yield d, r, n, _EXS[x]


def backtest(data: dict[str, tuple[str, list[tuple]]], regime: dict | None = None, horizon: str = "short") -> dict:
    """Testa todas as estratégias e escolhe as regras de saída no treino; valida no teste."""
    by: dict[tuple, dict[tuple, list[tuple[date, float, int]]]] = {}
    dates: dict[str, list[date]] = {}
    for sym, (typ, bars) in data.items():
        x = indicators(bars)
        last: dict[str, int] = {}
        for i in range(200, len(bars) - 1):
            if not tradable(x, i, typ):
                continue
            names = fired(x, i)
            if i % 7 == 0:
                names = names + ["_base"]
            for nm in names:
                if nm != "_base" and i - last.get(nm, -99) < 5:
                    continue
                last[nm] = i
                for cb in _combos(typ, horizon):
                    t = simulate(x, i, *cb)
                    if t:
                        g = by.setdefault((typ, nm), {})
                        rw = g.get(cb)
                        if rw is None:
                            rw = g[cb] = _Rows()
                        rw.append((x["d"][i], t["r"] - FEE[typ], t["days"], t["exit"]))
            dates.setdefault(typ, []).append(x["d"][i])
    res: dict = {"horizon": horizon, "version": VERSION, "at": datetime.now(timezone.utc).isoformat(), "setups": {}, "cutoff": {}}
    for typ, ds in dates.items():
        lo, hi = min(ds), max(ds)
        cut = hi - timedelta(days=int((hi - lo).days * TEST_FRACTION))
        res["cutoff"][typ] = cut.isoformat()
        base = by.get((typ, "_base"), {})
        for nm in SETUPS:
            trades = by.get((typ, nm))
            if not trades:
                continue
            best, best_m = None, -1e9
            for cb, rows in trades.items():  # critério: ganho médio por dia investido (o dinheiro fica livre mais cedo)
                tr = [(r, dd) for d, r, dd, _h in rows if d < cut]
                hits = sum(1 for d, _, _, h in rows if d < cut and h == "alvo")
                if len(tr) >= MIN_TRAIN[typ] and hits / len(tr) >= MIN_HIT_H.get(horizon, MIN_HIT):  # um alvo que quase nunca chega não é um alvo
                    mm = sum(r for r, _ in tr) / sum(dd for _, dd in tr)
                    if mm > best_m:
                        best, best_m = cb, mm
            if not best:
                continue
            rows = trades[best]
            tr = _stats([r for d, r, _, _h in rows if d < cut])
            te = _stats([r for d, r, _, _h in rows if d >= cut])
            allr = _stats([r for _, r, _, _h in rows])
            bt = _stats([r for d, r, _, _h in base.get(best, []) if d >= cut])
            days = [dd for d, _, dd, _h in rows if d >= cut]
            hit = [h for d, _, _, h in rows if d >= cut]
            dta = sorted(dd for d, _, dd, h in rows if d >= cut and h == "alvo")
            fast = round(sum(1 for d, _, dd, h in rows if d >= cut and h == "alvo" and dd <= 5) / len(hit) * 100, 1) if hit else None
            hit_tr = [h for d, _, _, h in rows if d < cut]
            stop_rate = round(sum(1 for h in hit if h in ("stop", "protegido")) / len(hit) * 100, 1) if hit else None
            excess = round(te["mean"] - bt["mean"], 3)
            # consistência: o histórico dividido em 4 períodos; tem de bater a base em pelo menos 3
            span = (hi - lo).days
            cuts = [lo + timedelta(days=span * k // 4) for k in range(4)] + [hi + timedelta(days=1)]
            folds = []
            for a, b in zip(cuts, cuts[1:]):
                fr = [r for d, r, _, _h in rows if a <= d < b]
                fb = [r for d, r, _, _h in base.get(best, []) if a <= d < b]
                folds.append(round(sum(fr) / len(fr) - sum(fb) / len(fb), 3) if len(fr) >= 10 and fb else None)
            good = sum(1 for f in folds if f is not None and f > 0)
            active = (te["n"] >= MIN_TEST[typ] and te["mean"] >= MIN_MEAN_H.get(horizon, 0.0) and te["mean"] > 0 and tr["mean"] > 0
                      and excess >= MIN_EXCESS and good >= 3)
            rg = (regime or {}).get(typ) or {}
            by_rg = {}
            for k in (("up", "down") if rg else ()):
                rr = [(r, h) for d, r, _, h in rows if rg.get(d) == k]
                by_rg[k] = _stats([r for r, _h in rr])
                by_rg[k]["hit"] = round(sum(1 for _r, h in rr if h == "alvo") / len(rr) * 100, 1) if rr else None
            res["setups"][f"{typ}:{nm}"] = {
                "regime": by_rg,
                "type": typ, "setup": nm, "k1": best[0], "k2": best[1], "stop": best[2], "hold": best[3],
                "train": tr, "test": te, "all": allr, "base_test": bt, "excess": excess,
                "avg_days": round(sum(days) / len(days), 1) if days else None, "active": active,
                "folds": folds, "folds_good": good, "hit": round(sum(1 for h in hit if h == "alvo") / len(hit) * 100, 1) if hit else None, "stop_rate": stop_rate,
                "days_to_target": dta[len(dta) // 2] if dta else None, "hit_5d": fast,
                "train_hit": round(sum(1 for h in hit_tr if h == "alvo") / len(hit_tr) * 100, 1) if hit_tr else None,
                "from": lo.isoformat(), "cut": cut.isoformat(),
            }
    return res


def refresh(s: Session) -> dict:
    res = backtest(load_bars(s))
    set_state(s, KEY, res)
    return {k: (v["active"], v["test"]["n"], v["test"]["mean"], v["excess"]) for k, v in res["setups"].items()}


# ---------------------------------------------------------------- hoje
def _add_sessions(d: date, n: int, typ: str) -> date:
    if typ == "crypto":
        return d + timedelta(days=n)
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def levels(entry: float, atr_pct: float, st: dict, today: date, typ: str) -> dict:
    a = atr_pct / 100
    t1, t2, sl = entry * (1 + st["k1"] * a), entry * (1 + st["k2"] * a), entry * (1 - st["stop"] * a)
    return {"entry": entry, "take1": t1, "take2": t2, "target": t2, "target_pct": round(st["k2"] * atr_pct, 1), "stop": sl,
            "take1_pct": round(st["k1"] * atr_pct, 1),
            "take2_pct": round(st["k2"] * atr_pct, 1), "stop_pct": round(-st["stop"] * atr_pct, 1),
            "until": _add_sessions(today, st["hold"], typ).isoformat(), "hold": st["hold"]}


def scan(s: Session, stats: dict | None = None, data: dict | None = None, today: date | None = None,
         regime_now: dict | None = None) -> list[dict]:
    """Ativos onde uma estratégia ATIVA dispara na última sessão. Ordenados do melhor para o pior."""
    stats = stats or get_state(s, KEY)
    act = {k: v for k, v in (stats.get("setups") or {}).items() if v.get("active")}
    if not act:
        return []
    data = data if data is not None else load_bars(s)
    out = []
    today = today or datetime.now(timezone.utc).date()
    try:
        from . import cryptox

        usdc = cryptox.usdc_set(s) if s is not None else set()
    except Exception:  # noqa: BLE001
        usdc = set()
    for sym, (typ, bars) in data.items():
        if (today - bars[-1][0]).days > 4:  # sem preço recente: não arrisca
            continue
        x = indicators(bars)
        i = len(bars) - 1
        if not tradable(x, i, typ):
            continue
        rnow = (regime_now or {}).get(typ)
        cands = []
        for nm in fired(x, i):
            v = act.get(f"{typ}:{nm}")
            if not v:
                continue
            rs = (v.get("regime") or {}).get(rnow) if rnow else None
            if rs and rs["n"] >= REGIME_MIN and rs["mean"] <= 0:  # nesta fase do mercado esta estratégia perdeu: não entra
                continue
            cands.append(v)
        if not cands:
            continue
        st = max(cands, key=lambda v: v["test"]["mean"])
        atr_pct = x["atr"][i] / x["c"][i] * 100
        if stats.get("horizon") == "short" and st["stop"] * atr_pct > MAX_STOP_SHORT[typ]:
            continue  # no curto prazo (lucros pequenos e rápidos) um stop muito largo apaga vários lucros de uma vez
        e = _EU_NOW.get(sym) if typ == "stock" else None
        eu_lv = None
        if e and e.get("eurusd"):
            lvu = levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ)
            ep = e["price"] if (datetime.now(timezone.utc) - e["ts"].replace(tzinfo=timezone.utc)).total_seconds() < 45 * 60 else x["c"][i] / e["eurusd"]
            eu_lv = {"symbol": e["eu"], "entry": ep, "take2": ep * (1 + lvu["take2_pct"] / 100), "stop": ep * (1 + lvu["stop_pct"] / 100),
                     "premarket": bool(e.get("premarket"))}
        elif typ == "etf" and _UCITS.get(sym):
            # ETF: compra-se o equivalente europeu (UCITS) em euros na Xetra; os níveis em % aplicam-se ao preço dele
            u = _UCITS[sym]
            lvu = levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ)
            ep = u["price"]
            eu_lv = {"symbol": u["symbol"], "entry": ep, "take2": ep * (1 + lvu["take2_pct"] / 100), "stop": ep * (1 + lvu["stop_pct"] / 100),
                     "premarket": False}
        elif typ == "stock" and _FX.get("EURUSD"):
            # sem cotação europeia: compra-se a ação americana em euros (a corretora converte); preços em € à taxa de hoje
            lvu = levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ)
            ep = x["c"][i] / _FX["EURUSD"]
            eu_lv = {"symbol": sym, "entry": ep, "take2": ep * (1 + lvu["take2_pct"] / 100), "stop": ep * (1 + lvu["stop_pct"] / 100),
                     "premarket": False, "fx": True}
        rs_now = (st.get("regime") or {}).get(rnow) if rnow else None
        hit_all = st.get("hit")
        hit = hit_all
        if hit is not None and rs_now and rs_now.get("hit") is not None and rs_now["n"] >= REGIME_MIN:
            hit = min(hit, rs_now["hit"])  # usa a % mais prudente: a do teste ou a desta fase do mercado
        if typ == "etf":
            from .etfs import name_of

            etf_name = name_of(sym)
        else:
            etf_name = None
        out.append({"symbol": sym, "type": typ, "etf_name": etf_name, "usdc": sym in usdc, "eu": eu_lv, "setup": st["setup"], "setup_label": SETUPS[st["setup"]][0],
                    "setup_why": SETUPS[st["setup"]][1], "signal_date": bars[i][0].isoformat(), "atr_pct": round(atr_pct, 2),
                    "rsi14": round(x["rsi14"][i] or 0, 1),
                    "trend": "a subir" if x["sma200"][i] and x["c"][i] > x["sma200"][i] else "a descer" if x["sma200"][i] else "indefinida",
                    "also": [SETUPS[c["setup"]][0] for c in cands if c is not st],
                    "levels": levels(x["c"][i], atr_pct, st, max(today, bars[i][0]), typ),
                    "proof": {"n": st["test"]["n"], "mean": st["test"]["mean"], "win": st["test"]["win"], "win_low": st["test"]["win_low"],
                              "excess": st["excess"], "avg_days": st["avg_days"], "since": stats.get("cutoff", {}).get(typ),
                              "folds_good": st.get("folds_good"), "hit": hit, "hit_all": hit_all, "stop_rate": st.get("stop_rate"),
                              "days_to_target": st.get("days_to_target"), "hit_5d": st.get("hit_5d"),
                              "regime": rnow, "regime_stats": (st.get("regime") or {}).get(rnow) if rnow else None},
                    "hi252_dist": round((x["c"][i] / x["hi252"][i] - 1) * 100, 1) if x["hi252"][i] else None,
                    "drop5": round((x["c"][i] / x["c"][i - 5] - 1) * 100, 1) if i >= 5 else None,
                    "drop20": round((x["c"][i] / x["c"][i - 20] - 1) * 100, 1) if i >= 20 else None})
    out.sort(key=lambda o: o["proof"]["mean"], reverse=True)
    return out


# ---------------------------------------------------------------- histórico real das ideias mostradas
def record(s: Session, opps: list[dict], top: int = 5) -> int:
    tr = get_state(s, TRACK) or {}
    items = list(tr.get("items") or [])
    seen = {(it["symbol"], it["setup"]) for it in items if it["status"] == "open"}
    n = 0
    for o in opps[:top]:
        if (o["symbol"], o["setup"]) in seen:
            continue
        items.append({"symbol": o["symbol"], "type": o["type"], "setup": o["setup"], "date": o["signal_date"],
                      "levels": o["levels"], "status": "open"})
        n += 1
    set_state(s, TRACK, {"items": items[-600:]})
    return n


def evaluate_track(s: Session, data: dict | None = None) -> dict:
    tr = get_state(s, TRACK) or {}
    items = list(tr.get("items") or [])
    if not any(it["status"] == "open" for it in items):
        return {"closed": 0}
    stats = get_state(s, KEY) or {}
    data = data if data is not None else load_bars(s)
    closed = 0
    for it in items:
        if it["status"] != "open" or it["symbol"] not in data:
            continue
        typ, bars = data[it["symbol"]]
        d0 = date.fromisoformat(it["date"])
        idx = next((k for k, b in enumerate(bars) if b[0] == d0), None)
        st = (stats.get("setups") or {}).get(f"{typ}:{it['setup']}")
        if idx is None or not st:
            continue
        x = indicators(bars)
        lv = it["levels"]
        t = simulate(x, idx, st["k1"], st["k2"], st["stop"], lv["hold"], entry=lv["entry"])
        if t:
            it.update(status="closed", r=round(t["r"], 2), exit=t["exit"], closed=bars[t["j"]][0].isoformat())
            closed += 1
    set_state(s, TRACK, {"items": items})
    return {"closed": closed}


def track_summary(s: Session) -> dict:
    items = (get_state(s, TRACK) or {}).get("items") or []
    done = [it for it in items if it["status"] == "closed"]
    st = _stats([it["r"] for it in done])
    return {**st, "open": sum(1 for it in items if it["status"] == "open"), "recent": list(reversed(done[-8:])),
            "since": items[0]["date"] if items else None}


TRACK_MIN = 20


def apply_track(stats: dict, track: dict) -> dict:
    """Aprende com as ideias reais que a app mostrou: uma estratégia que, depois de pelo menos 20 ideias fechadas,
    está a perder dinheiro na vida real é desligada, mesmo que o teste no histórico seja bom."""
    by: dict[str, list[float]] = {}
    for it in track.get("items") or []:
        if it.get("status") == "closed" and it.get("r") is not None:
            by.setdefault(f"{it['type']}:{it['setup']}", []).append(it["r"])
    for k, v in (stats.get("setups") or {}).items():
        rs = by.get(k, [])
        v["live"] = _stats(rs)
        if len(rs) >= TRACK_MIN and sum(rs) / len(rs) < 0 and v.get("active"):
            v["active"], v["track_off"] = False, True
    return stats


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def opportunity_score(o: dict, earnings_in_hold: bool = False, learned_bonus: int = 0) -> tuple[int, list[dict]]:
    """Nota Hot Assets (0–100): uma só nota para escolher entre as compras de AGORA. É ela que ordena a lista.
    Pesa sobretudo o que foi testado no histórico (20 anos, com custos):
    - 50 pts: quantas vezes uma compra igual chegou ao alvo de lucro (a % mais prudente);
    - 25 pts: quanto ganhou em média por cada 1% arriscado no stop (o lucro compensa o risco?);
    - 10 pts: se funcionou em todos os períodos do histórico (crises incluídas);
    - 10 pts: qualidade da empresa (cripto: par direto com USDC);
    -  5 pts: o que a app aprendeu com os resultados reais."""
    pf = o["proof"]
    hit, mean = pf.get("hit") or 0, pf.get("mean") or 0
    sp = abs((o.get("levels") or {}).get("stop_pct") or 0) or 1.0
    eff = mean / sp
    q = o.get("quality")
    parts = [
        {"label": "Vezes que chegou ao alvo no teste", "value": f"{round(hit)}%", "pts": round(_clamp((hit - 25) / 25) * 50)},
        {"label": "Ganho médio por cada 1% arriscado (com custos)", "value": f"{eff:+.2f}".replace(".", ","), "pts": round(_clamp(eff / 0.2) * 25)},
        {"label": "Funcionou nos vários períodos (crises incluídas)", "value": f"{pf.get('folds_good') or 0}/4", "pts": round((pf.get("folds_good") or 0) / 4 * 10)},
    ]
    if o.get("type") == "etf":
        parts.append({"label": "Cabaz de muitas empresas (sem o risco de uma só)", "value": "sim", "pts": 10})
    elif o.get("type") == "crypto":
        parts.append({"label": "Par direto com USDC na Revolut X", "value": "sim" if o.get("usdc") else "não (só com dólares)",
                      "pts": 10 if o.get("usdc") else 0})
    else:
        parts.append({"label": "Qualidade da empresa", "value": "—" if q is None else f"{round(q)}/100",
                      "pts": 4 if q is None else 10 if q >= 65 else 6 if q >= 45 else 0})
    if sp > 15:
        parts.append({"label": "Perda se bater no stop", "value": f"−{sp:.0f}%".replace(".", ","), "pts": -10 if sp > 25 else -5})
    if earnings_in_hold:
        parts.append({"label": "Resultados trimestrais antes do prazo", "value": "sim", "pts": -15})
    if learned_bonus:
        parts.append({"label": "Aprendido com os resultados reais", "value": "a favor", "pts": 5 * learned_bonus})
    return max(0, min(100, sum(p_["pts"] for p_ in parts))), parts


def _pct(x: float, d: int = 1) -> str:
    return ("+" if x > 0 else "−" if x < 0 else "") + f"{abs(x):.{d}f}".replace(".", ",") + "%"


MESES_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def explain(o: dict) -> dict:
    """Porque comprar, em linguagem simples: o que aconteceu, o que costuma acontecer a seguir, a fase do mercado, os riscos."""
    pf, lv = o["proof"], o["levels"]
    crypto = o["type"] == "crypto"
    what = "a moeda" if crypto else "a ação"
    pts: list[dict] = []
    d5, d20 = o.get("drop5"), o.get("drop20")
    moved = []
    if d5 is not None and d5 < -1:
        moved.append(f"{_pct(d5).lstrip('−')} na última semana")
    if d20 is not None and d20 < -3:
        moved.append(f"{_pct(d20).lstrip('−')} no último mês")
    if moved:
        moved = ["caiu " + moved[0]] + moved[1:]
    pts.append({"tone": "pos", "title": "O que aconteceu",
                "text": (f"{what[0].upper() + what[1:]} " + " e ".join(moved) + ". " if moved else "") + o["setup_why"]})
    since = pf.get("since")
    sd = f" desde {int(since[8:10])} {MESES_PT[int(since[5:7]) - 1]} {since[:4]}" if since else ""
    if pf.get("hit") is not None:
        pts.append({"tone": "pos", "title": "O que costuma acontecer a seguir",
                    "text": f"Das {pf['n']:,} vezes em que isto aconteceu{sd}".replace(",", " ")
                            + f", o preço chegou ao alvo ({_pct(lv['take2_pct'])}) em {round(pf.get('hit_all') or pf['hit'])}% dos casos"
                            + (f" e bateu no stop ({_pct(lv['stop_pct'])}) em {round(pf['stop_rate'])}%" if pf.get("stop_rate") is not None else "")
                            + f". Nas restantes saiu no fim do prazo. Em média, cada operação deu {_pct(pf['mean'], 2)}, já depois dos custos."})
    if pf.get("days_to_target"):
        dd = pf["days_to_target"]
        pts.append({"tone": "pos", "title": "Quanto tempo costuma demorar",
                    "text": f"Quando chegou ao alvo, demorou normalmente {dd} {'dia' if dd == 1 else 'dias'} de bolsa"
                            + (f"; em {round(pf['hit_5d'])}% de todas as compras o alvo chegou numa semana ou menos" if pf.get("hit_5d") is not None else "")
                            + f". Se não chegar até {lv.get('until')}, vende-se no fim do prazo."})
    rs, rn = pf.get("regime_stats"), pf.get("regime")
    if rn:
        mkt = "o Bitcoin" if crypto else "o mercado americano"
        phase = "está a cair (abaixo da média dos últimos 200 dias)" if rn == "down" else "está a subir (acima da média dos últimos 200 dias)"
        if rs and rs["n"] >= 30:
            txt = (f"Agora {mkt} {phase}. Nesta fase, esta mesma estratégia deu em média {_pct(rs['mean'], 2)} por operação "
                   f"em {rs['n']} casos, com lucro em {round(rs['win'])}%"
                   + (f" e chegou ao alvo em {round(rs['hit'])}%" if rs.get("hit") is not None else "") + ".")
            if pf.get("hit") is not None and pf.get("hit_all") is not None and pf["hit"] < pf["hit_all"] - 0.5:
                txt += f" Por prudência, a app mostra a % mais baixa das duas: {round(pf['hit'])}%."
            tone = "pos" if rs["mean"] > 0 else "neg"
        else:
            txt = f"Agora {mkt} {phase}. Há poucos casos desta estratégia nesta fase do mercado: o risco é maior do que o habitual."
            tone = "neutral"
        pts.append({"tone": tone, "title": "Fase do mercado", "text": txt})
    q = o.get("quality")
    if q is not None and not crypto:
        pts.append({"tone": "pos" if q >= 65 else "neutral" if q >= 45 else "neg", "title": "A empresa",
                    "text": ("Empresa sólida" if q >= 65 else "Empresa razoável" if q >= 45 else "Empresa com pontos fracos") + f" ({round(q)} em 100)."
                            + ("" if q >= 45 else " Serve só para esta compra curta, não para guardar.")})
    risks = []
    if o.get("earnings"):
        risks.append(f"apresenta resultados a {int(o['earnings'][8:10])} {MESES_PT[int(o['earnings'][5:7]) - 1]}, antes do prazo: o preço pode saltar muito")
    if abs(lv["stop_pct"]) > 15:
        risks.append(f"o stop é largo ({_pct(lv['stop_pct'])}): quando corre mal, perde-se mais de uma vez")
    hd = o.get("hi252_dist")
    if hd is not None and hd > -3:
        risks.append("está perto do máximo do último ano")
    if risks:
        pts.append({"tone": "neg", "title": "Riscos", "text": "Atenção: " + "; ".join(risks) + "."})
    head = (f"Compra de curto prazo para apanhar a recuperação de uma queda exagerada: vende tudo a {_pct(lv['take2_pct'])} "
            f"ou sai no stop ({_pct(lv['stop_pct'])}). Não é para ficar com {('ela' if not crypto else 'ela')} muito tempo.")
    return {"head": head, "points": pts}


def rank(s: Session, opps: list[dict]) -> list[dict]:
    """Ordena pela Nota de oportunidade: a 1.ª da lista é a melhor para investir agora."""
    try:
        from . import radar

        ms = radar.moments(s, "short")
        cs = radar.company_scores(s)
    except Exception:  # noqa: BLE001
        ms, cs = {}, {}
    try:  # cotações secundárias na Europa (pouco negociadas, velas com falhas): conta só a cotação principal
        from .eulistings import listing_map

        dup = {v["eu"] for v in listing_map(s).values() if v.get("eu")}
        opps = [o for o in opps if o["symbol"] not in dup]
    except Exception:  # noqa: BLE001
        pass
    cur = dict(s.execute(select(Asset.symbol, Asset.currency).where(Asset.symbol.in_([o["symbol"] for o in opps]))).all()) if opps else {}
    for o in opps:
        o["currency"] = cur.get(o["symbol"]) or "USD"
        m = ms.get(o["symbol"]) or {}
        q = (cs.get(o["symbol"]) or (None, None))[0]
        o["nota"], o["nota_label"], o["quality"] = m.get("final"), m.get("final_label"), q
        earn = False
        if o["type"] == "stock":
            ne = (get_state(s, f"fund:{o['symbol']}") or {}).get("next_earnings")
            if ne:
                ed = datetime.fromtimestamp(ne, tz=timezone.utc).date()
                earn = datetime.now(timezone.utc).date() <= ed <= date.fromisoformat(o["levels"]["until"])
                o["earnings"] = ed.isoformat() if earn else None
        bonus = 0
        try:
            from . import hotday

            hr = get_state(s, hotday.RULES) or {}
            bonus = min(1, hotday.preferred(hr, {"source": "estrategia", "type": o["type"],
                                                 "ft": {"rsi14": o["rsi14"], "atr_pct": o["atr_pct"], "trend": o.get("trend", "indefinida")}}))
        except Exception:  # noqa: BLE001
            pass
        o["score"], o["score_parts"] = opportunity_score(o, earn, bonus)
        o["why"] = explain(o)
    # Trading 212 (se a chave estiver ligada): existe lá? compra-se em euros (sem câmbio)?
    try:
        from . import t212

        tix = t212.index()
    except Exception:  # noqa: BLE001
        tix = None
    if tix is not None:
        for o in opps:
            if o["type"] == "stock":
                v = tix.get(o["symbol"].upper())
                o["t212"] = {"available": bool(v), "eur": bool(v and v["eur"]), "eur_ticker": v["eur"] if v else None,
                             "name": (v or {}).get("name")}
    # resultados trimestrais antes do fim do prazo: o salto do preço nesse dia não está no teste. Para não enganar,
    # estas ficam fora dos Hot Assets (aparecem só em Explorar, com o aviso).
    for o in opps:
        if o.get("earnings"):
            o["held_back"] = "earnings"
    # a 1.ª é a de nota mais alta (a nota pesa sobretudo a % de chegar ao alvo); desempate pela %
    opps.sort(key=lambda o: (o["score"], o["proof"].get("hit") or 0, o["levels"]["stop_pct"]), reverse=True)
    return opps


# ---------------------------------------------------------------- ciclo completo (job) e vista para a app
NOW = "edge_now"
MIN_SCORE = 35  # abaixo disto a compra é fraca demais para ser Hot Asset (melhor esperar)


def cycle(s: Session, force_backtest: bool = False) -> dict:
    """Para cada prazo (curto, médio, longo): refaz o teste no histórico 1x por dia e procura as oportunidades de agora.
    Avalia as ideias antigas e regista os Hot Assets do dia (curto prazo)."""
    data = load_bars(s)
    rg = regimes(s, data)
    rnow = {k: v[max(v)] for k, v in rg.items() if v}
    set_state(s, "market_regime", {"at": datetime.now(timezone.utc).isoformat(), "now": rnow})
    try:
        from . import hotday

        hr = get_state(s, hotday.RULES) or {}
        if not hr.get("at") or (datetime.now(timezone.utc) - datetime.fromisoformat(hr["at"])).total_seconds() > 20 * 3600:
            hr = hotday.learn(s)
    except Exception:  # noqa: BLE001
        hr = {}
    out: dict = {}
    short_opps: list = []
    deep_n = sum(1 for _k, (typ, b) in data.items() if typ == "stock" and b and b[0][0].year < 2015)
    for h in HORIZONS:
        stats = get_state(s, key_for(KEY, h)) or {}
        fresh = stats.get("at") and stats.get("version") == VERSION and \
            (datetime.now(timezone.utc) - datetime.fromisoformat(stats["at"])).total_seconds() < 20 * 3600 and \
            deep_n - (stats.get("deep") or 0) < 150  # chegou muito histórico longo novo: testa outra vez
        if force_backtest or not fresh:
            stats = backtest(data, rg, h)
            stats["deep"] = deep_n
            if h == "short":
                stats = apply_track(stats, get_state(s, TRACK) or {})
            set_state(s, key_for(KEY, h), stats)
        found = scan(s, stats, data, regime_now=rnow)
        if h == "short":  # + compras rápidas pela "situação" (qualquer fase do mercado), se passaram no teste
            try:
                from . import cryptox, quick

                qs = get_state(s, quick.KEY) or {}
                if force_backtest or qs.get("version") != quick.VERSION or not qs.get("at") or \
                        (datetime.now(timezone.utc) - datetime.fromisoformat(qs["at"])).total_seconds() > 20 * 3600:
                    qs = quick.study(data)
                    set_state(s, quick.KEY, qs)
                us = cryptox.usdc_set(s)
                found += quick.scan_now(qs, data, {o["symbol"] for o in found}, us)
                allr = quick.rank_all(qs, data, us)
                set_state(s, "quick_all", {"at": datetime.now(timezone.utc).isoformat(), "count": len(allr), "items": allr[:80],
                                           "scores": {r["symbol"]: r["score"] for r in allr}})
            except Exception as e:  # noqa: BLE001
                log.warning("compras rápidas por situação: %s", e)
        opps = rank(s, found)
        if hr:  # aplica o que aprendeu com os resultados reais: tira o tipo de escolha que tem perdido
            from . import hotday

            keep = []
            for o in opps:
                it = {"source": "estrategia", "type": o["type"], "ft": {"rsi14": o["rsi14"], "atr_pct": o["atr_pct"], "trend": o.get("trend", "indefinida")}}
                if hotday.blocked(hr, it):
                    o["learned_block"] = True
                else:
                    keep.append(o)
            opps = keep
        for o in opps:
            o["horizon"] = h
        try:  # os Hot Assets passam a ter cotação ao segundo (antes só tinham as que estavam noutras listas)
            from ..models import utcnow

            hs = [o["symbol"] for o in opps if o["type"] != "crypto"][:10]  # só os primeiros: o fornecedor tem limite por minuto
            for a in s.scalars(select(Asset).where(Asset.symbol.in_(hs))).all():
                a.last_tracked_at = utcnow()
        except Exception:  # noqa: BLE001
            pass
        set_state(s, key_for(NOW, h), {"at": datetime.now(timezone.utc).isoformat(), "horizon": h,
                                       "items": [o for o in opps if not o.get("held_back") and o["score"] >= MIN_SCORE],
                                       "held_back": [{"symbol": o["symbol"], "name": o.get("name"), "earnings": o.get("earnings")}
                                                     for o in opps if o.get("held_back")]})
        out[h] = {"active": [k for k, v in stats.get("setups", {}).items() if v.get("active")], "now": len(opps)}
        if h == "short":
            short_opps = opps
    ev = evaluate_track(s, data)
    rec = record(s, short_opps)
    try:  # Hot Assets do dia (para os Resultados)
        from . import hotday

        hotday.record_today(s)
    except Exception:  # noqa: BLE001
        pass
    return {"now": len(short_opps), "recorded": rec, "horizons": out, **ev}


def asset_view(s: Session, symbol: str) -> dict | None:
    """Análise técnica de um ativo com o mesmo motor: tendência, RSI, volatilidade e que estratégias disparam hoje
    (e se estão aprovadas no teste)."""
    a = s.execute(select(Asset).where(Asset.symbol == symbol)).scalar_one_or_none()
    if not a or a.asset_type not in ("stock", "crypto"):
        return None
    one = {}
    rows = s.execute(select(PriceBar.ts, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume)
                     .where(PriceBar.asset_id == a.id, PriceBar.interval == "1day").order_by(PriceBar.ts)).all()
    bars = [(r[0].date(), r[1], r[2], r[3], r[4], r[5]) for r in rows if r[1] and r[2] and r[3] and r[4]]
    q = s.get(Quote, a.id)
    if bars and q and not q.is_demo and q.price and q.provider_ts and q.provider_ts.date() > bars[-1][0]:
        bars.append((q.provider_ts.date(), q.prev_close or q.price, max(q.day_high or q.price, q.price), min(q.day_low or q.price, q.price), q.price, q.volume or 0))
    if a.asset_type == "crypto":  # cripto: o mesmo histórico (Binance) que o motor dos Hot Assets usa
        try:
            from . import cryptox

            cx = cryptox.load_one(symbol)
            if cx:
                bars = cx
        except Exception:  # noqa: BLE001
            pass
    if len(bars) < 210:
        return {"symbol": symbol, "enough": False}
    typ = a.asset_type
    x = indicators(bars)
    i = len(bars) - 1
    c = x["c"][i]
    stats = get_state(s, KEY) or {}
    st_all = stats.get("setups") or {}
    names = fired(x, i)
    sig = []
    for nm in names:
        st = st_all.get(f"{typ}:{nm}")
        item = {"setup": nm, "label": SETUPS[nm][0], "why": SETUPS[nm][1], "active": bool(st and st.get("active")),
                "tested": bool(st)}
        if st:
            item["proof"] = {"n": st["test"]["n"], "mean": st["test"]["mean"], "win": st["test"]["win"], "excess": st["excess"],
                             "folds_good": st.get("folds_good")}
            if st.get("active") and tradable(x, i, typ):
                item["levels"] = levels(c, x["atr"][i] / c * 100, st, bars[i][0], typ)
        sig.append(item)
    sig.sort(key=lambda z: (z["active"], (z.get("proof") or {}).get("mean", -9)), reverse=True)
    s200, s50 = x["sma200"][i], x["sma50"][i]
    trend = "a subir" if s200 and c > s200 and s50 and s50 > s200 else "a descer" if s200 and c < s200 and s50 and s50 < s200 else "indefinida"
    sd = x["sd20"][i]
    return {"symbol": symbol, "enough": True, "date": bars[i][0].isoformat(), "price": c, "currency": a.currency,
            "trend": trend, "above200": bool(s200 and c > s200), "dist200": round((c / s200 - 1) * 100, 1) if s200 else None,
            "rsi14": round(x["rsi14"][i] or 0, 1), "rsi2": round(x["rsi2"][i] or 0, 1), "atr_pct": round(x["atr"][i] / c * 100, 2),
            "boll_z": round((c - x["sma20"][i]) / sd, 2) if sd else None, "hi252_dist": round((c / x["hi252"][i] - 1) * 100, 1) if x["hi252"][i] else None,
            "signals": sig, "tradable": tradable(x, i, typ)}
