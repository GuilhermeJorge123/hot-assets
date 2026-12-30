"""Radar de oportunidades (todas as ações que a app segue, com qualidade, valuation e leitura) e Raio-X de uma ação."""
from __future__ import annotations

import math
import re

import time
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AppState, Asset, Quote
from . import financials, quality as Q
from .pipeline import current_signals, market_verdict
from .prices import daily_closes, get_state
from .profiles import COUNTRY, sector_pt
from .textfix import nice_name

_CACHE: tuple[float, list] = (0.0, [])
CAT_PT = {"Smart Contract Platform": "Plataforma de contratos inteligentes", "Layer 1 (L1)": "Rede principal (L1)", "Layer 2 (L2)": "Rede de 2.ª camada (L2)",
          "Meme": "Memecoin", "Decentralized Finance (DeFi)": "Finanças descentralizadas", "Oracle": "Oráculo de dados", "Payment Solutions": "Pagamentos",
          "Stablecoins": "Stablecoin", "Real World Assets (RWA)": "Ativos reais tokenizados", "Artificial Intelligence (AI)": "Inteligência artificial",
          "Storage": "Armazenamento", "Exchange-based Tokens": "Moeda de corretora", "Interoperability": "Ligação entre redes", "Gaming (GameFi)": "Jogos"}


def _funds(s: Session) -> dict[str, dict]:
    return {k[5:]: v for k, v in s.execute(select(AppState.key, AppState.value).where(AppState.key.like("fund:%"))).all() if v}


def _pct_rank(values: list[float], x: float | None, included: bool = True) -> float | None:
    """Percentagem das OUTRAS empresas com nota abaixo (90 = melhor que 90%). Nunca 100%: ninguém é melhor do que si próprio,
    e arredonda para baixo (199 de 200 = 99%, não 100%)."""
    if x is None or not values:
        return None
    others = len(values) - (1 if included else 0)
    if others <= 0:
        return None
    return min(99, int(sum(1 for v in values if v < x) / others * 100))


def _top(values: list[float], x: float | None) -> int | None:
    """Lugar em percentagem a contar do topo (1 = está no 1% melhor). Empates contam a favor."""
    if x is None or not values:
        return None
    rank = 1 + sum(1 for v in values if v > x)
    return max(1, math.ceil(rank / len(values) * 100))


def now_view(sg) -> dict | None:
    """O momento (o mesmo que o Hoje e a ficha dizem): é altura de comprar? E se não, o que falta."""
    if sg is None:
        return None
    from . import simple

    v = simple.verdict(sg)
    miss = simple.missing(sg, simple.checklist(sg)) if v["action"] != "BUY" else []
    if (sg.components or {}).get("guard") == "earnings" and v["action"] != "BUY":
        miss.insert(0, "passarem os resultados trimestrais, que saem daqui a poucos dias")
    return {"action": v["action"], "title": v["title"], "why": miss[0] if miss else None}


def build(s: Session, max_age_s: int = 900) -> list[dict]:
    global _CACHE
    if time.time() - _CACHE[0] < max_age_s and _CACHE[1]:
        return _CACHE[1]
    funds = _funds(s)
    spe = Q.sector_pe_map(funds)
    peers = Q.peer_map(funds)
    stocks = {a.symbol: a for a in s.scalars(select(Asset).where(Asset.asset_type == "stock")).all() if "." not in a.symbol and "-" not in a.symbol}
    sigs = {sg.symbol: sg for sg in current_signals(s)}
    views = {k: market_verdict(sg) for k, sg in sigs.items()}
    out = []
    for sym, a in stocks.items():
        f = funds.get(sym)
        if not f:
            continue
        fin = financials.cached(s, sym)
        qt = s.get(Quote, a.id)
        price = qt.price if qt else f.get("price")
        qd, vd = Q.quality(f, fin, peers.get(f.get("sector"))), Q.valuation(f, fin, price, spe.get(f.get("sector")) or spe.get("Outros"))
        if qd["score"] is None and vd["score"] is None:
            continue
        v = views.get(sym) or {}
        out.append({"symbol": sym, "kind": "stock", "name": nice_name(a.name if a.name and a.name != sym else (f.get("name") or sym)), "sector": sector_pt(f.get("sector")) or "Outros", "industry": f.get("industry"),
                    "country": f.get("country"), "market_cap": f.get("market_cap"), "price": price, "currency": f.get("quote_currency") or a.currency,
                    "quality": qd["score"], "quality_label": qd["label"], "valuation": vd["score"], "valuation_label": vd["label"],
                    "reading": Q.reading(qd["score"], vd["score"]), "tags": Q.tags(f, qd, vd), "style": Q.style(qd, vd),
                    "pe": vd.get("pe"), "margin_of_safety": vd.get("margin_of_safety"), "has_financials": bool(fin), "valuation_basis": vd.get("basis"),
                    "signal": v.get("signal"), "strength": v.get("strength"), "now": now_view(sigs.get(sym))})
    # criptomoedas: solidez da rede e preço face ao próprio histórico
    start = date.today() - timedelta(days=420)
    for a in s.scalars(select(Asset).where(Asset.asset_type == "crypto", Asset.is_demo.is_(False))).all():
        f = funds.get(a.symbol)
        if not f or f.get("kind") != "crypto":
            continue
        closes = [c for _, c, _ in daily_closes(s, a.id, start)]
        qt = s.get(Quote, a.id)
        price = qt.price if qt else (closes[-1] if closes else None)
        qd, vd = Q.crypto_quality(f), Q.crypto_valuation(f, closes, price)
        if qd["score"] is None and vd["score"] is None:
            continue
        v = views.get(a.symbol) or {}
        out.append({"symbol": a.symbol, "kind": "crypto", "name": a.name or f.get("name") or a.symbol, "sector": "Cripto", "industry": None,
                    "country": None, "market_cap": f.get("market_cap"), "price": price, "currency": a.currency or "USD",
                    "quality": qd["score"], "quality_label": qd["label"], "valuation": vd["score"], "valuation_label": vd["label"],
                    "reading": Q.crypto_reading(qd["score"], vd["score"]), "tags": Q.crypto_tags(f, qd, vd), "style": "crypto",
                    "pe": None, "margin_of_safety": None, "has_financials": True, "valuation_basis": vd.get("basis"),
                    "signal": v.get("signal"), "strength": v.get("strength"), "now": now_view(sigs.get(a.symbol))})
    # a mesma empresa com duas classes de ações (GOOG/GOOGL): fica só uma
    seen, dedup = set(), []
    for x in sorted(out, key=lambda x: -(x.get("market_cap") or 0)):
        key = (x["kind"], x["name"].lower())
        if key not in seen:
            seen.add(key)
            dedup.append(x)
    out = dedup
    for kind in ("stock", "crypto"):  # posição face às do mesmo tipo
        same = [x for x in out if x["kind"] == kind]
        qs = [x["quality"] for x in same if x["quality"] is not None]
        vs = [x["valuation"] for x in same if x["valuation"] is not None]
        for x in same:
            x["quality_pct"], x["valuation_pct"] = _pct_rank(qs, x["quality"]), _pct_rank(vs, x["valuation"])
            x["quality_top"], x["valuation_top"] = _top(qs, x["quality"]), _top(vs, x["valuation"])
            x["quality_rank"] = [1 + sum(1 for v in qs if v > x["quality"]), len(qs)] if x["quality"] is not None else None
            x["valuation_rank"] = [1 + sum(1 for v in vs if v > x["valuation"]), len(vs)] if x["valuation"] is not None else None
            x["combined"] = round(((x["quality"] or 0) * 0.55 + (x["valuation"] or 0) * 0.45), 1)
    out.sort(key=lambda x: -x["combined"])
    _CACHE = (time.time(), out)
    return out


async def xray(s: Session, symbol: str) -> dict:
    from . import companyinfo, earnings, eulistings, fundamentals, quarterly

    sym = eulistings.parent_of(s, symbol) or symbol
    a = s.scalar(select(Asset).where(Asset.symbol == sym))
    if a and a.asset_type == "crypto":
        return _xray_crypto(s, a)
    if a and a.asset_type != "stock":
        return {"available": False, "reason": "O Raio-X existe para ações e criptomoedas."}
    followed = a is not None
    if not followed and not re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", sym):
        return {"available": False, "reason": "Escreve o símbolo de uma ação americana (ex.: AAPL, MSFT, BRK.B)."}
    sym = sym.replace(".", "-") if not followed else sym
    f = (get_state(s, f"fund:{sym}") if followed else None) or await fundamentals.get(sym, "stock") or {}
    fin = await financials.get(sym)
    ident = None
    if not followed:
        from .brands import fetch_identity

        ident = await fetch_identity(sym)
        if not ident and not (fin and (fin.get("annual") or {}).get("dates")):
            return {"available": False, "reason": f"Não encontrei a ação {sym}. Confirma o símbolo (ex.: AAPL, MSFT, NVDA)."}
    qt = s.get(Quote, a.id) if a else None
    price = qt.price if qt else (f.get("price") or ((ident or {}).get("price")) or (((fin or {}).get("monthly") or [[None, None]])[-1][1]))
    _fs = _funds(s)
    spe = Q.sector_pe_map(_fs)
    peers = Q.peer_map(_fs)
    ref_pe = spe.get(f.get("sector")) or spe.get("Outros")
    qd, vd = Q.quality(f, fin, peers.get(f.get("sector"))), Q.valuation(f, fin, price, ref_pe)
    start = date.today() - timedelta(days=420)
    bench = s.scalar(select(Asset).where(Asset.symbol == get_settings().benchmark_symbol))
    closes = [c for _, c, _ in daily_closes(s, a.id, start)] if a else []
    bcl = [c for _, c, _ in daily_closes(s, bench.id, start)] if bench else []
    rows = build(s)
    me = next((x for x in rows if x["symbol"] == sym), None)
    if me is None:  # ação fora do radar: posição face às do radar
        qv = [x["quality"] for x in rows if x["kind"] == "stock" and x["quality"] is not None]
        vv = [x["valuation"] for x in rows if x["kind"] == "stock" and x["valuation"] is not None]
        me = {"quality_pct": _pct_rank(qv, qd["score"], included=False), "valuation_pct": _pct_rank(vv, vd["score"], included=False),
              "quality_top": _top(qv + ([qd["score"]] if qd["score"] is not None else []), qd["score"]),
              "valuation_top": _top(vv + ([vd["score"]] if vd["score"] is not None else []), vd["score"]), "now": None}
    spy_m = ((await financials.get("SPY")) or {}).get("monthly")
    mom = (Q.momentum(closes, bcl) + [m for m in [Q.momentum_3y((fin or {}).get("monthly"), spy_m)] if m]) if closes else Q.momentum_monthly((fin or {}).get("monthly"), spy_m)
    ins = (get_state(s, f"ins:{sym}") or {}).get("data") or {}
    an = (fin or {}).get("annual") or {}
    qq = (fin or {}).get("quarterly") or {}
    margins = []
    for i, d in enumerate(an.get("dates") or []):
        r = (an.get("TotalRevenue") or [None])[i]
        if r:
            g, n = (an.get("GrossProfit") or [None])[i], (an.get("NetIncome") or [None])[i]
            margins.append({"year": d[:4], "gross": round(g / r * 100, 1) if g else None, "net": round(n / r * 100, 1) if n is not None else None})
    return {
        "available": True, "symbol": sym, "followed": followed,
        "name": nice_name(a.name if a and a.name and a.name != sym else ((ident or {}).get("official") or f.get("name") or sym)),
        "profile": {**{k: f.get(k) for k in ("industry", "exchange", "market_cap", "employees", "ceo")},
                    "sector": sector_pt(f.get("sector")), "country": COUNTRY.get(f.get("country") or "", f.get("country"))},
        "price": price, "currency": f.get("quote_currency") or (a.currency if a else (ident or {}).get("currency") or "USD"), "fin_currency": f.get("currency"),
        "quality": qd, "valuation": vd, "reading": Q.reading(qd["score"], vd["score"]), "tags": Q.tags(f, qd, vd),
        "quality_pct": me and me.get("quality_pct"), "valuation_pct": me and me.get("valuation_pct"),
        "quality_top": me and me.get("quality_top"), "valuation_top": me and me.get("valuation_top"),
        "quality_rank": me and me.get("quality_rank"), "valuation_rank": me and me.get("valuation_rank"), "universe": len(rows),
        "momentum": mom,
        "analysts": {"counts": f.get("rec_counts"), "n": f.get("n_analysts"), "mean": f.get("rec_mean"), "target_mean": f.get("target_mean"),
                     "target_high": f.get("target_high"), "target_low": f.get("target_low"),
                     "upside": round((f["target_mean"] / price - 1) * 100, 1) if f.get("target_mean") and price else None},
        "insiders": {"available": bool(ins.get("available")), "buyers": ins.get("buyers"), "sellers": ins.get("sellers"),
                     "buy_value": ins.get("buy_value"), "sell_value": ins.get("sell_value"), "other": ins.get("other"), "list": ins.get("list") or []},
        "eps": f.get("eps_hist") or [],
        "annual": {"years": [d[:4] for d in an.get("dates") or []], "revenue": an.get("TotalRevenue"), "net_income": an.get("NetIncome"),
                   "fcf": an.get("FreeCashFlow"), "eps": an.get("DilutedEPS"), "margins": margins},
        "quarterly": {"dates": qq.get("dates"), "revenue": qq.get("TotalRevenue"), "net_income": qq.get("NetIncome"), "eps": qq.get("DilutedEPS")},
        "ratios": {"P/E": vd.get("pe"), "P/E futuro": f.get("forward_pe"), "P/vendas": f.get("ps"), "P/valor contabilístico": f.get("pb_ratio") or f.get("pb"),
                   "EV/EBITDA": f.get("ev_ebitda"), "Rendimento FCF": f.get("fcf_yield"), "Dividendo": f.get("dividend_yield"),
                   "Payout": f.get("payout"), "ROE": f.get("roe"), "Margem operacional": f.get("operating_margin"), "Beta": f.get("beta")},
        "sector_pe": ref_pe, "sector_pe_is_market": not spe.get(f.get("sector")),
        "now": me.get("now") if me else None,
        "quarter": quarterly.report(nice_name(a.name if a and a.name and a.name != sym else ((ident or {}).get("official") or f.get("name") or sym)), f, fin, earnings.last_report(s, sym)),
        "next_earnings": earnings.next_report(s, sym),
        "about": await companyinfo.get(sym, nice_name(a.name if a and a.name and a.name != sym else ((ident or {}).get("official") or f.get("name") or sym)), f),
    }


def _xray_crypto(s: Session, a: Asset) -> dict:
    f = get_state(s, f"fund:{a.symbol}") or {}
    if f.get("kind") != "crypto":
        return {"available": False, "reason": "Ainda não há dados da rede desta criptomoeda (chegam na próxima atualização)."}
    start = date.today() - timedelta(days=420)
    closes = [c for _, c, _ in daily_closes(s, a.id, start)]
    btc = s.scalar(select(Asset).where(Asset.symbol == "BTC"))
    bcl = [c for _, c, _ in daily_closes(s, btc.id, start)] if btc and btc.id != a.id else []
    qt = s.get(Quote, a.id)
    price = qt.price if qt else (closes[-1] if closes else None)
    qd, vd = Q.crypto_quality(f), Q.crypto_valuation(f, closes, price)
    rows = [x for x in build(s) if x["kind"] == "crypto"]
    me = next((x for x in rows if x["symbol"] == a.symbol), None)
    cats = [CAT_PT[c] for c in (f.get("categories") or []) if c in CAT_PT][:2]
    return {
        "available": True, "kind": "crypto", "symbol": a.symbol, "name": a.name,
        "profile": {"sector": " · ".join([f"N.º {f['rank']} em valor" if f.get("rank") else "Criptomoeda", *cats]), "country": None, "market_cap": f.get("market_cap"), "rank": f.get("rank")},
        "price": price, "currency": a.currency or "USD", "fin_currency": "EUR",
        "quality": qd, "valuation": vd, "reading": Q.crypto_reading(qd["score"], vd["score"]), "tags": Q.crypto_tags(f, qd, vd),
        "quality_pct": me and me.get("quality_pct"), "valuation_pct": me and me.get("valuation_pct"),
        "quality_top": me and me.get("quality_top"), "valuation_top": me and me.get("valuation_top"),
        "quality_rank": me and me.get("quality_rank"), "valuation_rank": me and me.get("valuation_rank"), "universe": len(rows),
        "momentum": Q.momentum(closes, bcl) if bcl else Q.momentum(closes, []), "bench_name": "Bitcoin" if bcl else None,
        "analysts": {}, "insiders": {"available": False}, "eps": [], "annual": {"years": []}, "quarterly": {},
        "ratios": {"Posição no ranking": f.get("rank"), "Moedas em circulação": f.get("circulating"), "Máximo de moedas": f.get("max_supply"),
                   "Máximo histórico (€)": f.get("ath")},
        "now": now_view(next((sg for sg in current_signals(s) if sg.symbol == a.symbol), None)),
    }


# ---------- a nota do momento (a mesma da ficha e do Hoje) e o veredicto único ----------
_MOMENT: dict[str, tuple] = {}


def moments(s: Session, horizon: str = "medium", max_age_s: int = 900) -> dict:
    """Nota de compra (0-100) de cada ativo para o prazo escolhido: exatamente a que aparece na ficha."""
    from . import buyscore

    stamp = (get_state(s, "last_analysis") or {}).get("at")  # nova análise -> notas novas logo
    hit = _MOMENT.get(horizon)
    if hit and time.time() - hit[0] < max_age_s and hit[2] == stamp:
        return hit[1]
    out = {}
    for sg in current_signals(s):
        try:
            b = buyscore.compute(s, sg, horizon=horizon)
            out[sg.symbol] = {"score": b["moment"], "label": b["moment_label"], "final": b["score"], "final_label": b["label"]}
        except Exception:  # noqa: BLE001
            continue
    _MOMENT[horizon] = (time.time(), out, stamp)
    return out


def verdict(x: dict, horizon: str = "medium", hot: dict | None = None) -> dict:
    """A nota Hot Assets e a frase que a explica. A palavra (Comprar, Esperar…) vem da nota: nunca se contradizem."""
    from .buyscore import blend, label

    crypto = x.get("kind") == "crypto"
    q, v = x.get("quality"), x.get("valuation")
    now = x.get("now") or {}
    mo = x.get("moment") or {}
    is_buy = now.get("action") in ("BUY", "WAIT")  # WAIT = sinal de compra fraco
    score = mo.get("final")
    if score is None:  # sem análise diária: só a empresa, nunca acima de "Esperar"
        score = blend(40.0, q, v, horizon, False) if (q is not None or v is not None) else None
    word = label(score) if score is not None else "Sem nota"
    if q is None:
        what = "Rede" if crypto else "Empresa"
    elif q >= 80:
        what = "Rede muito sólida" if crypto else "Excelente empresa"
    elif q >= 65:
        what = "Rede sólida" if crypto else "Boa empresa"
    elif q >= 45:
        what = "Rede razoável" if crypto else "Empresa razoável"
    else:
        what = "Rede com pontos fracos" if crypto else "Empresa com pontos fracos"
    price = "" if v is None else " a bom preço" if v >= 60 else " a preço justo" if v >= 45 else " e cara"
    company_txt = f"{what}{price}." if q is not None else (f"Preço{price}." if price else "Nota da empresa ainda a ser calculada.")
    if q is None and crypto:
        company_txt = company_txt.replace("da empresa", "da rede")
    m = mo.get("score") or 0
    if word == "Comprar":
        moment_txt, tone = "Boa altura para comprar.", "buy"
    elif word == "Comprar aos poucos":
        moment_txt = "Boa altura, mas o momento ainda não é o ideal." if m < 60 else (
            "Boa altura, mas a " + ("rede" if crypto else "empresa") + (" tem pontos fracos." if (q or 0) < 45 else " é só razoável.")
            if (q or 0) < 65 else "Boa altura, mas o preço já não é barato.")
        tone = "buy"
    elif word == "Esperar":
        moment_txt, tone = "Ainda não é altura de comprar.", "watch"
    elif word == "Não comprar":
        moment_txt, tone = ("Não é altura de comprar." if not is_buy else "O sinal de compra é fraco."), "sell"
    else:
        moment_txt, tone = "Aparece no próximo ciclo de análise.", "neutral"
    why = now.get("why") if word in ("Esperar", "Não comprar", "Comprar aos poucos") else None
    # a palavra final é a mesma dos Hot Assets: só "Comprar" se estiver lá agora (nunca se contradizem)
    if hot is not None:
        from .decision import decide

        d = decide(None, x["symbol"], horizon, hot) if x["symbol"] in hot else None
        if d and d["state"] == "hot":
            word, tone, moment_txt, why = "Comprar", "buy", f"Hot Asset n.º {d['rank']} agora (nota {d['score']}).", None
            score = d["score"]  # a nota mostrada é a dos Hot Assets: nunca há duas notas diferentes para a mesma compra
        elif d and d["state"] == "held_back":
            word, tone, moment_txt, why = "Esperar", "watch", "Resultados trimestrais antes do fim do prazo.", None
        elif word in ("Comprar", "Comprar aos poucos"):
            word, tone = "Esperar", "watch"
            moment_txt = "Não está nos Hot Assets: falta um ponto de entrada testado."
    return {"label": word, "score": score, "tone": tone, "company": company_txt, "moment": moment_txt, "why": why,
            "title": f"{word}: {company_txt[:1].lower() + company_txt[1:-1]}. {moment_txt}" if score is not None else moment_txt}


def with_moment(s: Session, items: list[dict], horizon: str) -> list[dict]:
    from .decision import hot_index

    ms = moments(s, horizon)
    hot = hot_index(s, horizon)
    from .prices import get_state as _gs

    qsc = dict((_gs(s, "quick_all") or {}).get("scores") or {})
    from . import edge as _edge

    for h in _edge.HORIZONS:  # Hot Asset noutro prazo: mostra essa nota (é a mesma do Top 10)
        if h != horizon:
            for sym_, v_ in hot_index(s, h).items():
                if v_.get("item"):
                    qsc[sym_] = max(qsc.get(sym_) or 0, v_["item"].get("score") or 0)
    out = []
    for x in items:
        y = {**x, "moment": ms.get(x["symbol"])}
        y["verdict"] = verdict(y, horizon, hot)
        if not (x["symbol"] in hot and hot[x["symbol"]].get("item")):
            # uma só nota na app: quem não é Hot Asset fica com a nota da avaliação rápida (abaixo de 35 = não passa)
            y["verdict"]["score"] = qsc.get(x["symbol"])
        if x["symbol"] in hot and hot[x["symbol"]].get("item"):
            o = hot[x["symbol"]]["item"]
            y["hot"] = {"rank": hot[x["symbol"]]["rank"], "score": o.get("score"), "hit": (o.get("proof") or {}).get("hit")}
        out.append(y)
    return out


def company_scores(s: Session) -> dict:
    """{símbolo: (qualidade, preço)} a partir do Radar (em cache); as cotações europeias usam a empresa-mãe."""
    from .eulistings import listing_map

    out = {x["symbol"]: (x["quality"], x["valuation"]) for x in build(s)}
    for us, v in listing_map(s).items():
        if v.get("eu") and us in out:
            out[v["eu"]] = out[us]
    return out
