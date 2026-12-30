"""Resumo dos últimos resultados trimestrais (inspirado no relatório da Clareza), feito só com números públicos.

- Indicadores principais do trimestre com a variação face ao mesmo trimestre do ano anterior e uma avaliação
  (verde = melhorou, amarelo = estável ou a vigiar, vermelho = piorou).
- Lucro por ação e receita: previsto pelos analistas vs real (calendário do Finnhub ou histórico de lucros).
- Resumo executivo e interpretação em frases simples, geradas a partir dos números (nada é inventado:
  se um número não existe, a frase não aparece).
"""
from __future__ import annotations

from datetime import date

MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
CCY = {"USD": "US$", "EUR": "€", "GBP": "£", "JPY": "¥", "CHF": "CHF", "CAD": "C$", "TWD": "NT$", "DKK": "DKK"}


def big(x: float | None, ccy: str = "USD") -> str:
    if x is None:
        return "—"
    a, sign = abs(x), "−" if x < 0 else ""
    if a >= 1e12:
        v, u = a / 1e12, " biliões"
    elif a >= 1e9:
        v, u = a / 1e9, " mil milhões"
    elif a >= 1e6:
        v, u = a / 1e6, " milhões"
    else:
        v, u = a, ""
    txt = f"{v:,.1f}".replace(",", " ").replace(".", ",")
    return f"{sign}{txt}{u} {CCY.get(ccy, ccy)}"


def pctx(x: float | None, d: int = 0) -> str:
    if x is None:
        return "—"
    return (f"{x:+.{d}f}%").replace("-", "−").replace(".", ",")


def _at(xs, i):
    try:
        return xs[i]
    except (IndexError, TypeError):
        return None


def _yoy(xs, i=-1):
    a, b = _at(xs, i), _at(xs, i - 4)
    if a is None or b is None or b == 0:
        return None
    return (a / b - 1) * 100 * (1 if b > 0 else -1)


def _qlabel(d: str) -> str:
    y, m = int(d[:4]), int(d[5:7])
    return f"trimestre terminado em {MONTHS[m - 1]} de {y}"


def report(name: str, fund: dict, fin: dict | None, cal: dict | None = None) -> dict | None:
    q = (fin or {}).get("quarterly") or {}
    dates = q.get("dates") or []
    rev = q.get("TotalRevenue") or []
    if len(dates) < 2 or _at(rev, -1) is None:
        return None
    ccy = fund.get("currency") or "USD"
    gp, op, ni = q.get("GrossProfit") or [], q.get("OperatingIncome") or [], q.get("NetIncome") or []
    ocf, fcf, capex, eps = q.get("OperatingCashFlow") or [], q.get("FreeCashFlow") or [], q.get("CapitalExpenditure") or [], q.get("DilutedEPS") or []

    def margin(num, i=-1):
        a, r = _at(num, i), _at(rev, i)
        return a / r * 100 if a is not None and r else None

    rows = []

    def add(name_, val, kind, yoy=None, pp=None, good_when_up=True, note=None):
        if val is None:
            return
        if kind == "margin":
            ch = pp
            tone = None if ch is None else "pos" if ch >= 1 else "neg" if ch <= -1 else "neutral"
        else:
            ch = yoy
            if ch is None:
                tone = None
            elif not good_when_up:  # ex.: investimento (CapEx) a subir não é bom nem mau: fica a vigiar
                tone = "neutral" if ch > 0 else "pos"
            else:
                tone = "pos" if ch >= 5 else "neg" if ch <= -5 else "neutral"
            if kind == "money" and val < 0 and good_when_up:
                tone = "neg"
        rows.append({"name": name_, "value": val, "kind": kind, "yoy": None if kind == "margin" else (round(yoy, 1) if yoy is not None else None),
                     "pp": round(pp, 1) if pp is not None else None, "tone": tone, "note": note})

    add("Receita", _at(rev, -1), "money", _yoy(rev))
    add("Lucro líquido", _at(ni, -1), "money", _yoy(ni))
    add("Lucro por ação (contas oficiais)", _at(eps, -1), "eps", _yoy(eps))
    gm, gm0 = margin(gp), margin(gp, -5)
    add("Margem bruta", gm, "margin", pp=(gm - gm0) if gm is not None and gm0 is not None else None)
    om, om0 = margin(op), margin(op, -5)
    add("Margem operacional", om, "margin", pp=(om - om0) if om is not None and om0 is not None else None)
    add("Cash flow operacional", _at(ocf, -1), "money", _yoy(ocf))
    add("Cash flow livre", _at(fcf, -1), "money", _yoy(fcf))
    cx = _at(capex, -1)
    add("Investimento (CapEx)", abs(cx) if cx is not None else None, "money",
        _yoy([abs(x) if x is not None else None for x in capex]), good_when_up=False, note="a subir = a investir mais no futuro")

    # previsto vs real: calendário (Finnhub) se for do mesmo trimestre; senão, histórico de lucros por ação
    beat = None
    last_d = dates[-1]
    if cal and cal.get("date") and abs((date.fromisoformat(cal["date"]) - date.fromisoformat(last_d)).days) <= 100:
        beat = {"eps_est": cal.get("eps_est"), "eps_act": cal.get("eps_act"), "rev_est": cal.get("rev_est"), "rev_act": cal.get("rev_act"), "date": cal["date"]}
    else:
        h = None
        hist = [e for e in fund.get("eps_hist") or [] if e.get("actual") is not None]
        for e in reversed(hist):
            try:
                if abs((date.fromisoformat(str(e.get("quarter"))[:10]) - date.fromisoformat(last_d)).days) <= 45:
                    h = e
                    break
            except ValueError:  # trimestre fiscal ("2026Q2"): só se usa o mais recente, se as contas forem recentes
                if (date.today() - date.fromisoformat(last_d)).days <= 130 and e is hist[-1]:
                    h = e
                break
        if h:
            beat = {"eps_est": h.get("estimate"), "eps_act": h.get("actual"), "rev_est": None, "rev_act": None, "date": None}
    if beat:
        beat["eps_surprise"] = round((beat["eps_act"] / beat["eps_est"] - 1) * 100 * (1 if beat["eps_est"] > 0 else -1), 1) if beat.get("eps_act") is not None and beat.get("eps_est") else None
        beat["rev_surprise"] = round((beat["rev_act"] / beat["rev_est"] - 1) * 100, 1) if beat.get("rev_act") and beat.get("rev_est") else None

    # resumo executivo
    ex = []
    if beat and beat.get("eps_surprise") is not None:
        verb = "superou" if beat["eps_surprise"] > 0.5 else "falhou" if beat["eps_surprise"] < -0.5 else "cumpriu"
        n2 = lambda v: f"{v:.2f}".replace(".", ",")  # noqa: E731
        ex.append(f"{name} {verb} as previsões de lucro por ação ajustado: {n2(beat['eps_act'])} contra {n2(beat['eps_est'])} esperados ({pctx(beat['eps_surprise'], 1)}).")
    y1, y0 = _yoy(rev), _yoy(rev, -2)
    trend = ""
    if y1 is not None and y0 is not None:
        trend = ", a acelerar face ao trimestre anterior" if y1 > y0 + 2 else ", a abrandar face ao trimestre anterior" if y1 < y0 - 2 else ""
    rv = f"A receita foi de {big(_at(rev, -1), ccy)}"
    if y1 is not None:
        rv += f" ({pctx(y1)} face ao mesmo trimestre do ano passado{trend})"
    if beat and beat.get("rev_surprise") is not None:
        rv += f", {'acima' if beat['rev_surprise'] > 0 else 'abaixo'} do esperado ({pctx(beat['rev_surprise'], 1)})"
    ex.append(rv + ".")
    if _at(ni, -1) is not None:
        yn = _yoy(ni)
        ex.append(f"{'O lucro líquido foi de' if _at(ni, -1) >= 0 else 'Teve um prejuízo de'} {big(abs(_at(ni, -1)), ccy)}" + (f" ({pctx(yn)})." if yn is not None else "."))
    if gm is not None:
        ex.append(f"A margem bruta ficou em {gm:.1f}%".replace(".", ",") + (f" ({'+' if gm - gm0 >= 0 else '−'}{abs(gm - gm0):.1f} pontos num ano)".replace(".", ",") if gm0 is not None else "") + ".")
    if _at(fcf, -1) is not None:
        ex.append(f"{'Gerou' if _at(fcf, -1) >= 0 else 'Gastou'} {big(abs(_at(fcf, -1)), ccy)} de cash flow livre" + (f" ({pctx(_yoy(fcf))})." if _yoy(fcf) is not None else "."))

    pos = sum(1 for r in rows if r["tone"] == "pos")
    neg = sum(1 for r in rows if r["tone"] == "neg")
    if beat and beat.get("eps_surprise") is not None:
        pos += beat["eps_surprise"] > 0.5
        neg += beat["eps_surprise"] < -0.5
    verdict = ("Trimestre forte", "pos") if pos >= neg + 3 else ("Trimestre fraco", "neg") if neg >= pos + 2 else ("Trimestre misto", "neutral")

    # interpretação: uma linha por indicador que mexeu
    interp = []
    for r in rows:
        if r["tone"] is None:
            continue
        if r["kind"] == "margin":
            interp.append(f"{r['name']} {'subiu' if r['pp'] > 0 else 'desceu'} {abs(r['pp']):.1f} pontos num ano: ".replace(".", ",")
                          + ("a empresa ganha mais por cada euro vendido." if r["pp"] > 0 else "ganha menos por cada euro vendido (custos ou preços a pressionar)."))
        elif r["name"].startswith("Investimento"):
            interp.append(f"O investimento {'subiu' if (r['yoy'] or 0) > 0 else 'desceu'} {abs(r['yoy'] or 0):.0f}%: "
                          + ("prepara crescimento futuro, mas consome caixa hoje." if (r["yoy"] or 0) > 0 else "liberta caixa, mas pode travar o crescimento."))
        elif r["yoy"] is not None and abs(r["yoy"]) >= 5:
            y = r["yoy"]
            how = ("crescimento excecional" if y >= 50 else "crescimento forte" if y >= 20 else "crescimento sólido") if y > 0 else ("queda forte" if y <= -20 else "queda")
            nm = r["name"].replace(" (contas oficiais)", "")
            interp.append(f"{nm}: {how} ({pctx(y)} num ano).")
    return {"period": last_d, "label": _qlabel(last_d), "currency": ccy, "verdict": verdict[0], "tone": verdict[1],
            "summary": ex, "beat": beat, "rows": rows, "interpretation": interp[:6], "positives": pos, "negatives": neg}
