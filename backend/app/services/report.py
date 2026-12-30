"""Resumo explicado de cada ativo: junta numa só leitura as notícias, o valor, o potencial e o risco.

O texto é escrito para quem não é especialista: frases curtas, números concretos e a conclusão no início.
As decisões para quem não tem o ativo são só COMPRAR ou VENDER (forte ou fraco); MANTER é só da carteira.
"""
from __future__ import annotations


def _agent(agents: list[dict], aid: str) -> dict:
    return next((a for a in agents if a.get("id") == aid), {})


def _side(result: dict) -> tuple[str, str]:
    """(BUY|SELL, forte|fraco) para quem não tem o ativo."""
    if result["signal"] in ("BUY", "SELL"):
        return result["signal"], "forte"
    comp = (result.get("components") or {}).get("composite") or result.get("direction") or 0
    return ("BUY" if comp >= 0 else "SELL"), "fraco"


def build(result: dict, llm: dict | None, stats: dict | None, name: str, asset_type: str) -> list[dict]:
    agents = result.get("agents") or []
    news, ver = _agent(agents, "news"), _agent(agents, "verifier")
    value, pot, risk = _agent(agents, "value"), _agent(agents, "potential"), _agent(agents, "risk")
    fc, chart, mkt = _agent(agents, "forecasts"), _agent(agents, "chart"), _agent(agents, "market")
    coord = _agent(agents, "coordinator")
    side, strength = _side(result)
    word = "Comprar" if side == "BUY" else "Vender"
    stats = stats or {}
    sections: list[dict] = []

    # 1. conclusão
    if strength == "forte":
        concl = f"{word}. {coord.get('summary', '')}"
    else:
        from .agents import pot_phrase, value_phrase

        sgn = 1 if side == "BUY" else -1
        nv = news.get("vote")
        named = [("notícias " + news.get("label", "").lower(), 100.0 if nv == "BUY" else -100.0 if nv == "SELL" else 0.0),
                 (value_phrase(value, asset_type), value.get("score") if value.get("available") else None),
                 (pot_phrase(pot), pot.get("score") if pot.get("available") else None),
                 ("previsões " + fc.get("label", "").lower(), fc.get("score") if fc.get("available") else None),
                 ("gráfico em " + chart.get("label", "").lower(), chart.get("score") if chart.get("available", True) and chart.get("label") != "Sem histórico" else None),
                 ("mercado " + mkt.get("label", "").lower(), mkt.get("score") if mkt.get("available") else None)]
        pro = [n for n, sc in named if sc is not None and sc * sgn > 15]
        con = [n for n, sc in named if sc is not None and sc * sgn < -15]
        neu = [n for n, sc in named if sc is not None and abs(sc) <= 15]
        concl = f"{word}, com sinal fraco. "
        if pro:
            concl += f"A favor: {', '.join(pro)}. "
        if con:
            concl += f"Contra: {', '.join(con)}. "
        if neu:
            concl += f"Sem peso para nenhum lado: {', '.join(neu)}. "
        concl += coord.get("summary", "")
    sections.append({"id": "conclusion", "title": "Conclusão", "text": concl.strip()})

    # 2. notícias (centenas juntas numa só leitura)
    n_art, n_rel, n_pub = stats.get("articles") or stats.get("coverage") or 0, stats.get("relevant"), stats.get("publishers") or 0
    intro = (f"Lemos {n_art} notícias de {n_pub} fontes"
             + (f"; {n_rel} tinham informação útil para investir (resultados, previsões, contratos, analistas, investigações…)." if n_rel is not None else ".")
             if n_art else "Não houve notícias sobre este ativo na última semana.")
    body = " ".join((llm or {}).get("news_summary") or [])
    check = f" {ver.get('summary')}" if ver.get("summary") and n_art else ""
    sections.append({"id": "news", "title": "O que dizem as notícias", "text": f"{intro} {body}{check}".strip()})

    # 3. valor da empresa / da rede
    if value.get("available"):
        sections.append({"id": "value", "title": "Quanto vale a empresa" if asset_type != "crypto" else "Como está a rede",
                         "text": " ".join(value.get("points") or []) + f" Em resumo: {value.get('summary', '').lower()}"})
    # 4. potencial
    if pot.get("available"):
        sections.append({"id": "potential", "title": "Potencial", "text": " ".join(pot.get("points") or [])
                         + f" Em resumo: {pot.get('summary', '').lower()}"})
    if fc.get("available"):
        sections.append({"id": "forecasts", "title": "Previsões", "text": " ".join(fc.get("points") or []) + f" Em resumo: {fc.get('summary', '').lower()}"})
    elif fc.get("points"):
        sections.append({"id": "forecasts", "title": "Previsões", "text": " ".join(fc.get("points") or [])})
    if chart.get("points"):
        sections.append({"id": "chart", "title": "O que diz o gráfico", "text": f"{chart.get('summary', '')} " + " ".join(chart.get("points") or [])})
    if mkt.get("points"):
        sections.append({"id": "market", "title": "Mercado em geral", "text": f"{mkt.get('summary', '')} " + " ".join(mkt.get("points") or [])})
    # riscos e o que mudaria a decisão
    rtxt = " ".join(risk.get("points") or [])
    inv = [x for x in (result.get("invalidation") or (llm or {}).get("invalidation") or []) if "abaixo" not in x and "acima" not in x]
    if inv:
        rtxt += " A decisão deixa de valer se: " + "; ".join(i.rstrip(".").lower() for i in inv[:2]) + "."
    sections.append({"id": "risk", "title": "Riscos", "text": rtxt.strip() or "Sem riscos relevantes identificados."})

    # 6. confiança
    conf = result.get("confidence", 0)
    comp_ = result.get("components") or {}
    have_k = comp_.get("pillars_available") or []
    sgn = 1 if side == "BUY" else -1
    keys = {"news": "news_score", "value": "value_score", "potential": "potential_score", "forecasts": "forecasts_score", "chart": "chart_score"}
    agree = sum(1 for k in have_k if (comp_.get(keys.get(k, "")) or 0) * sgn >= 20)
    ctext = (f"Confiança {result.get('confidence_label', '').lower()} ({round(conf)}/100). "
             f"{agree} de {len(have_k)} análises (notícias, valor, potencial, previsões e gráfico) apontam para {word.lower()}. ")
    if strength == "fraco":
        ctext += "Por ser um sinal fraco, é melhor esperar por notícias que o confirmem antes de investir muito. "
    ctext += ("A análise é automática e não garante resultados: a taxa de acerto real de cada tipo de sinal "
              "aparece em Resultados, ao fim de algumas semanas.")
    sections.append({"id": "confidence", "title": "Até que ponto confiar", "text": ctext})
    return sections
