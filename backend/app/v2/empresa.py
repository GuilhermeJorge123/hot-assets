"""O que está por trás do preço: as contas oficiais das empresas (SEC, todas de uma vez), as compras de quem as gere,
e, nas moedas, quanto valem no total, quantas faltam emitir e como estão as apostas dos profissionais.

Tudo isto só informa: testei usar as contas para escolher (2011–2026) e não melhorou os resultados, por isso não mexe na nota.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from . import dados as D

log = logging.getLogger(__name__)
SEC = {"User-Agent": "HotAssetsAI/2.0 (app pessoal, sem fins comerciais)", "Accept-Encoding": "gzip"}  # a SEC pede que quem pergunta se identifique
VENDAS = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues")
_mem: dict = {}
MOEDAS_ID = {"BTC": "bitcoin", "ETH": "ethereum", "XRP": "ripple", "BNB": "binancecoin", "SOL": "solana", "DOGE": "dogecoin", "ADA": "cardano", "LINK": "chainlink", "AVAX": "avalanche-2", "LTC": "litecoin", "DOT": "polkadot",
             "BCH": "bitcoin-cash", "XLM": "stellar", "HBAR": "hedera-hashgraph", "SHIB": "shiba-inu", "SUI": "sui", "PEPE": "pepe", "BONK": "bonk", "ENA": "ethena", "JUP": "jupiter-exchange-solana", "TRUMP": "official-trump", "TRX": "tron"}


def ler() -> dict:
    if not _mem:
        _mem.update(D.ler("empresas.json") or {})
        _mem.setdefault("contas", {})
        _mem.setdefault("moedas", {})
    return _mem


def _trimestres(n: int) -> list[str]:
    """Os últimos n trimestres já acabados há mais de 25 dias (antes disso quase ninguém entregou contas)."""
    d = date.today() - timedelta(days=25)
    y, q = d.year, (d.month - 1) // 3  # q = trimestres completos este ano
    out = []
    while len(out) < n:
        if q == 0:
            y, q = y - 1, 4
        out.append(f"CY{y}Q{q}")
        q -= 1
    return out


async def contas_todas() -> int:
    """Vendas e lucro por trimestre de todas as empresas da lista, em poucos pedidos à SEC (uma vez por dia)."""
    m = ler()
    if m.get("em_contas") and datetime.now(timezone.utc) - datetime.fromisoformat(m["em_contas"]) < timedelta(hours=24):
        return 0
    async with httpx.AsyncClient(timeout=40, headers=SEC, follow_redirects=True) as c:
        r = await c.get("https://www.sec.gov/files/company_tickers.json")
        r.raise_for_status()
        cik: dict[int, list[str]] = {}
        for v in r.json().values():
            s = v["ticker"].upper()
            if s in D.UNIVERSO:
                cik.setdefault(int(v["cik_str"]), []).append(s)
        out: dict[str, dict] = {}
        for t in _trimestres(7):
            for i, tag in enumerate(("NetIncomeLoss", *VENDAS)):
                await asyncio.sleep(0.15)  # a SEC aceita até 10 pedidos por segundo
                r = await c.get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/{tag}/USD/{t}.json")
                if r.status_code != 200:
                    continue
                for x in r.json().get("data") or []:
                    for s in cik.get(x["cik"], ()):
                        e = out.setdefault(s, {}).setdefault(t[2:], [None, None, x["end"]])
                        k = 1 if i == 0 else 0
                        if e[k] is None:
                            e[k] = x["val"]
    if len(out) > 100:
        m.update(contas=out, em_contas=D.agora())
        D.gravar("empresas.json", m)
    return len(out)


def de(sym: str) -> dict | None:
    """Último trimestre com contas entregues, comparado com o mesmo trimestre do ano anterior."""
    q = ler()["contas"].get(sym) or {}
    for t in sorted(q, reverse=True):
        v, l_, fim = q[t]
        if l_ is None:
            continue
        a = q.get(f"{int(t[:4]) - 1}{t[4:]}") or [None, None, None]
        return {"trimestre": f"{t[5]}.º trimestre de {t[:4]}", "fim": fim, "vendas": v, "lucro": l_, "cresce": v / a[0] - 1 if v and a[0] and a[0] > 0 else None,
                "margem": l_ / v if v and v > 0 else None, "margem_antes": a[1] / a[0] if a[1] is not None and a[0] and a[0] > 0 else None}
    return None


async def moedas() -> int:
    """Valor total, moedas em circulação e distância ao recorde, para as 22 moedas num só pedido (CoinGecko)."""
    m = ler()
    if time.time() - m.get("at_moedas", 0) < 1800:
        return 0
    async with httpx.AsyncClient(timeout=15, headers=D.UA) as c:
        r = await c.get("https://api.coingecko.com/api/v3/coins/markets", params={"vs_currency": "usd", "ids": ",".join(MOEDAS_ID.values()), "per_page": 50})
        r.raise_for_status()
        por = {x["id"]: x for x in r.json()}
        m["moedas"] = {s: {"valor": x.get("market_cap"), "lugar": x.get("market_cap_rank"), "circulam": x.get("circulating_supply"), "total": x.get("max_supply") or x.get("total_supply"), "recorde": (x.get("ath_change_percentage") or 0) / 100,
                           "volume": x.get("total_volume")} for s, i in MOEDAS_ID.items() if (x := por.get(i))}
        m["at_moedas"] = time.time()
        try:  # dólares digitais em circulação: quando crescem, há dinheiro novo pronto a entrar na cripto
            r = await c.get("https://stablecoins.llama.fi/stablecoincharts/all")
            v = [(int(x["date"]), x["totalCirculatingUSD"]["peggedUSD"]) for x in r.json()][-31:]
            m["dolares"] = {"total": v[-1][1], "mes": v[-1][1] / v[0][1] - 1, "serie": [[datetime.fromtimestamp(a, timezone.utc).date().isoformat(), round(b / 1e9, 2)] for a, b in v]}
        except Exception as e:  # noqa: BLE001
            log.info("dólares digitais: %s", type(e).__name__)
    D.gravar("empresas.json", m)
    return len(m["moedas"])


async def passo() -> dict:
    out = {}
    for nome, f in (("contas", contas_todas), ("moedas", moedas)):
        try:
            out[nome] = await f()
        except Exception as e:  # noqa: BLE001 — sem isto a análise continua; só falta esta parte da informação
            log.info("empresa.%s: %s", nome, e)
            out[nome] = None
    return out


async def extra(sym: str) -> dict:
    """O que se pede só quando alguém abre a análise (e fica guardado): gestores a comprar, ou apostas nos futuros."""
    try:
        if sym in D.CRIPTO:
            from ..services import derivatives

            return {"futuros": await asyncio.wait_for(derivatives.get(sym), 6)}
        if sym in D.UNIVERSO:
            from ..services import insiders

            return {"gestores": await asyncio.wait_for(insiders.get(sym), 9)}
    except Exception as e:  # noqa: BLE001
        log.info("extra %s: %s", sym, type(e).__name__)
    return {}
