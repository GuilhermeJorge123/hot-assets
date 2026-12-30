"""Segunda fonte de preço: antes de aconselhar uma compra, o preço tem de bater certo em dois sítios independentes."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from . import cerebro as B
from . import dados as D

log = logging.getLogger(__name__)
MAX_DIF = 0.02  # mais de 2% de diferença entre fontes: não se aconselha


async def _cripto(c: httpx.AsyncClient, s: str) -> tuple[str, float] | None:
    for nome, url, f in (("Coinbase", f"https://api.coinbase.com/v2/prices/{s}-USD/spot", lambda d: d["data"]["amount"]),
                         ("Kraken", f"https://api.kraken.com/0/public/Ticker?pair={s}USD", lambda d: next(iter(d["result"].values()))["c"][0])):
        try:
            r = await c.get(url)
            return nome, float(f(r.json()))
        except Exception:  # noqa: BLE001 — tenta a fonte seguinte
            continue
    return None


async def _acao(c: httpx.AsyncClient, s: str) -> tuple[str, float] | None:
    from ..services import registry

    fh = registry.finnhub()
    if fh.configured:
        try:
            q = await fh.quote(s.replace("-", "."))
            if q:
                return "Finnhub", q["price"]
        except Exception:  # noqa: BLE001
            pass
    try:
        r = await c.get(f"https://api.nasdaq.com/api/quote/{s.replace('-', '.')}/info", params={"assetclass": "etf" if s in D.ETFS else "stocks"}, headers={"Accept": "application/json"}, timeout=5)
        return "Nasdaq", float(r.json()["data"]["primaryData"]["lastSalePrice"].replace("$", "").replace(",", ""))
    except Exception:  # noqa: BLE001
        return None


async def ver(s: str) -> dict:
    async with httpx.AsyncClient(timeout=8, headers=D.UA) as c:
        r = await (_cripto if s in D.CRIPTO else _acao)(c, s)
    p = D.preco(s)
    if not r or not p or D.velho(s):
        return {"ok": None, "em": D.agora(), "at": time.time()}
    dif = r[1] / p - 1
    return {"ok": abs(dif) <= MAX_DIF, "fonte": r[0], "preco": r[1], "dif": dif, "em": D.agora(), "at": time.time()}


async def passo(lista: list[dict]) -> bool:
    """Confere as que estão à frente. Devolve True se alguma decisão pode mudar por causa disto."""
    m = B.CONTEXTO.setdefault("confere", {})
    quem = []
    for cr in (False, True):
        v = [x for x in lista if (x["tipo"] == "crypto") == cr]
        quem += [x["sym"] for i, x in enumerate(v) if x["decisao"] == "comprar" and i < 5 or i == 0 or (m.get(x["sym"]) or {}).get("ok") is False]
    quem = [s for s in quem if time.time() - (m.get(s) or {"at": 0})["at"] > 240][:8]
    if not quem:
        return False
    antes = {s: (m.get(s) or {}).get("ok") for s in quem}
    for s, r in zip(quem, await asyncio.gather(*(ver(s) for s in quem))):
        m[s] = r
        if r["ok"] is False:
            log.warning("v2: preço de %s não bate certo (%s: %s)", s, r["fonte"], r["preco"])
    return any((antes[s] is False) != (m[s]["ok"] is False) for s in quem)
