"""Compras e vendas dos próprios gestores e administradores (formulário 4 da SEC, EUA). Gratuito, sem chave.

Compras em bolsa feitas por quem gere a empresa são dos sinais mais estudados a favor; vendas pesam pouco
(muitas são planeadas ou para pagar impostos). Só ações dos EUA. Guardado 24 h por empresa.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone

import httpx

from ..db import session_scope
from ..providers.base import record_status
from .prices import get_state, set_state

log = logging.getLogger(__name__)
UA = "HotAssetsAI/1.0 hotassets-app@example.com"  # a SEC pede um contacto no User-Agent
DAYS = 90
MAX_FILINGS = 12
_SEM = asyncio.Semaphore(2)  # a SEC aceita até 10 pedidos/s: ficamos bem abaixo


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _ciks(c: httpx.AsyncClient) -> dict[str, int]:
    with session_scope() as s:
        st = get_state(s, "sec:ciks")
    if st.get("map") and st.get("at", "") > (_now() - timedelta(days=7)).isoformat():
        return st["map"]
    r = await c.get("https://www.sec.gov/files/company_tickers.json")
    r.raise_for_status()
    m = {v["ticker"].upper(): int(v["cik_str"]) for v in r.json().values()}
    with session_scope() as s:
        set_state(s, "sec:ciks", {"at": _now().isoformat(), "map": m})
    return m


def parse_form4(xml: str) -> list[dict]:
    """Transações em ações (não derivados) de um formulário 4: código, quantidade, preço, compra/venda e quem."""
    who = (re.search(r"<rptOwnerName>([^<]+)", xml) or [None, ""])[1].strip()
    title = (re.search(r"<officerTitle>([^<]+)", xml) or [None, ""])[1].strip()
    director = bool(re.search(r"<isDirector>\s*(1|true)\s*<", xml, re.I))
    out = []
    for blk in re.findall(r"<nonDerivativeTransaction>(.*?)</nonDerivativeTransaction>", xml, re.S):
        code = (re.search(r"<transactionCode>(\w)</transactionCode>", blk) or [None, ""])[1]
        sh = re.search(r"<transactionShares>\s*<value>([\d.]+)", blk)
        px = re.search(r"<transactionPricePerShare>\s*<value>([\d.]+)", blk)
        ad = (re.search(r"<transactionAcquiredDisposedCode>\s*<value>(\w)", blk) or [None, ""])[1]
        if not sh:
            continue
        q, p = float(sh.group(1)), float(px.group(1)) if px else 0.0
        out.append({"code": code, "shares": q, "price": p, "value": q * p, "ad": ad, "who": who,
                    "role": title or ("Administrador" if director else "")})
    return out


def summarise(txs: list[tuple[str, dict]]) -> dict:
    """txs: (data, transação). Só contam compras em bolsa (P) e vendas em bolsa (S)."""
    buys = [t for _, t in txs if t["code"] == "P" and t["ad"] == "A"]
    sells = [t for _, t in txs if t["code"] == "S" and t["ad"] == "D"]
    last_buy = max((d for d, t in txs if t["code"] == "P"), default=None)
    recent = sorted([(d, t) for d, t in txs if t["code"] in ("P", "S")], key=lambda x: x[0], reverse=True)[:12]
    return {"available": True, "days": DAYS,
            "list": [{"date": d, "who": t["who"], "role": t["role"], "code": t["code"], "shares": t["shares"], "price": t["price"],
                      "value": round(t["value"])} for d, t in recent],
            "other": sum(1 for _, t in txs if t["code"] not in ("P", "S")),
            "buyers": len({t["who"] for t in buys}), "buy_value": round(sum(t["value"] for t in buys)),
            "sellers": len({t["who"] for t in sells}), "sell_value": round(sum(t["value"] for t in sells)),
            "last_buy": last_buy, "top_buyer": max(buys, key=lambda t: t["value"])["who"] if buys else None,
            "top_buyer_role": max(buys, key=lambda t: t["value"])["role"] if buys else None}


async def get(symbol: str) -> dict:
    symbol = symbol.upper()
    if "." in symbol or "-" in symbol:
        return {"available": False}
    key = f"ins:{symbol}"
    with session_scope() as s:
        cached = get_state(s, key)
    if cached.get("at", "") > (_now() - timedelta(hours=24)).isoformat():
        return cached.get("data") or {"available": False}
    data: dict = {"available": False}
    try:
        async with _SEM, httpx.AsyncClient(timeout=20, headers={"User-Agent": UA}, follow_redirects=True) as c:
            cik = (await _ciks(c)).get(symbol)
            if cik:
                r = await c.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
                r.raise_for_status()
                rec = r.json()["filings"]["recent"]
                since = (date.today() - timedelta(days=DAYS)).isoformat()
                f4 = [(rec["filingDate"][i], rec["accessionNumber"][i], rec["primaryDocument"][i])
                      for i in range(len(rec["form"])) if rec["form"][i] == "4" and rec["filingDate"][i] >= since][:MAX_FILINGS]
                txs: list[tuple[str, dict]] = []
                for d, acc, doc in f4:
                    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc.split('/')[-1]}"
                    x = await c.get(url)
                    if x.status_code == 200:
                        txs += [(d, t) for t in parse_form4(x.text)]
                    await asyncio.sleep(0.15)
                data = summarise(txs) | {"filings": len(f4)}
        record_status("sec", True)
    except Exception as e:  # noqa: BLE001
        log.info("SEC %s: %s", symbol, e)
        record_status("sec", False, str(e))
        return {"available": False}
    with session_scope() as s:
        set_state(s, key, {"at": _now().isoformat(), "data": data})
    return data
