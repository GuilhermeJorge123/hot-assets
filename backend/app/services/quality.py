"""Raio-X de uma ação: nota de qualidade do negócio (0–100), nota de valuation (0–100, com DCF), leitura numa frase,
etiquetas e desempenho face ao S&P 500. Tudo calculado com dados públicos (contas na Yahoo Finance, preços).

As fórmulas são simples de propósito e cada parte mostra os números de onde vem, para se perceber a nota.
"""
from __future__ import annotations

import math
from statistics import median

DISCOUNT = 0.09  # taxa de desconto do DCF
TERMINAL = 0.025  # crescimento perpétuo depois de 10 anos


CAP = 97.0  # nada é perfeito: nenhuma nota chega a 100


def scale(x: float | None, lo: float, hi: float) -> float | None:
    """lo -> 3, hi -> 88 (funciona também com lo > hi). Para lá de hi a nota continua a subir, mas cada vez menos (máx. 97);
    abaixo de lo desce suavemente até perto de 0. Assim "muito bom" não vira logo 100 e os extremos não se confundem."""
    if x is None:
        return None
    t = (x - lo) / (hi - lo)
    if t < 0:
        return round(3 * math.exp(t * 3), 1)
    if t <= 1:
        return round(3 + 85 * t, 1)
    return round(88 + (CAP - 88) * (1 - math.exp(-(t - 1) * 2)), 1)


def soft(x: float | None, knee: float = 85.0) -> float | None:
    """Nota final sem chegar a 100: igual até 85, depois aproxima-se de 97 devagar."""
    if x is None:
        return None
    if x <= knee:
        return x
    return round(knee + (CAP - knee) * (1 - math.exp(-(x - knee) / (CAP - knee))), 1)


def _rel(x: float | None, med: float | None, lo: float, hi: float) -> float | None:
    """Nota face aos pares do setor (diferença em pontos percentuais)."""
    if x is None or med is None:
        return None
    return scale(x - med, lo, hi)


def _mix(abs_: float | None, rel: float | None) -> float | None:
    """Metade absoluta, metade face ao setor (uma margem de 3% é boa num supermercado e má num software)."""
    if rel is None:
        return abs_
    if abs_ is None:
        return rel
    return round(abs_ * 0.5 + rel * 0.5, 1)


def _ratio(k: int, n: int) -> float | None:
    """Proporção com prudência: 3 em 3 vale menos do que 10 em 10."""
    if not n:
        return None
    return scale((k + 1) / (n + 2) * 100, 0, 100)


def _avg(xs) -> float | None:
    v = [x for x in xs if x is not None]
    return round(sum(v) / len(v), 1) if v else None


def _wavg(pairs) -> float | None:
    v = [(x, w) for x, w in pairs if x is not None]
    return round(sum(x * w for x, w in v) / sum(w for _, w in v), 1) if v else None


def _last(xs):
    v = [x for x in (xs or []) if x is not None]
    return v[-1] if v else None


def _cagr(xs) -> float | None:
    v = [x for x in (xs or []) if x is not None]
    if len(v) < 2 or v[0] <= 0 or v[-1] <= 0:
        return None
    return ((v[-1] / v[0]) ** (1 / (len(v) - 1)) - 1) * 100


def _ret(closes: list[float], n: int) -> float | None:
    if len(closes) <= n or not closes[-n - 1]:
        return None
    return (closes[-1] / closes[-n - 1] - 1) * 100


def momentum(closes: list[float], bench: list[float]) -> list[dict]:
    out = []
    for label, n in (("1 mês", 21), ("3 meses", 63), ("6 meses", 126), ("1 ano", 252)):
        a, b = _ret(closes, n), _ret(bench, n)
        if a is not None:
            out.append({"label": label, "ret": round(a, 1), "bench": round(b, 1) if b is not None else None,
                        "diff": round(a - b, 1) if b is not None else None})
    return out


def momentum_3y(monthly: list, bench_monthly: list) -> dict | None:
    """Subida a 3 anos com os fechos mensais (as barras diárias da app só cobrem cerca de um ano)."""
    def r(m):
        xs = [v for _, v in (m or []) if v]
        return (xs[-1] / xs[-37] - 1) * 100 if len(xs) >= 37 and xs[-37] else None
    a, b = r(monthly), r(bench_monthly)
    if a is None:
        return None
    return {"label": "3 anos", "ret": round(a, 1), "bench": round(b, 1) if b is not None else None, "diff": round(a - b, 1) if b is not None else None}


def momentum_monthly(monthly: list, bench_monthly: list) -> list[dict]:
    """Desempenho com fechos mensais (ações que a app não segue: não há barras diárias)."""
    a = [v for _, v in (monthly or []) if v]
    b = [v for _, v in (bench_monthly or []) if v]
    out = []
    for label, n in (("1 mês", 1), ("3 meses", 3), ("1 ano", 12), ("3 anos", 36)):
        ra = (a[-1] / a[-1 - n] - 1) * 100 if len(a) > n and a[-1 - n] else None
        rb = (b[-1] / b[-1 - n] - 1) * 100 if len(b) > n and b[-1 - n] else None
        if ra is not None:
            out.append({"label": label, "ret": round(ra, 1), "bench": round(rb, 1) if rb is not None else None,
                        "diff": round(ra - rb, 1) if rb is not None else None})
    return out


def quality(fund: dict, fin: dict | None, peers: dict | None = None) -> dict:
    """peers: medianas do setor (net_margin, gross_margin, roe, rev_growth) para comparar com os pares."""
    pe_ = peers or {}
    an = (fin or {}).get("annual") or {}
    q = (fin or {}).get("quarterly") or {}
    rev, ni, eq = an.get("TotalRevenue"), an.get("NetIncome"), an.get("StockholdersEquity")
    roe = fund.get("roe") if fund.get("roe") is not None else (_last(ni) / _last(eq) * 100 if _last(ni) and _last(eq) and _last(eq) > 0 else None)
    net_m, gross_m = fund.get("profit_margin"), fund.get("gross_margin")
    rev_cagr, eps_cagr = _cagr(rev), _cagr(an.get("DilutedEPS"))
    qrev = [x for x in (q.get("TotalRevenue") or []) if x is not None]
    yoy = (qrev[-1] / qrev[-5] - 1) * 100 if len(qrev) >= 5 and qrev[-5] else fund.get("revenue_growth")
    ebitda, debt, op, intr = _last(an.get("EBITDA")), _last(an.get("TotalDebt")) or fund.get("total_debt"), _last(an.get("OperatingIncome")), _last(an.get("InterestExpense"))
    d_ebitda = (debt or 0) / ebitda if ebitda and ebitda > 0 else None
    cover = (op / intr) if op and intr and intr > 0 else (100.0 if op and op > 0 and (intr in (None, 0)) else None)
    revs = [x for x in (rev or []) if x is not None]
    grow_years = [revs[i] > revs[i - 1] for i in range(1, len(revs))]
    fcfs = [x for x in (an.get("FreeCashFlow") or []) if x is not None]
    beats = [h for h in fund.get("eps_hist") or [] if h.get("surprise") is not None]
    sec = lambda k: f" (setor {pe_[k]:.0f}%)".replace(".", ",") if pe_.get(k) is not None else ""  # noqa: E731
    n_up, n_fcf, n_beat = sum(grow_years), sum(1 for x in fcfs if x > 0), sum(1 for h in beats if h["surprise"] > 0)
    parts = {
        "Rentabilidade": {"score": _avg([_mix(scale(roe, -5, 35), _rel(roe, pe_.get("roe"), -15, 20)),
                                         _mix(scale(net_m, -5, 28), _rel(net_m, pe_.get("net_margin"), -10, 15)),
                                         _mix(scale(gross_m, 10, 70), _rel(gross_m, pe_.get("gross_margin"), -15, 20))]),
                          "items": [("ROE" + sec("roe"), roe, "%"), ("Margem líquida" + sec("net_margin"), net_m, "%"), ("Margem bruta" + sec("gross_margin"), gross_m, "%")]},
        "Crescimento": {"score": _avg([_mix(scale(rev_cagr, -10, 25), _rel(rev_cagr, pe_.get("rev_growth"), -10, 15)),
                                       scale(eps_cagr, -10, 30), _mix(scale(yoy, -10, 35), _rel(yoy, pe_.get("rev_growth"), -10, 20))]),
                        "items": [(f"Receita por ano ({len(revs) - 1} anos)" if len(revs) > 1 else "Receita por ano", rev_cagr, "%"),
                                  ("Lucro por ação por ano", eps_cagr, "%"), ("Receita no último trimestre (vs há 1 ano)" + sec("rev_growth"), yoy, "%")]},
        "Saúde do balanço": {"score": _avg([scale(d_ebitda, 5, 0) if d_ebitda is not None else None, scale(cover, 1, 15), scale(fund.get("current_ratio"), 0.6, 1.8)]),
                             "items": [("Dívida / EBITDA", d_ebitda, "x"), ("Cobertura de juros", cover if cover != 100.0 else None, "x"),
                                       ("Liquidez corrente", fund.get("current_ratio"), "x")]},
        "Consistência": {"score": _avg([_ratio(n_up, len(grow_years)), _ratio(n_fcf, len(fcfs)), _ratio(n_beat, len(beats))]),
                         "items": [("Anos com receita a crescer", f"{n_up} de {len(grow_years)}" if grow_years else None, ""),
                                   ("Anos com cash flow livre positivo", f"{n_fcf} de {len(fcfs)}" if fcfs else None, ""),
                                   ("Trimestres a bater as previsões", f"{n_beat} de {len(beats)}" if beats else None, "")]},
    }
    score = _wavg([(parts["Rentabilidade"]["score"], 0.3), (parts["Crescimento"]["score"], 0.3),
                   (parts["Saúde do balanço"]["score"], 0.2), (parts["Consistência"]["score"], 0.2)])
    # com poucos números não se dá uma nota dura: menos de 4 -> sem nota; menos de 7 -> nota puxada para o meio
    basis = sum(1 for p in parts.values() for it in p["items"] if it[1] is not None)
    if basis < 4:
        score = None
    elif score is not None:
        # quanto menos números, mais a nota fica perto do meio (12 números = confiança total)
        conf = 0.4 if basis < 6 else 0.7 if basis < 7 else 0.75 + 0.25 * min(1.0, (basis - 7) / 5)
        score = soft(round(50 + (score - 50) * conf, 1))
    return {"score": score, "label": qlabel(score), "parts": parts, "basis": basis, "max_basis": 12,
            "raw": {"roe": roe, "net_margin": net_m, "rev_cagr": rev_cagr, "eps_cagr": eps_cagr, "yoy": yoy, "d_ebitda": d_ebitda}}


def qlabel(x: float | None) -> str:
    return "—" if x is None else "Excelente" if x >= 80 else "Boa" if x >= 65 else "Razoável" if x >= 45 else "Fraca"


def vlabel(x: float | None) -> str:
    return "—" if x is None else "Muito barato" if x >= 75 else "Barato" if x >= 60 else "Preço justo" if x >= 45 else "Caro" if x >= 30 else "Muito caro"


def dcf(fcf: float, shares: float, net_cash: float, growth: float) -> float | None:
    """Valor intrínseco por ação: 10 anos de cash flow livre (crescimento a abrandar até 3%), descontados a 9%, mais o valor final."""
    if not fcf or fcf <= 0 or not shares:
        return None
    g0 = max(0.0, min(0.25, growth))
    pv, f = 0.0, fcf
    for y in range(1, 11):
        g = g0 + (0.03 - g0) * (y - 1) / 9
        f *= 1 + g
        pv += f / (1 + DISCOUNT) ** y
    tv = f * (1 + TERMINAL) / (DISCOUNT - TERMINAL) / (1 + DISCOUNT) ** 10
    return (pv + tv + (net_cash or 0)) / shares


def valuation(fund: dict, fin: dict | None, price: float | None, sector_pe: float | None) -> dict:
    an = (fin or {}).get("annual") or {}
    q = (fin or {}).get("quarterly") or {}
    same_ccy = not fund.get("quote_currency") or not fund.get("currency") or fund["quote_currency"] == fund["currency"]
    qeps = [x for x in (q.get("DilutedEPS") or []) if x is not None]
    ttm_eps = sum(qeps[-4:]) if len(qeps) >= 4 else _last(an.get("DilutedEPS"))
    pe = fund.get("trailing_pe") or (price / ttm_eps if price and ttm_eps and ttm_eps > 0 and same_ccy else None)
    # P/E histórico: preço no fim de cada ano fiscal / lucro por ação desse ano
    hist = []
    monthly = (fin or {}).get("monthly") or []
    if same_ccy and monthly:
        for d, eps in zip(an.get("dates") or [], an.get("DilutedEPS") or []):
            if eps and eps > 0:
                px = next((c for md, c in reversed(monthly) if md <= d), None)
                if px and 0 < px / eps < 200:
                    hist.append(px / eps)
    hist_pe = sum(hist) / len(hist) if hist else None
    d_hist = (pe / hist_pe - 1) * 100 if pe and hist_pe else None
    d_sector = (pe / sector_pe - 1) * 100 if pe and sector_pe else None
    growth = fund.get("eps_growth_next_year") or _cagr(an.get("DilutedEPS"))
    fpe = fund.get("forward_pe") or pe
    peg = fpe / growth if fpe and growth and growth > 0 else (fund.get("peg") if fund.get("peg") and fund["peg"] > 0 else None)
    qf = [x for x in (q.get("FreeCashFlow") or []) if x is not None]
    fcf = sum(qf[-4:]) if len(qf) >= 4 else _last(an.get("FreeCashFlow"))
    shares = _last(an.get("DilutedAverageShares"))
    net_cash = (_last(an.get("CashAndCashEquivalents")) or 0) - (_last(an.get("TotalDebt")) or 0)
    rev_cagr = _cagr(an.get("TotalRevenue"))
    iv = dcf(fcf, shares, net_cash, (rev_cagr or 0) / 100) if same_ccy else None
    mos = (iv / price - 1) * 100 if iv and price else None
    pillars = [
        {"name": "Face à própria história", "score": scale(d_hist, 50, -50), "now": pe, "ref": hist_pe, "diff": d_hist,
         "text": "P/E atual comparado com a média dos últimos anos"},
        {"name": "Face ao setor", "score": scale(d_sector, 50, -50), "now": pe, "ref": sector_pe, "diff": d_sector,
         "text": "P/E comparado com a mediana das empresas do mesmo setor que a app segue"},
        {"name": "Preço face ao crescimento (PEG)", "score": scale(peg, 3, 0.5) if peg is not None else (15.0 if growth is not None and growth <= 0 else None),
         "now": peg, "ref": growth, "diff": None, "text": "P/E futuro a dividir pelo crescimento esperado do lucro (abaixo de 1 é barato)"},
        {"name": "Valor intrínseco (DCF)", "score": scale(mos, -50, 50), "now": price, "ref": iv, "diff": mos,
         "text": "Cash flow livre dos próximos 10 anos trazido a valor de hoje (taxa de 9%)"},
    ]
    score = _avg([p["score"] for p in pillars])
    basis = sum(1 for p in pillars if p["score"] is not None)
    if score is not None:  # o preço justo nunca é certo: menos critérios -> nota mais perto do meio
        score = soft(round(50 + (score - 50) * {1: 0.3, 2: 0.6, 3: 0.8}.get(basis, 0.9), 1))
    return {"score": score, "basis": sum(1 for p in pillars if p["score"] is not None), "label": vlabel(score), "pillars": pillars, "pe": pe, "forward_pe": fund.get("forward_pe"),
            "intrinsic": iv, "margin_of_safety": mos, "same_currency": same_ccy}


def reading(qs: float | None, vs: float | None) -> str:
    """A leitura numa frase, cruzando a qualidade do negócio com o preço."""
    if qs is None and vs is None:
        return "Dados insuficientes para uma leitura completa."
    if vs is None:
        return {"Excelente": "Excelente negócio", "Boa": "Bom negócio", "Razoável": "Negócio razoável"}.get(qlabel(qs), "Negócio com pontos fracos") + \
            ", mas sem dados de lucro para avaliar o preço."
    if qs is None:
        return f"Preço: {vlabel(vs).lower()}. Faltam dados para avaliar o negócio."
    good = "Excelente negócio" if qs >= 80 else "Bom negócio" if qs >= 65 else "Negócio razoável" if qs >= 45 else "Negócio com pontos fracos"
    if qs < 45:
        return "Barato, mas o negócio tem pontos fracos." if vs >= 60 else "Negócio com pontos fracos a um preço justo." if vs >= 45 else \
            "Negócio com pontos fracos e caro."
    price = "a um preço atrativo" if vs >= 60 else "a um preço justo" if vs >= 45 else ", mas caro" if vs >= 30 else ", mas muito caro"
    return f"{good}{'' if price.startswith(',') else ' '}{price}."


def tags(fund: dict, qd: dict, vd: dict) -> list[str]:
    r = qd.get("raw") or {}
    t = []
    if (r.get("rev_cagr") or 0) >= 15 or (r.get("yoy") or 0) >= 20:
        t.append("Crescimento forte")
    if (r.get("net_margin") or 0) >= 20 or (r.get("roe") or 0) >= 25:
        t.append("Muito rentável")
    if (vd.get("score") or 0) >= 60:
        t.append("Preço atrativo")
    if (fund.get("rec_mean") or 9) <= 2.0 and (fund.get("n_analysts") or 0) >= 5:
        t.append("Analistas otimistas")
    if (qd["parts"]["Saúde do balanço"]["score"] or 0) >= 75:
        t.append("Balanço sólido")
    if (fund.get("dividend_yield") or 0) >= 2.5:
        t.append("Bons dividendos")
    return t


def style(qd: dict, vd: dict) -> str:
    r = qd.get("raw") or {}
    if (r.get("rev_cagr") or r.get("yoy") or 0) >= 12:
        return "growth"
    if vd.get("pe") and vd["pe"] < 18:
        return "value"
    return "blend"


def peer_map(funds: dict) -> dict:
    """Medianas por setor (mín. 3 empresas) para comparar cada empresa com os pares."""
    by: dict[str, dict[str, list]] = {}
    for f in funds.values():
        sec = f.get("sector")
        if not sec:
            continue
        d = by.setdefault(sec, {"net_margin": [], "gross_margin": [], "roe": [], "rev_growth": []})
        for k, src in (("net_margin", "profit_margin"), ("gross_margin", "gross_margin"), ("roe", "roe"), ("rev_growth", "revenue_growth")):
            v = f.get(src)
            if isinstance(v, (int, float)) and -200 < v < 500:
                d[k].append(v)
    return {sec: {k: (round(median(v), 1) if len(v) >= 3 else None) for k, v in d.items()} for sec, d in by.items()}


def sector_pe_map(funds: dict[str, dict]) -> dict[str, float]:
    """Mediana do P/E por setor (com pelo menos 3 empresas); 'Outros' = mediana de todas as que a app segue."""
    by: dict[str, list] = {}
    allpe = []
    for f in funds.values():
        pe = f.get("trailing_pe")
        if pe and 0 < pe < 150:
            allpe.append(pe)
            if f.get("sector"):
                by.setdefault(f["sector"], []).append(pe)
    out = {k: median(v) for k, v in by.items() if len(v) >= 3}
    if allpe:
        out["Outros"] = median(allpe)
    return out


# ---------------- criptomoedas ----------------
# Não têm contas: a "qualidade" é a solidez da rede (dimensão, liquidez, diluição futura, maturidade, atividade)
# e o "preço" compara-se com o próprio histórico (máximo histórico, média de 200 dias, preço de há 1 ano).
import math  # noqa: E402
from datetime import date as _date  # noqa: E402


def crypto_quality(fund: dict) -> dict:
    mc, vol, fdv = fund.get("market_cap"), fund.get("volume"), fund.get("fdv")
    liq = vol / mc * 100 if mc and vol else None
    circ = (mc / fdv * 100) if mc and fdv else (fund["circulating"] / fund["max_supply"] * 100 if fund.get("circulating") and fund.get("max_supply") else None)
    age = None
    if fund.get("genesis"):
        try:
            age = (_date.today() - _date.fromisoformat(fund["genesis"][:10])).days / 365.25
        except ValueError:
            age = None
    commits = fund.get("commits_4w")
    parts = {
        "Dimensão": {"score": scale(math.log10(mc), 8, 12) if mc else None,
                     "items": [("Valor de mercado", f"{mc / 1e9:,.1f} mil milhões €".replace(",", "X").replace(".", ",").replace("X", " ") if mc else None, ""),
                               ("Posição no ranking", f"n.º {fund['rank']}" if fund.get("rank") else None, "")]},
        "Liquidez": {"score": scale(liq, 1, 10), "items": [("Negociado por dia (face ao valor)", liq, "%")]},
        "Diluição futura": {"score": scale(circ, 50, 100), "items": [("Moedas já em circulação", circ, "%")]},
        "Maturidade e atividade": {"score": _avg([scale(age, 1, 10), scale(commits, 0, 80) if commits is not None else None]),
                                   "items": [("Anos de existência", round(age, 1) if age else None, ""), ("Alterações ao código (4 semanas)", commits, "")]},
    }
    score = _avg([p["score"] for p in parts.values()])
    basis = sum(1 for p in parts.values() if p["score"] is not None)
    if score is not None:
        score = soft(round(50 + (score - 50) * (0.6 if basis < 3 else 0.85), 1))
    return {"score": score, "label": qlabel(score), "parts": parts, "raw": {"liq": liq, "circ": circ}}


def crypto_valuation(fund: dict, closes: list[float], price: float | None) -> dict:
    price = price or (closes[-1] if closes else None)
    ath_chg = fund.get("ath_change")
    if ath_chg is None and closes and price:
        hi = max(closes[-365:])
        ath_chg = (price / hi - 1) * 100 if hi else None
        ath_name = "Face ao máximo de 1 ano"
    else:
        ath_name = "Face ao máximo histórico"
    ma200 = sum(closes[-200:]) / 200 if len(closes) >= 200 else None
    vs_ma = (price / ma200 - 1) * 100 if price and ma200 else None
    ret1y = (price / closes[-365] - 1) * 100 if price and len(closes) >= 365 and closes[-365] else None
    pillars = [
        {"name": ath_name, "score": scale(-ath_chg, 10, 80) if ath_chg is not None else None, "now": ath_chg, "ref": None, "diff": ath_chg,
         "text": "Quanto mais longe do máximo, mais barata está face ao passado (o máximo pode não voltar)."},
        {"name": "Face à média de 200 dias", "score": scale(vs_ma, 40, -30), "now": vs_ma, "ref": None, "diff": vs_ma,
         "text": "Abaixo da média de longo prazo é mais barata; muito acima é cara."},
        {"name": "Face ao preço de há 1 ano", "score": scale(ret1y, 150, -50), "now": ret1y, "ref": None, "diff": ret1y,
         "text": "Uma subida muito forte num ano costuma ser seguida de correções."},
    ]
    def _say(x, below, above):
        if x is None:
            return None
        return f"Está {abs(round(x))}% {below if x < 0 else above}."
    pillars[0]["say"] = _say(ath_chg, "abaixo do máximo" + (" histórico" if "histórico" in ath_name else " de 1 ano"), "acima do máximo")
    pillars[1]["say"] = _say(vs_ma, "abaixo da média de 200 dias", "acima da média de 200 dias")
    pillars[2]["say"] = (f"Num ano {'subiu' if ret1y >= 0 else 'desceu'} {abs(round(ret1y))}%." if ret1y is not None else None)
    score = _avg([p["score"] for p in pillars])
    basis = sum(1 for p in pillars if p["score"] is not None)
    if score is not None:
        score = soft(round(50 + (score - 50) * {1: 0.3, 2: 0.6}.get(basis, 0.85), 1))
    return {"score": score, "basis": basis, "max_basis": 3, "label": vlabel(score), "pillars": pillars, "pe": None}


def crypto_reading(qs: float | None, vs: float | None) -> str:
    if qs is None and vs is None:
        return "Dados insuficientes para uma leitura completa."
    good = "Rede muito sólida" if (qs or 0) >= 80 else "Rede sólida" if (qs or 0) >= 65 else "Rede razoável" if (qs or 0) >= 45 else "Rede com pontos fracos"
    if vs is None:
        return f"{good}; faltam preços para comparar com o histórico."
    price = "a um preço baixo face ao histórico" if vs >= 60 else "a um preço normal face ao histórico" if vs >= 45 else ", mas cara face ao histórico" if vs >= 30 else ", mas muito cara face ao histórico"
    return f"{good}{'' if price.startswith(',') else ' '}{price}."


def crypto_tags(fund: dict, qd: dict, vd: dict) -> list[str]:
    t, r = [], qd.get("raw") or {}
    if (fund.get("rank") or 999) <= 10:
        t.append("Top 10")
    if (r.get("liq") or 0) >= 5:
        t.append("Muito líquida")
    if (r.get("circ") or 0) >= 90:
        t.append("Pouca diluição")
    elif r.get("circ") is not None and r["circ"] < 60:
        t.append("Muitas moedas por emitir")
    if (vd.get("score") or 0) >= 60:
        t.append("Preço atrativo")
    return t
