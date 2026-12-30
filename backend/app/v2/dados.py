"""Dados da v2: preços de ~420 ações/ETF e das criptomoedas com par USDC na Revolut X, e as séries do mercado global.

Tudo fontes gratuitas e sem chave: Yahoo Finance (ações, índices, juros, dólar, matérias-primas) e Binance (cripto).
Os dados ficam em ficheiros JSON em data/v2; a cópia em memória é a que a app usa.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

from ..config import BASE_DIR
from ..services import market

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
UNIVERSO: dict[str, dict] = json.loads((HERE / "universo.json").read_text(encoding="utf-8"))
ETFS = ["SPY", "QQQ", "IWM", "XLF", "XLK", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLC", "SMH", "GLD", "EEM", "VGK", "EWG"]
MACRO = ["^VIX", "^TNX", "DX-Y.NYB", "CL=F", "GC=F", "HG=F", "HYG", "TLT", "^STOXX50E", "^N225", "EURUSD=X"]
CRIPTO = {"BTC": "Bitcoin", "ETH": "Ethereum", "XRP": "XRP", "BNB": "BNB", "SOL": "Solana", "DOGE": "Dogecoin", "ADA": "Cardano",
          "LINK": "Chainlink", "AVAX": "Avalanche", "LTC": "Litecoin", "DOT": "Polkadot", "BCH": "Bitcoin Cash", "XLM": "Stellar",
          "HBAR": "Hedera", "SHIB": "Shiba Inu", "SUI": "Sui", "PEPE": "Pepe", "BONK": "Bonk", "ENA": "Ethena", "JUP": "Jupiter",
          "TRUMP": "Official Trump", "TRX": "TRON"}
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
# O Yahoo recusa (429) quem diz ser o Chrome sem o ser; com o nome da própria app responde. Visto no Mac em 25/12/2026.
YUA = {"User-Agent": "HotAssetsAI/1.0"}
YH = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
BN = ("https://data-api.binance.vision", "https://api.binance.com")

# memória do processo
FECHOS: dict[str, list[list]] = {}  # símbolo -> [[AAAA-MM-DD, fecho], …] (inclui o dia de hoje, ainda a mexer)
VELAS: dict[str, dict] = {}  # símbolo -> {"at": t, "rows": [[data, o, h, l, c, v], …]}
TRAVAO: dict[str, float] = {}
VISTO: dict[str, float] = {}  # símbolo -> quando chegou o último preço dele (uma fonte pode responder só a uma parte da lista)
META: dict = {"precos_acoes": None, "precos_cripto": None, "historico": None, "volume": {}}


def pasta() -> Path:
    d = Path(os.environ.get("V2_DIR") or BASE_DIR / "data" / "v2")
    d.mkdir(parents=True, exist_ok=True)
    return d


def ler(nome: str, vazio=None):
    f = pasta() / nome
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if vazio is None else vazio


def gravar(nome: str, obj) -> None:
    f = pasta() / nome
    t = f.with_suffix(".tmp")
    t.write_text(json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8")
    t.replace(f)  # troca de uma vez: se a app fechar a meio, o ficheiro antigo fica inteiro


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def tipo(sym: str) -> str:
    return "crypto" if sym in CRIPTO else "etf" if sym in ETFS else "stock"


def carregar() -> None:
    if FECHOS:
        return
    d = ler("fechos.json")
    FECHOS.update(d.get("fechos") or {})
    META.update(d.get("meta") or {})
    VELAS.update(ler("velas.json"))


def guardar() -> None:
    gravar("fechos.json", {"fechos": FECHOS, "meta": META})
    gravar("velas.json", VELAS)


async def _get(c: httpx.AsyncClient, hosts: tuple, path: str, params: dict):
    """Pedido com repetição e servidor alternativo: uma ligação que cai não estraga o ciclo."""


    ult: Exception | None = None
    for i in range(4):
        try:
            r = await c.get(hosts[i % len(hosts)] + path, params=params, headers=YUA if "yahoo" in hosts[0] else None)
            if r.status_code == 200:
                return r.json()
            ult = RuntimeError(f"HTTP {r.status_code}")
            if r.status_code in (400, 404):
                break
            if r.status_code == 429:  # pediu-se demais: espera uns minutos em vez de insistir
                if i:
                    TRAVAO["yahoo" if "yahoo" in hosts[0] else "binance"] = time.time() + 180
                    break
        except (httpx.HTTPError, ValueError) as e:
            ult = e
        await asyncio.sleep(0.6 * (i + 1))
    raise ult or RuntimeError("sem resposta")


def travado(quem: str = "yahoo") -> bool:
    return time.time() < TRAVAO.get(quem, 0)


def semear(s) -> int:
    """Primeira abertura: usa os fechos que a app já tem guardados, para haver análise antes de chegar o histórico novo."""
    from sqlalchemy import select

    from ..models import Asset, PriceBar

    faltam = [x for x in [*ETFS, *UNIVERSO] if len(FECHOS.get(x) or []) < 60]
    ids = {i: x for i, x in s.execute(select(Asset.id, Asset.symbol).where(Asset.symbol.in_(faltam))).all()} if faltam else {}
    n = 0
    for i, sym in ids.items():
        rows = s.execute(select(PriceBar.ts, PriceBar.close).where(PriceBar.asset_id == i, PriceBar.interval == "1day")
                         .order_by(PriceBar.ts.desc()).limit(520)).all()
        if len(rows) >= 260:
            FECHOS[sym] = [[r[0].date().isoformat(), r[1]] for r in reversed(rows) if r[1]]
            n += 1
    return n


def _dia(ts: float, sym: str) -> str:
    if sym in ("^STOXX50E", "^N225"):
        return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
    return market.to_ny(datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)).date().isoformat()


def _spark(d: dict) -> dict[str, tuple[list, dict]]:
    out = {}
    for r in ((d or {}).get("spark") or {}).get("result") or []:
        try:
            x = r["response"][0]
            cl = x["indicators"]["quote"][0].get("close") or []
        except (KeyError, IndexError, TypeError):
            continue
        rows = {_dia(t, r["symbol"]): float(c) for t, c in zip(x.get("timestamp") or [], cl) if c}
        out[r["symbol"]] = ([[k, rows[k]] for k in sorted(rows)], x.get("meta") or {})
    return out


async def historico_acoes(faltam: list[str] | None = None) -> int:
    """Dois anos de fechos diários (20 símbolos por pedido)."""


    syms = faltam or [*MACRO, *ETFS, *UNIVERSO]
    n = 0
    async with httpx.AsyncClient(timeout=25, headers=UA) as c:
        for i in range(0, len(syms), 20):
            if travado():
                break
            try:
                d = await _get(c, YH, "/v7/finance/spark", {"symbols": ",".join(syms[i:i + 20]), "range": "2y", "interval": "1d"})
            except Exception as e:  # noqa: BLE001
                log.info("v2 histórico %s…: %s", syms[i], e)
                continue
            for s, (rows, _m) in _spark(d).items():
                if len(rows) > 30:
                    FECHOS[s] = rows
                    n += 1
            await asyncio.sleep(0.25)
    if n >= 0.9 * len(syms) and not faltam:  # se veio só uma parte, volta-se a tentar no ciclo seguinte
        META["historico"] = agora()
    return n


def por_preco(sym: str, dia: str, preco: float) -> None:
    rows = FECHOS.get(sym)
    if not rows or not preco or preco <= 0:
        return
    if rows[-1][0] == dia:
        rows[-1][1] = preco
    elif dia > rows[-1][0]:
        rows.append([dia, preco])
        del rows[:-560]


async def precos_acoes(syms: list[str] | None = None) -> int:
    """Último preço de cada ação, ETF e indicador (o fecho de hoje vai-se atualizando durante a sessão)."""


    syms = syms or [*MACRO, *ETFS, *UNIVERSO]
    n = 0
    async with httpx.AsyncClient(timeout=20, headers=UA) as c:
        for i in range(0, len(syms), 20):
            if travado():
                break
            try:
                d = await _get(c, YH, "/v7/finance/spark", {"symbols": ",".join(syms[i:i + 20]), "range": "1d", "interval": "5m"})
            except Exception as e:  # noqa: BLE001
                log.info("v2 preços %s…: %s", syms[i], e)
                continue
            for s, (_r, m) in _spark(d).items():
                p, t = m.get("regularMarketPrice"), m.get("regularMarketTime")
                if p and t:
                    por_preco(s, _dia(t, s), float(p))
                    VISTO[s] = time.time()
                    n += 1
            await asyncio.sleep(0.15)
    if n:
        META["precos_acoes"] = agora()
    return n


async def velas_acao(sym: str, max_age: float = 1800) -> list[list] | None:
    """Velas diárias (abertura, máximo, mínimo, fecho, volume) de um ano: servem para medir quanto a ação oscila por dia."""
    v = VELAS.get(sym)
    if v and time.time() - v["at"] < max_age:
        return v["rows"]
    try:
        async with httpx.AsyncClient(timeout=20, headers=UA) as c:
            d = await _get(c, YH, f"/v8/finance/chart/{sym}", {"range": "1y", "interval": "1d"})
        r = d["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        rows = [[_dia(t, sym), *map(float, x)] for t, *x in zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]) if None not in x]
    except Exception as e:  # noqa: BLE001
        log.info("v2 velas %s: %s", sym, e)
        return v["rows"] if v else None
    if rows:
        VELAS[sym] = {"at": time.time(), "rows": rows}
    return rows


LONGO: dict[str, tuple[float, list]] = {}


async def longo(sym: str) -> list[list] | None:
    """Dez anos de fechos de uma ação, pedidos só quando alguém abre a análise dela (guardados por um dia)."""
    v = LONGO.get(sym)
    if v and time.time() - v[0] < 86400:
        return v[1]
    if travado():
        return None
    try:
        async with httpx.AsyncClient(timeout=7, headers=UA) as c:
            r = (await _get(c, YH, f"/v8/finance/chart/{sym}", {"range": "10y", "interval": "1d"}))["chart"]["result"][0]
        rows = [[_dia(t, sym), float(x)] for t, x in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if x]
    except Exception as e:  # noqa: BLE001 — sem isto usa-se a história de dois anos que já cá está
        log.info("v2 história longa %s: %s", sym, e)
        LONGO[sym] = (time.time() - 85800, v[1] if v else [])  # volta a tentar daqui a 10 minutos
        return v[1] if v else None
    if len(LONGO) > 60:
        LONGO.pop(next(iter(LONGO)))
    LONGO[sym] = (time.time(), rows)
    return rows


async def acao_nova(sym: str) -> bool:
    """Uma ação fora da lista: vai buscar o histórico para também se poder analisar."""
    if sym in FECHOS:
        return True
    return bool(await historico_acoes([sym]))


async def historico_cripto() -> int:


    n = 0
    async with httpx.AsyncClient(timeout=25, headers=UA) as c:
        async def um(s: str):
            nonlocal n
            v = VELAS.get(s)
            lim = 1000 if not v else 5
            try:
                k = await _get(c, BN, "/api/v3/klines", {"symbol": f"{s}USDT", "interval": "1d", "limit": lim})
            except Exception as e:  # noqa: BLE001
                log.info("v2 cripto %s: %s", s, e)
                return
            novo = {datetime.fromtimestamp(r[0] / 1000, timezone.utc).date().isoformat(): r for r in k}
            rows = {r[0]: r for r in (v["rows"] if v else [])}
            rows.update({d: [d, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for d, r in novo.items()})
            out = [rows[d] for d in sorted(rows)]
            VELAS[s] = {"at": time.time(), "rows": out}
            FECHOS[s] = [[r[0], r[4]] for r in out]
            n += 1
        sem = asyncio.Semaphore(4)

        async def lim_(s):
            async with sem:
                await um(s)
        await asyncio.gather(*(lim_(s) for s in CRIPTO))
    if n:
        META["precos_cripto"] = agora()
    return n


async def precos_cripto() -> int:
    """Preço de agora de todas as moedas num só pedido."""
    async with httpx.AsyncClient(timeout=12, headers=UA) as c:
        try:
            d = await _get(c, BN, "/api/v3/ticker/price", {"symbols": json.dumps([f"{s}USDT" for s in CRIPTO], separators=(",", ":"))})
        except Exception as e:  # noqa: BLE001
            log.info("v2 preços cripto: %s", e)
            return 0
    hoje = datetime.now(timezone.utc).date().isoformat()
    n = 0
    for x in d:
        s, p = x["symbol"][:-4], float(x["price"])
        por_preco(s, hoje, p)
        v = VELAS.get(s)
        if v and v["rows"] and v["rows"][-1][0] == hoje:
            r = v["rows"][-1]
            r[2], r[3], r[4] = max(r[2], p), min(r[3], p), p
        n += 1
    META["precos_cripto"] = agora()
    return n


async def sentimento_cripto() -> dict:
    try:
        async with httpx.AsyncClient(timeout=10, headers=UA) as c:
            d = (await c.get("https://api.alternative.me/fng/", params={"limit": 8})).json()["data"]
        return {"fng": int(d[0]["value"]), "fng_semana": int(d[-1]["value"])}
    except Exception as e:  # noqa: BLE001
        log.info("v2 medo/ganância: %s", e)
        return {}


async def agenda_macro() -> list[dict] | None:
    """Calendário económico da semana (dados oficiais dos EUA e da zona euro)."""
    try:
        async with httpx.AsyncClient(timeout=12, headers=UA) as c:
            r = await c.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json")
            r.raise_for_status()
            return [x for x in r.json() if x.get("country") in ("USD", "EUR") and x.get("impact") in ("High", "Medium", "Holiday")]
    except Exception as e:  # noqa: BLE001
        log.info("v2 agenda: %s", e)
        return None


def serie(sym: str) -> list[float]:
    return [r[1] for r in FECHOS.get(sym) or []]


def preco(sym: str) -> float | None:
    r = FECHOS.get(sym)
    return r[-1][1] if r else None


def velho(sym: str) -> str | None:
    """Data do último preço, se já não serve para decidir (sessão em falta ou, com a bolsa aberta, mais de 30 minutos)."""
    r = FECHOS.get(sym)
    if not r:
        return None
    d, agora_ = r[-1][0], datetime.now(timezone.utc)
    if tipo(sym) == "crypto":
        return d if d < (agora_ - timedelta(days=1)).date().isoformat() else None
    if len(r) > 1 and (datetime.fromisoformat(d) - datetime.fromisoformat(r[-2][0])).days > 5:
        return r[-2][0]  # há sessões em falta no meio: as médias estariam erradas, mesmo com o preço de hoje certo
    n = agora_.replace(tzinfo=None)
    if d < market.last_session_date(n - timedelta(minutes=45)).isoformat():
        return d
    pa = META.get("precos_acoes")
    visto = VISTO.get(sym) or (datetime.fromisoformat(pa).timestamp() if pa else None)
    if visto and market.is_us_market_open(n) and market.is_us_market_open(n - timedelta(minutes=45)) and time.time() - visto > 1800:
        return d
    return None


def proxima_sessao() -> str:
    """O dia da sessão americana em curso ou da próxima."""
    n = datetime.now(timezone.utc).replace(tzinfo=None)
    ny = market.to_ny(n)
    d = ny.date()
    if market.is_trading_day(d) and (market.is_us_market_open(n) or n < market.session_open_utc(d)):
        return d.isoformat()
    return market.add_sessions(d, 1).isoformat()


# ------------------------------------------------------------------ fora de horas
def fase() -> str | None:
    """"antes" (9:00 às 14:30 em Lisboa) ou "depois" do fecho, quando se negoceia fora da sessão normal."""
    n = datetime.now(timezone.utc).replace(tzinfo=None)
    ny = market.to_ny(n)
    if not market.is_trading_day(ny.date()) or market.is_us_market_open(n):
        return None
    h = ny.hour + ny.minute / 60
    return "antes" if 4 <= h < 9.5 else "depois" if n >= market.session_close_utc(ny.date()) and h < 20 else None


async def fora_de_horas(syms: list[str]) -> int:
    """Preço antes da abertura ou depois do fecho. Um pedido por ação, por isso só para as que interessam."""
    f = fase()
    pre = META.setdefault("fora", {})
    if not f or travado():
        if not f:
            pre.clear()
        return 0
    k = 0
    async with httpx.AsyncClient(timeout=10, headers=UA) as c:
        for s in syms:
            v = pre.get(s)
            if v and v["fase"] == f and time.time() - v["t"] < 280:
                continue
            try:
                r = (await _get(c, YH, f"/v8/finance/chart/{s}", {"range": "1d", "interval": "5m", "includePrePost": "true"}))["chart"]["result"][0]
            except Exception as e:  # noqa: BLE001
                log.info("fora de horas %s: %s", s, type(e).__name__)
                if travado():
                    break
                continue
            q = [(t, x) for t, x in zip(r.get("timestamp") or [], r["indicators"]["quote"][0].get("close") or []) if x]
            per = r["meta"].get("currentTradingPeriod") or {}
            ini, fim = (per.get("pre" if f == "antes" else "post") or {}).get("start", 0), (per.get("pre" if f == "antes" else "post") or {}).get("end", 0)
            q = [x for x in q if ini <= x[0] <= fim]
            ref = preco(s)
            if q and ref:
                pre[s] = {"preco": float(q[-1][1]), "pct": float(q[-1][1]) / ref - 1, "em": datetime.fromtimestamp(q[-1][0], timezone.utc).isoformat(), "fase": f, "t": time.time()}
                k += 1
            await asyncio.sleep(0.12)
    return k


def salto(sym: str) -> bool:
    """Uma ação que muda mais de 35% de um dia para o outro: ou dividiu as ações, ou a fonte errou, ou aconteceu mesmo algo grave.
    Até a história voltar a bater certo (no dia seguinte), a app não manda vender em cima desse preço."""
    r = FECHOS.get(sym) or []
    return tipo(sym) != "crypto" and len(r) > 1 and bool(r[-2][1]) and abs(r[-1][1] / r[-2][1] - 1) > 0.35


def eurusd() -> float:
    return preco("EURUSD=X") or 1.0


def sessoes(dia: str, n: int, cripto: bool) -> str:
    d = date.fromisoformat(dia)
    return (d + timedelta(days=n) if cripto else market.add_sessions(d, n)).isoformat()


async def reserva_acoes(syms: list[str]) -> int:
    """Quando o Yahoo não responde: preço de agora pelo Finnhub (chave grátis, 60 por minuto), para as que estão à frente."""
    from ..services import registry

    fh, n = registry.finnhub(), 0
    if not fh.configured:
        return 0
    for s in syms[:40]:
        r = FECHOS.get(s)
        if not r:
            continue
        try:
            q = await fh.quote(s.replace("-", "."))
        except Exception as e:  # noqa: BLE001
            log.info("v2 reserva %s: %s", s, e)
            break
        if q and q["price"]:
            por_preco(s, market.to_ny(q["provider_ts"]).date().isoformat(), q["price"])
            VISTO[s] = time.time()
            n += 1
    if n:
        META["reserva"] = agora()
    return n
