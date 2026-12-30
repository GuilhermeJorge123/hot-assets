"""Valor e potencial de cada ativo: dados da empresa e dos analistas (ações) ou da rede (criptomoedas).

Ações: Yahoo Finance (sem chave) e, como complemento, Finnhub (com a chave opcional).
Criptomoedas: CoinGecko (sem chave).
Guardado 24 horas em AppState["fund:<SÍMBOLO>"]; se a fonte falhar usa-se a última versão guardada.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from ..db import session_scope
from ..models import utcnow
from . import registry
from .prices import get_state, set_state

log = logging.getLogger(__name__)
TTL = timedelta(hours=24)


def _raw(x):
    return x.get("raw") if isinstance(x, dict) else x


def _pct(x):
    v = _raw(x)
    return None if v is None else round(float(v) * 100, 2)


def parse_yahoo(r: dict) -> dict:
    fd, ks, sd = r.get("financialData") or {}, r.get("defaultKeyStatistics") or {}, r.get("summaryDetail") or {}
    ap, pr = r.get("assetProfile") or {}, r.get("price") or {}
    out = {
        "name": pr.get("longName") or pr.get("shortName"), "sector": ap.get("sector"), "industry": ap.get("industry"),
        "employees": ap.get("fullTimeEmployees"), "country": ap.get("country"), "market_cap": _raw(pr.get("marketCap")) or _raw(sd.get("marketCap")),
        "currency": fd.get("financialCurrency") or pr.get("currency"), "quote_currency": pr.get("currency"),
        "dividend_yield": _pct(sd.get("dividendYield")), "payout": _pct(sd.get("payoutRatio")), "pb_ratio": _raw(ks.get("priceToBook")),
        "beta": _raw(sd.get("beta")), "ceo": next((o.get("name") for o in (ap.get("companyOfficers") or []) if "CEO" in (o.get("title") or "")), None),
        "exchange": pr.get("exchangeName"),
        "revenue": _raw(fd.get("totalRevenue")), "revenue_growth": _pct(fd.get("revenueGrowth")),
        "earnings_growth": _pct(fd.get("earningsGrowth")), "profit_margin": _pct(fd.get("profitMargins")),
        "operating_margin": _pct(fd.get("operatingMargins")), "gross_margin": _pct(fd.get("grossMargins")),
        "roe": _pct(fd.get("returnOnEquity")), "current_ratio": _raw(fd.get("currentRatio")),
        "debt_to_equity": (_raw(fd.get("debtToEquity")) / 100) if _raw(fd.get("debtToEquity")) is not None else None,
        "free_cashflow": _raw(fd.get("freeCashflow")), "total_cash": _raw(fd.get("totalCash")), "total_debt": _raw(fd.get("totalDebt")),
        "trailing_pe": _raw(sd.get("trailingPE")), "forward_pe": _raw(ks.get("forwardPE")) or _raw(sd.get("forwardPE")),
        "peg": _raw(ks.get("pegRatio")), "ps": _raw(sd.get("priceToSalesTrailing12Months")),
        "price": _raw(fd.get("currentPrice")), "target_mean": _raw(fd.get("targetMeanPrice")),
        "target_high": _raw(fd.get("targetHighPrice")), "target_low": _raw(fd.get("targetLowPrice")),
        "n_analysts": _raw(fd.get("numberOfAnalystOpinions")), "rec_mean": _raw(fd.get("recommendationMean")),
    }
    for t in (r.get("earningsTrend") or {}).get("trend") or []:
        if t.get("period") == "+1y":
            out["eps_growth_next_year"] = _pct(t.get("growth"))
            out["revenue_growth_next_year"] = _pct((t.get("revenueEstimate") or {}).get("growth"))
        if t.get("period") == "0y":
            out["eps_growth_this_year"] = _pct(t.get("growth"))
    # previsões: revisões das estimativas de lucro, surpresas nos resultados, recomendações recentes, administradores
    for t in (r.get("earningsTrend") or {}).get("trend") or []:
        et = t.get("epsTrend") or {}
        cur_, d30, d90 = _raw(et.get("current")), _raw(et.get("30daysAgo")), _raw(et.get("90daysAgo"))
        if t.get("period") in ("0y", "+1y") and cur_ and d30 and d90:
            out[f"eps_rev30_{t['period']}"] = round((cur_ / d30 - 1) * 100, 2) if d30 > 0 else None
            out[f"eps_rev90_{t['period']}"] = round((cur_ / d90 - 1) * 100, 2) if d90 > 0 else None
    hist = (r.get("earningsHistory") or {}).get("history") or []
    sur = [_raw(h.get("surprisePercent")) for h in hist if _raw(h.get("surprisePercent")) is not None]
    if sur:
        out["surprises"] = [round(x * 100, 1) for x in sur[-4:]]
    out["eps_hist"] = [{"quarter": (h.get("quarter") or {}).get("fmt"), "actual": _raw(h.get("epsActual")), "estimate": _raw(h.get("epsEstimate")),
                        "surprise": round(_raw(h.get("surprisePercent")) * 100, 1) if _raw(h.get("surprisePercent")) is not None else None}
                       for h in hist[-8:] if _raw(h.get("epsActual")) is not None]
    ud = (r.get("upgradeDowngradeHistory") or {}).get("history") or []
    if ud:
        import time

        cut = time.time() - 90 * 86400
        recent = [u for u in ud if (u.get("epochGradeDate") or 0) >= cut]
        out["upgrades_90d"] = sum(1 for u in recent if u.get("action") == "up")
        out["downgrades_90d"] = sum(1 for u in recent if u.get("action") == "down")
        out["initiations_90d"] = sum(1 for u in recent if u.get("action") == "init")
        out["last_changes"] = [{"firm": u.get("firm"), "action": u.get("action"), "to": u.get("toGrade"), "at": u.get("epochGradeDate")}
                               for u in recent if u.get("action") in ("up", "down")][:4]
        # histórico de 2 anos: serve para medir quais as casas de análise que mais acertam (experts.py)
        cut2 = time.time() - 730 * 86400
        out["ratings"] = [{"firm": u.get("firm"), "action": u.get("action"), "to": u.get("toGrade"), "from": u.get("fromGrade"),
                           "at": u.get("epochGradeDate")} for u in ud if (u.get("epochGradeDate") or 0) >= cut2][:120]
    ed = ((r.get("calendarEvents") or {}).get("earnings") or {}).get("earningsDate") or []
    if ed:
        out["next_earnings"] = _raw(ed[0])
    ns = r.get("netSharePurchaseActivity") or {}
    if ns:
        out["insider_buys"], out["insider_sells"] = _raw(ns.get("buyInfoCount")), _raw(ns.get("sellInfoCount"))
        out["insider_net_pct"] = _pct(ns.get("netPercentInsiderShares"))
    out["ev_ebitda"] = _raw(ks.get("enterpriseToEbitda"))
    out["pb"] = _raw(ks.get("priceToBook"))
    if out.get("free_cashflow") and out.get("market_cap"):
        out["fcf_yield"] = round(out["free_cashflow"] / out["market_cap"] * 100, 2)
    rt = ((r.get("recommendationTrend") or {}).get("trend") or [])
    if rt:
        t0 = rt[0]
        out["rec_counts"] = {k: t0.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
    return out


def merge_finnhub(out: dict, m: dict, rec: dict | None) -> dict:
    """Completa os campos em falta com o Finnhub (as percentagens do Finnhub já vêm em %)."""
    fill = {
        "revenue_growth": m.get("revenueGrowthTTMYoy"), "earnings_growth": m.get("epsGrowthTTMYoy"),
        "profit_margin": m.get("netProfitMarginTTM"), "operating_margin": m.get("operatingMarginTTM"),
        "gross_margin": m.get("grossMarginTTM"), "roe": m.get("roeTTM"), "current_ratio": m.get("currentRatioQuarterly"),
        "debt_to_equity": m.get("totalDebt/totalEquityQuarterly"), "trailing_pe": m.get("peTTM"), "ps": m.get("psTTM"),
        "peg": m.get("pegTTM"), "market_cap": (m["marketCapitalization"] * 1e6) if m.get("marketCapitalization") else None,
    }
    for k, v in fill.items():
        if out.get(k) is None and v is not None:
            out[k] = v
    if rec and not out.get("rec_counts"):
        out["rec_counts"] = {k: rec.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
    return out


def parse_coingecko(d: dict) -> dict:
    md = d.get("market_data") or {}
    dev = d.get("developer_data") or {}
    return {
        "name": d.get("name"), "rank": d.get("market_cap_rank"), "categories": (d.get("categories") or [])[:4],
        "market_cap": (md.get("market_cap") or {}).get("eur"), "fdv": (md.get("fully_diluted_valuation") or {}).get("eur"),
        "volume": (md.get("total_volume") or {}).get("eur"), "circulating": md.get("circulating_supply"),
        "total_supply": md.get("total_supply"), "max_supply": md.get("max_supply"),
        "commits_4w": dev.get("commit_count_4_weeks"), "sentiment_up": d.get("sentiment_votes_up_percentage"),
        "genesis": d.get("genesis_date"), "contributors": dev.get("pull_request_contributors"), "stars": dev.get("stars"),
        "ath": (md.get("ath") or {}).get("eur"), "ath_change": (md.get("ath_change_percentage") or {}).get("eur"),
        "ath_date": ((md.get("ath_date") or {}).get("eur") or "")[:10] or None,
    }


async def fetch(symbol: str, asset_type: str) -> dict | None:
    if asset_type == "crypto":
        d = await registry.coingecko().coin(symbol)
        return {"kind": "crypto", **parse_coingecko(d)} if d else None
    out: dict = {}
    src = []
    try:
        r = await registry.yahoo_fund().summary(symbol)
        if r:
            out = parse_yahoo(r)
            src.append("Yahoo Finance")
    except Exception as e:  # noqa: BLE001 — nunca deixa a análise falhar por falta destes dados
        log.info("dados da empresa %s (Yahoo): %s", symbol, e)
    fh = registry.finnhub()
    if fh.configured:
        try:
            out = merge_finnhub(out, await fh.metrics(symbol), await fh.recommendations(symbol))
            src.append("Finnhub")
            if not out.get("sector") or not out.get("name"):  # sem Yahoo: perfil da empresa pelo Finnhub
                pf = await fh.profile(symbol)
                if pf:
                    out["name"] = out.get("name") or pf["name"]
                    out["sector"] = out.get("sector") or pf.get("industry") or None
                    out["country"] = out.get("country") or pf.get("country") or None
                    out["quote_currency"] = out.get("quote_currency") or pf.get("currency")
                    out["currency"] = out.get("currency") or pf.get("currency")
                    out["exchange"] = out.get("exchange") or pf.get("exchange")
            if not out.get("eps_hist"):
                ern = await fh.earnings(symbol)
                out["eps_hist"] = [{"quarter": e.get("period"), "actual": e.get("actual"), "estimate": e.get("estimate"),
                                    "surprise": round(e["surprisePercent"], 1) if e.get("surprisePercent") is not None else None}
                                   for e in sorted(ern, key=lambda x: x.get("period") or "")[-8:] if e.get("actual") is not None]
        except Exception as e:  # noqa: BLE001
            log.info("dados da empresa %s (Finnhub): %s", symbol, e)
    if not src:
        return None
    return {"kind": "stock", "sources": src, **out}


async def get(symbol: str, asset_type: str) -> dict | None:
    """Dados guardados (até 24 h) ou acabados de obter. Nunca falha: devolve None se não houver nada."""
    key = f"fund:{symbol}"
    with session_scope() as s:
        cached = get_state(s, key)
    if cached and utcnow() - datetime.fromisoformat(cached["at"]) < TTL:
        return cached
    try:
        fresh = await fetch(symbol, asset_type)
    except Exception as e:  # noqa: BLE001
        log.info("fundamentos %s: %s", symbol, e)
        fresh = None
    if fresh:
        fresh["at"] = utcnow().isoformat()
        with session_scope() as s:
            set_state(s, key, fresh)
        return fresh
    return cached
