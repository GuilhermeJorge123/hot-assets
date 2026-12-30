"""Os melhores do mundo, com peso ligeiro na decisão (só ações):

1) Casas de análise que mais acertam: a app mede ela própria o acerto de cada casa (Morgan Stanley, Goldman…)
   em todas as mudanças de recomendação dos últimos 2 anos das ações que segue: depois de subir a recomendação,
   a ação bateu o S&P 500 nos 3 meses seguintes? Só as melhores contam, e o ranking atualiza-se todos os dias.
2) Grandes investidores com resultados comprovados (Buffett, Druckenmiller, Tepper, Klarman, Li Lu…):
   o que compraram ou venderam no último trimestre, pelos relatórios 13F na SEC. Atualiza uma vez por semana;
   os relatórios saem até 45 dias depois do fim de cada trimestre, por isso é informação com algum atraso.

Para as criptomoedas não existe nada equivalente, público e fiável, por isso esta análise não se aplica.
"""
from __future__ import annotations

import asyncio
import logging
import re
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..models import AppState, Asset
from ..providers.base import record_status
from .prices import daily_closes, get_state, set_state

log = logging.getLogger(__name__)
UA = "HotAssetsAI/1.0 hotassets-app@example.com"

BULL = {"buy", "strong buy", "outperform", "overweight", "positive", "market outperform", "sector outperform", "accumulate", "add",
        "top pick", "conviction buy", "long-term buy", "speculative buy"}
BEAR = {"sell", "strong sell", "underperform", "underweight", "reduce", "negative", "market underperform", "sector underperform"}
HOLD_DAYS = 63  # ~3 meses de bolsa
MIN_CALLS = 8
TOP_ACC = 0.58

# investidores com historial longo e público; o CIK é o identificador na SEC
FUNDS = {
    1067983: ("Berkshire Hathaway", "Warren Buffett"),
    1536411: ("Duquesne Family Office", "Stanley Druckenmiller"),
    1656456: ("Appaloosa", "David Tepper"),
    1061768: ("Baupost", "Seth Klarman"),
    1709323: ("Himalaya Capital", "Li Lu"),
    1029160: ("Soros Fund Management", "George Soros"),
    1040273: ("Third Point", "Dan Loeb"),
    1336528: ("Pershing Square", "Bill Ackman"),
    1061165: ("Lone Pine Capital", "Stephen Mandel"),
    1103804: ("Viking Global", "Andreas Halvorsen"),
    1135730: ("Coatue", "Philippe Laffont"),
    1167483: ("Tiger Global", "Chase Coleman"),
}
KIND_PT = {"new": "abriu posição", "add": "reforçou", "cut": "reduziu", "sold": "vendeu tudo"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def grade_view(grade: str | None) -> int:
    g = (grade or "").strip().lower()
    return 1 if g in BULL else -1 if g in BEAR else 0


def call_direction(r: dict) -> int:
    """+1 opinião a favor, −1 contra, 0 neutra/indefinida."""
    if r.get("action") == "up":
        return 1
    if r.get("action") == "down":
        return -1
    if r.get("action") in ("init", "main", "reit"):
        return grade_view(r.get("to"))
    return 0


# ------------------------------------------------------------------ 1) casas de análise
def _fwd(closes: list[tuple[date, float]], d: date) -> float | None:
    days = [c[0] for c in closes]
    i = bisect_left(days, d)
    if i >= len(closes) or i + HOLD_DAYS >= len(closes):
        return None
    p0, p1 = closes[i][1], closes[i + HOLD_DAYS][1]
    return (p1 / p0 - 1) * 100 if p0 else None


def firm_records(s: Session) -> dict:
    """Acerto de cada casa de análise, medido pela própria app nas ações que segue."""
    bench = s.scalar(select(Asset).where(Asset.symbol == get_settings().benchmark_symbol))
    bcl = [(d, c) for d, c, _ in daily_closes(s, bench.id)] if bench else []
    stats: dict[str, dict] = {}
    rows = s.execute(select(AppState.key, AppState.value).where(AppState.key.like("fund:%"))).all()
    syms = {k[5:] for k, _ in rows}
    ids = {a.symbol: a.id for a in s.scalars(select(Asset).where(Asset.symbol.in_(syms), Asset.asset_type == "stock")).all()}
    for key, val in rows:
        sym = key[5:]
        ratings = (val or {}).get("ratings") or []
        if sym not in ids or not ratings:
            continue
        cl = [(d, c) for d, c, _ in daily_closes(s, ids[sym])]
        if len(cl) < HOLD_DAYS + 10:
            continue
        for r in ratings:
            dr = call_direction(r)
            if not dr or not r.get("at") or not r.get("firm"):
                continue
            d = datetime.fromtimestamp(r["at"], tz=timezone.utc).date()
            ret, bret = _fwd(cl, d), _fwd(bcl, d) if bcl else 0.0
            if ret is None or bret is None:
                continue
            ex = ret - bret
            st = stats.setdefault(r["firm"], {"n": 0, "hits": 0, "sum": 0.0})
            st["n"] += 1
            st["hits"] += int(ex * dr > 0)
            st["sum"] += ex * dr
    out = {}
    for firm, st in stats.items():
        acc = (st["hits"] + 10) / (st["n"] + 20)  # encolhido para 50% com poucos casos
        out[firm] = {"n": st["n"], "hits": st["hits"], "rate": round(100 * st["hits"] / st["n"], 1), "avg": round(st["sum"] / st["n"], 2),
                     "score": round(acc, 3), "top": st["n"] >= MIN_CALLS and acc >= TOP_ACC}
    set_state(s, "experts:firms", {"at": _now().isoformat(), "firms": out})
    return out


# ------------------------------------------------------------------ 2) grandes investidores (13F)
async def _figi(c: httpx.AsyncClient, cusips: list[str]) -> dict[str, str]:
    with session_scope() as s:
        cache = dict(get_state(s, "figi:map").get("map") or {})
    todo = [x for x in dict.fromkeys(cusips) if x not in cache]
    for i in range(0, len(todo), 10):  # sem chave: 10 por pedido, 25 pedidos por minuto
        batch = todo[i:i + 10]
        try:
            r = await c.post("https://api.openfigi.com/v3/mapping", json=[{"idType": "ID_CUSIP", "idValue": x, "exchCode": "US"} for x in batch])
            if r.status_code == 429:
                await asyncio.sleep(61)
                r = await c.post("https://api.openfigi.com/v3/mapping", json=[{"idType": "ID_CUSIP", "idValue": x, "exchCode": "US"} for x in batch])
            r.raise_for_status()
            for x, res in zip(batch, r.json()):
                cache[x] = ((res.get("data") or [{}])[0].get("ticker") or "").upper()
        except Exception as e:  # noqa: BLE001
            log.info("OpenFIGI: %s", e)
            break
        await asyncio.sleep(2.6)
    with session_scope() as s:
        set_state(s, "figi:map", {"map": cache})
    return cache


def parse_13f(xml: str) -> dict[str, dict]:
    """{cusip: {name, value, shares}} somando as linhas do mesmo título (só ações, não opções)."""
    out: dict[str, dict] = {}
    for blk in re.findall(r"<(?:\w+:)?infoTable>(.*?)</(?:\w+:)?infoTable>", xml, re.S):
        if re.search(r"<(?:\w+:)?putCall>", blk):
            continue
        g = lambda tag: (re.search(rf"<(?:\w+:)?{tag}>([^<]*)<", blk) or [None, ""])[1].strip()  # noqa: E731
        cus = g("cusip").upper()
        if not cus:
            continue
        d = out.setdefault(cus, {"name": g("nameOfIssuer"), "value": 0.0, "shares": 0.0})
        d["value"] += float(g("value") or 0)
        d["shares"] += float(g("sshPrnamt") or 0)
    return out


def changes(cur: dict[str, dict], prev: dict[str, dict]) -> dict[str, str]:
    """Por cusip: new (nova posição), add (+20% ações), cut (−20%), sold (saiu)."""
    ch = {}
    for k, v in cur.items():
        p = prev.get(k)
        if not p:
            ch[k] = "new"
        elif p["shares"] and v["shares"] / p["shares"] >= 1.2:
            ch[k] = "add"
        elif p["shares"] and v["shares"] / p["shares"] <= 0.8:
            ch[k] = "cut"
    for k in prev:
        if k not in cur:
            ch[k] = "sold"
    return ch


async def refresh_funds(force: bool = False) -> dict:
    with session_scope() as s:
        st = get_state(s, "experts:funds")
    if not force and st.get("at", "") > (_now() - timedelta(days=7)).isoformat():
        return st
    funds, by_ticker = {}, {}
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": UA}, follow_redirects=True) as c:
        for cik, (fund, manager) in FUNDS.items():
            try:
                rec = (await c.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")).raise_for_status().json()["filings"]["recent"]
                f13 = [(rec["filingDate"][i], rec["accessionNumber"][i], rec["reportDate"][i]) for i in range(len(rec["form"])) if rec["form"][i] == "13F-HR"][:2]
                if len(f13) < 2 or f13[0][0] < (date.today() - timedelta(days=200)).isoformat():
                    continue  # sem relatório recente: fica de fora
                tables = []
                for _, acc, _ in f13:
                    a = acc.replace("-", "")
                    idx = (await c.get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{a}/index.json")).raise_for_status().json()
                    xml_name = next(i["name"] for i in idx["directory"]["item"] if i["name"].endswith(".xml") and "primary" not in i["name"].lower())
                    tables.append(parse_13f((await c.get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{a}/{xml_name}")).text))
                    await asyncio.sleep(0.2)
                cur, prev = tables
                total = sum(v["value"] for v in cur.values()) or 1
                ch = changes(cur, prev)
                top = sorted(cur, key=lambda k: -cur[k]["value"])[:15]
                tick = await _figi(c, list(ch) + top)
                funds[fund] = {"manager": manager, "period": f13[0][2], "filed": f13[0][0],
                               "top": [tick.get(k) for k in top if tick.get(k)]}
                for k, kind in ch.items():
                    t = tick.get(k)
                    if not t:
                        continue
                    w = round(cur.get(k, {}).get("value", 0) / total * 100, 2)
                    by_ticker.setdefault(t, []).append({"fund": fund, "manager": manager, "kind": kind, "weight": w, "period": f13[0][2]})
                record_status("sec", True)
            except Exception as e:  # noqa: BLE001
                log.info("13F %s: %s", fund, e)
            await asyncio.sleep(0.3)
    data = {"at": _now().isoformat(), "funds": funds, "by_ticker": by_ticker}
    with session_scope() as s:
        set_state(s, "experts:funds", data)
    return data


# ------------------------------------------------------------------ juntar para um ativo
def lookup(s: Session, symbol: str, fund: dict | None) -> dict:
    """Opiniões recentes das casas de topo (60 dias) e movimentos dos grandes investidores (último trimestre)."""
    firms = (get_state(s, "experts:firms") or {}).get("firms") or {}
    cut = _now().timestamp() - 60 * 86400
    calls = []
    for r in (fund or {}).get("ratings") or []:
        f = firms.get(r.get("firm") or "")
        dr = call_direction(r)
        if f and f["top"] and dr and (r.get("at") or 0) >= cut:
            calls.append({"firm": r["firm"], "dir": dr, "to": r.get("to"), "action": r.get("action"), "at": r["at"],
                          "rate": f["rate"], "n": f["n"], "score": f["score"]})
    calls.sort(key=lambda x: -x["at"])
    seen, uniq = set(), []
    for c in calls:  # uma opinião por casa: a mais recente
        if c["firm"] not in seen:
            seen.add(c["firm"])
            uniq.append(c)
    inv = ((get_state(s, "experts:funds") or {}).get("by_ticker") or {}).get(symbol.upper(), [])
    return {"available": bool(firms) or bool(inv), "calls": uniq[:6], "investors": inv[:6],
            "n_top_firms": sum(1 for f in firms.values() if f["top"])}


def top_firms(s: Session, n: int = 10) -> list[dict]:
    firms = (get_state(s, "experts:firms") or {}).get("firms") or {}
    xs = [{"firm": k, **v} for k, v in firms.items() if v["n"] >= MIN_CALLS]
    return sorted(xs, key=lambda x: -x["score"])[:n]
