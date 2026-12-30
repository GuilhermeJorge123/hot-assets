"""Equipa de agentes especializados (metodologia m3.0).

m3.0: a decisão assenta nas NOTÍCIAS (centenas juntas), no VALOR da empresa e no seu POTENCIAL.
O preço do momento (gráfico e mercado) é mostrado como informação mas não decide.


Cada agente tem UMA tarefa e devolve a sua opinião em linguagem simples. O coordenador junta as opiniões e
decide entre COMPRAR (BUY), VENDER (SELL) ou MANTER (HOLD) — não existe "acompanhar".

1. Notícias      — interpreta o que aconteceu e em que direção (lê dezenas de notícias juntas).
2. Verificador   — avalia se as notícias são de confiança: fontes independentes, credibilidade, rumores,
                   e se o efeito já está no preço.
3. Gráfico       — análise técnica do preço: tendência (médias de 20 e 50 dias), MACD, RSI, máximos/mínimos.
4. Risco         — volatilidade, queda acumulada, ações de cêntimos, qualidade dos dados.
5. Mercado       — contexto geral: S&P 500 para ações, Bitcoin para criptomoedas.
6. Coordenador   — regras fixas e transparentes:
   • Só há COMPRAR/VENDER se o agente de Notícias o pedir (os sinais nascem das notícias, não do preço);
   • o Verificador tem de aprovar as fontes;
   • o Risco não pode estar "muito alto";
   • o Gráfico não pode apontar claramente no sentido contrário (evita comprar em queda forte ou vender em subida forte);
   • quando o Gráfico e o Mercado concordam, a confiança sobe; quando discordam, desce.
"""
from __future__ import annotations

from .textfix import lower_first
from .scoring import clamp


def _f(x, d=1):
    return f"{x:+.{d}f}".replace(".", ",").replace("-", "−")


def _op(id_, name, task, label, tone, score, summary, points=None, **extra):
    return {"id": id_, "name": name, "task": task, "label": label, "tone": tone, "score": round(score, 1),
            "summary": summary, "points": points or [], **extra}


# ------------------------------------------------------------------ 1. notícias
def news_agent(result: dict, llm: dict | None, t: dict, n_arts: int) -> dict:
    c = result["components"]
    d = result["direction"]
    stance = c.get("stance")
    cat = c.get("catalyst_relevance", 0)
    vote = "HOLD"
    if llm and abs(d) >= t["direction_min"] and cat >= t["min_catalyst"]:
        if d > 0 and stance == "bullish":
            vote = "BUY"
        elif d < 0 and stance == "bearish":
            vote = "SELL"
    main = ((llm or {}).get("main_reason") or "").split(": ", 1)[-1].rstrip(".")
    if not n_arts:
        summary = "Sem notícias relevantes nas últimas 72 horas."
    elif vote == "BUY":
        summary = f"Notícias positivas: {main}."
    elif vote == "SELL":
        summary = f"Notícias negativas: {main}."
    elif abs(d) >= t["direction_min"] and cat < t["min_catalyst"]:
        summary = "As notícias só falam da variação do preço, sem um acontecimento concreto."
    elif d >= 10:
        summary = f"Notícias ligeiramente positivas, mas fracas para agir: {main}."
    elif d <= -10:
        summary = f"Notícias ligeiramente negativas, mas fracas para agir: {main}."
    else:
        summary = f"As {n_arts} notícias não apontam uma direção clara."
    label = {"BUY": "Positivas", "SELL": "Negativas", "HOLD": "Sem direção"}[vote]
    tone = {"BUY": "pos", "SELL": "neg", "HOLD": "neutral"}[vote]
    return _op("news", "Notícias", "Interpreta as notícias e diz o que aconteceu", label, tone, d, summary, vote=vote)


# ------------------------------------------------------------------ 2. verificador
def verifier_agent(result: dict, llm: dict | None, stats: dict) -> dict:
    """Avalia se as notícias são de confiança: quantas fontes DIFERENTES confirmam o acontecimento principal,
    a credibilidade dessas fontes, e se há rumores ou opinião misturados."""
    c = result["components"]
    eq = c.get("evidence_quality", 0)
    spec = bool((llm or {}).get("speculative"))
    ev, n_src = stats.get("main_event"), stats.get("main_pubs") or 0
    names = stats.get("main_pub_names") or stats.get("top_pubs") or []
    n_pub = stats.get("publishers") or 0
    pts = []
    if ev:
        pts.append(f"O acontecimento principal ({lower_first(ev)}) é confirmado por {n_src} fonte{'s' if n_src != 1 else ''} diferente{'s' if n_src != 1 else ''}"
                   + (f" ({', '.join(names[:3])})." if names else "."))
    if stats.get("against_event"):
        pts.append(f"Há {stats['against_pubs']} fonte{'s' if stats['against_pubs'] != 1 else ''} com notícias em sentido contrário ({stats['against_event'].lower()}).")
    if n_pub:
        pts.append(f"No total, {n_pub} fontes diferentes falaram deste ativo.")
    if spec:
        pts.append("Há rumores ou artigos de opinião entre as notícias.")
    ok = bool(c.get("confirmed")) and not spec and eq >= 35 and (n_src >= 2 or not ev)
    if not ev and not stats.get("articles"):
        summary = "Não há notícias para verificar."
    elif ok and ev:
        summary = f"Confirmado: {n_src} fontes diferentes relatam o mesmo acontecimento."
    elif spec:
        summary = "Pouco fiável: há rumores ou opinião misturados com as notícias."
    elif ev:
        summary = f"Ainda por confirmar: só {n_src} fonte{'s' if n_src != 1 else ''} relata{'m' if n_src != 1 else ''} o acontecimento principal."
    else:
        summary = "As notícias não relatam um acontecimento concreto."
    return _op("verifier", "Verificador", "Avalia se as notícias são de confiança (fontes diferentes, credibilidade, rumores)",
               "Confirmado" if ok else "Por confirmar", "pos" if ok else "warn", eq, summary, pts, ok=ok)


# ------------------------------------------------------------------ utilitários de texto
def _n(x: float, d: int = 0) -> str:
    s = f"{x:,.{d}f}".replace(",", " ").replace(".", ",")
    return s.replace("-", "−")


def _money(x: float | None, cur: str = "USD") -> str:
    if x is None:
        return "—"
    sym = {"USD": "US$", "EUR": "€"}.get(cur or "USD", cur)
    a = abs(x)
    if a >= 1e12:
        return f"{_n(x / 1e12, 2)} biliões de {sym}"
    if a >= 1e9:
        return f"{_n(x / 1e9, 1)} mil milhões de {sym}"
    if a >= 1e6:
        return f"{_n(x / 1e6, 0)} milhões de {sym}"
    return f"{_n(x, 2)} {sym}"


def _band(v, bands):
    """bands: [(limite_inferior, pontos, palavra)] por ordem decrescente."""
    for lo, pts, word in bands:
        if v >= lo:
            return pts, word
    return bands[-1][1], bands[-1][2]


# ------------------------------------------------------------------ 3. valor da empresa
def value_agent(fd: dict | None, asset_type: str) -> dict:
    name, task = "Valor", "Avalia quanto vale a empresa: crescimento, lucros, preço face aos lucros e dívida"
    if asset_type == "crypto":
        return crypto_value_agent(fd)
    if not fd:
        return _op("value", name, task, "Sem dados", "neutral", 0, "Não foi possível obter os números da empresa.", available=False)
    cur = fd.get("currency") or "USD"
    parts: list[tuple[float, float]] = []  # (pontos −1..1, peso)
    pts: list[str] = []
    g = fd.get("revenue_growth")
    if g is not None:
        sc, w = _band(g, [(25, 1, "muito forte"), (10, 0.6, "forte"), (3, 0.2, "moderado"), (-3, 0, "estável"), (-10, -0.6, "em queda"), (-1e9, -1, "em queda forte")])
        parts.append((sc, 0.3))
        pts.append(f"As vendas {'cresceram' if g >= 0 else 'caíram'} {_n(abs(g))}% no último ano ({w})"
                   + (f", para {_money(fd['revenue'], cur)} por ano." if fd.get("revenue") else "."))
    pm = fd.get("profit_margin")
    if pm is not None:
        sc, w = _band(pm, [(20, 1, "muito alta"), (10, 0.6, "boa"), (3, 0.2, "baixa"), (0, 0, "muito baixa"), (-1e9, -0.7, "prejuízo")])
        parts.append((sc, 0.25))
        pts.append(f"Fica com {_n(pm, 1)} de lucro por cada 100 que vende (margem {w})." if pm >= 0
                   else f"Está a dar prejuízo: perde {_n(abs(pm), 1)} por cada 100 que vende.")
    pe = fd.get("forward_pe") or fd.get("trailing_pe")
    peg = fd.get("peg")
    if peg is not None and peg > 0:
        sc, w = _band(-peg, [(-1, 1, "barato"), (-2, 0.4, "num valor justo"), (-3, -0.2, "algo caro"), (-1e9, -0.7, "caro")])
        parts.append((sc, 0.25))
        pts.append(f"O preço equivale a {_n(pe, 0)} vezes os lucros esperados; tendo em conta o crescimento (PEG {_n(peg, 1)}), está {w}." if pe
                   else f"Tendo em conta o crescimento (PEG {_n(peg, 1)}), o preço está {w}.")
    elif pe is not None and pe > 0:
        sc, w = _band(-pe, [(-15, 0.8, "barato"), (-25, 0.4, "razoável"), (-40, 0, "exigente"), (-70, -0.4, "caro"), (-1e9, -0.8, "muito caro")])
        parts.append((sc, 0.25))
        pts.append(f"O preço equivale a {_n(pe, 0)} vezes os lucros ({w}).")
    elif pe is None and pm is not None and pm < 0:
        parts.append((-0.3, 0.25))
    fin = (fd.get("sector") or "") in ("Financial Services", "Real Estate")
    bal = []
    de = fd.get("debt_to_equity")
    if de is not None and not fin:
        sc, w = _band(-de, [(-0.5, 0.6, "baixa"), (-1.5, 0.2, "moderada"), (-3, -0.3, "alta"), (-1e9, -0.7, "muito alta")])
        bal.append(sc)
        pts.append(f"Dívida {w}: {_n(de * 100)}% do capital dos acionistas.")
    fcf = fd.get("free_cashflow")
    if fcf is not None:
        bal.append(0.4 if fcf > 0 else -0.4)
        pts.append(f"{'Gera' if fcf > 0 else 'Consome'} dinheiro: {_money(abs(fcf), cur)} de fluxo de caixa livre no último ano.")
    if bal:
        parts.append((sum(bal) / len(bal), 0.2))
    roe = fd.get("roe")
    if roe is not None:
        pts.append(f"Rentabilidade do capital (ROE): {_n(roe)}% ({'excelente' if roe > 20 else 'boa' if roe > 12 else 'fraca' if roe < 5 else 'razoável'}).")
    if fd.get("ev_ebitda"):
        pts.append(f"Valor da empresa face aos lucros operacionais (EV/EBITDA): {_n(fd['ev_ebitda'], 1)}.")
    if fd.get("fcf_yield") is not None:
        pts.append(f"O dinheiro gerado equivale a {_n(fd['fcf_yield'], 1)}% do valor em bolsa por ano.")
    if not parts:
        return _op("value", name, task, "Sem dados", "neutral", 0, "Os números da empresa não estão disponíveis.", available=False)
    wsum = sum(w for _, w in parts)
    s = clamp(100 * sum(sc * w for sc, w in parts) / wsum, -100, 100)
    label = "Boa empresa" if s >= 35 else "Fraca" if s <= -25 else "Razoável"
    tone = "pos" if s >= 35 else "neg" if s <= -25 else "neutral"
    summary = {"Boa empresa": "Empresa sólida: cresce, dá lucro e o preço é aceitável para o que vale.",
               "Razoável": "Empresa com pontos fortes e fracos: os números não chegam para uma conclusão clara.",
               "Fraca": "Números fracos: pouco crescimento, lucros baixos, preço caro ou dívida alta."}[label]
    return _op("value", name, task, label, tone, s, summary, pts, available=True,
               sources=fd.get("sources"))


def crypto_value_agent(fd: dict | None) -> dict:
    name, task = "Valor", "Avalia a rede: dimensão, oferta de moedas e liquidez"
    if not fd:
        return _op("value", name, task, "Sem dados", "neutral", 0, "Não foi possível obter os dados da rede.", available=False)
    parts, pts = [], []
    rk = fd.get("rank")
    if rk:
        sc = 0.6 if rk <= 10 else 0.3 if rk <= 30 else 0 if rk <= 100 else -0.3
        parts.append((sc, 0.35))
        pts.append(f"É a {rk}.ª maior criptomoeda do mundo" + (f" ({_money(fd['market_cap'], 'EUR')})." if fd.get("market_cap") else "."))
    circ, mx = fd.get("circulating"), fd.get("max_supply")
    if circ and mx:
        r = circ / mx
        sc = 0.6 if r > 0.9 else 0.2 if r > 0.6 else -0.4
        parts.append((sc, 0.35))
        pts.append(f"Já existem {_n(r * 100)}% das moedas que alguma vez vão existir"
                   + (" (pouca diluição futura)." if r > 0.9 else " (ainda vão surgir muitas moedas novas)." if r <= 0.6 else "."))
    elif circ and not mx:
        parts.append((-0.1, 0.35))
        pts.append("Não tem limite máximo de moedas: podem ser criadas mais.")
    vol, mc = fd.get("volume"), fd.get("market_cap")
    if vol and mc:
        r = vol / mc
        sc = 0.4 if r > 0.05 else 0.2 if r > 0.01 else -0.3
        parts.append((sc, 0.3))
        pts.append(f"Negoceia {_money(vol, 'EUR')} por dia ({'muito líquida' if r > 0.05 else 'liquidez razoável' if r > 0.01 else 'pouca liquidez'}).")
    if not parts:
        return _op("value", name, task, "Sem dados", "neutral", 0, "Os dados da rede não estão disponíveis.", available=False)
    s = clamp(100 * sum(a * w for a, w in parts) / sum(w for _, w in parts), -100, 100)
    label = "Sólida" if s >= 35 else "Fraca" if s <= -25 else "Razoável"
    tone = "pos" if s >= 35 else "neg" if s <= -25 else "neutral"
    return _op("value", name, task, label, tone, s, {"Sólida": "Rede grande, líquida e com pouca diluição.",
               "Razoável": "Rede com pontos fortes e fracos.", "Fraca": "Rede pequena, pouco líquida ou com muita diluição."}[label],
               pts, available=True, sources=["CoinGecko"])


# ------------------------------------------------------------------ 4. potencial
def potential_agent(fd: dict | None, asset_type: str, price: float | None) -> dict:
    name, task = "Potencial", "Avalia quanto pode valer: opinião e preço-alvo dos analistas, crescimento esperado"
    if asset_type == "crypto":
        return crypto_potential_agent(fd)
    if not fd:
        return _op("potential", name, task, "Sem dados", "neutral", 0, "Não há dados dos analistas.", available=False)
    parts, pts = [], []
    cur = fd.get("currency") or "USD"
    n = fd.get("n_analysts") or 0
    rc = fd.get("rec_counts") or {}
    tot = sum(rc.values())
    if tot >= 3:
        buy = rc.get("strongBuy", 0) + rc.get("buy", 0)
        sell = rc.get("sell", 0) + rc.get("strongSell", 0)
        sc = clamp(((buy - sell) / tot - 0.55) * 2.2, -1, 1)  # os analistas tendem a ser otimistas: 55% a comprar é o normal
        parts.append((sc, 0.35))
        pts.append(f"De {tot} analistas, {buy} recomendam comprar, {rc.get('hold', 0)} manter e {sell} vender.")
    elif fd.get("rec_mean") and n >= 3:
        rm = fd["rec_mean"]
        sc = 1 if rm <= 1.8 else 0.5 if rm <= 2.4 else 0 if rm <= 3 else -0.5 if rm <= 3.5 else -1
        parts.append((sc, 0.35))
    tm, p = fd.get("target_mean"), price or fd.get("price")
    if tm and p and n >= 3:
        up = (tm / p - 1) * 100
        sc = 1 if up > 30 else 0.5 if up > 15 else 0.1 if up > 5 else -0.3 if up > -5 else -0.8
        parts.append((sc, 0.45))
        pts.append(f"Preço-alvo médio dos analistas: {_money(tm, cur)}, {_n(abs(up))}% {'acima' if up >= 0 else 'abaixo'} do preço atual"
                   + (f" (entre {_money(fd['target_low'], cur)} e {_money(fd['target_high'], cur)})." if fd.get("target_low") and fd.get("target_high") else "."))
    eg = fd.get("eps_growth_next_year")
    if eg is not None:
        sc = 1 if eg > 25 else 0.5 if eg > 12 else 0 if eg > 4 else -0.4 if eg >= 0 else -0.8
        parts.append((sc, 0.2))
        pts.append(f"Os analistas esperam que os lucros {'cresçam' if eg >= 0 else 'caiam'} {_n(abs(eg))}% no próximo ano.")
    if not parts:
        return _op("potential", name, task, "Sem dados", "neutral", 0, "Poucos analistas acompanham esta empresa.", available=False)
    s = clamp(100 * sum(a * w for a, w in parts) / sum(w for _, w in parts), -100, 100)
    label = "Alto" if s >= 35 else "Baixo" if s <= -20 else "Moderado"
    tone = "pos" if s >= 35 else "neg" if s <= -20 else "neutral"
    summary = {"Alto": "Os analistas veem espaço para subir e esperam lucros a crescer.",
               "Moderado": "Potencial moderado: os analistas estão divididos ou veem pouco espaço para subir.",
               "Baixo": "Os analistas veem pouco potencial ou esperam lucros a cair."}[label]
    return _op("potential", name, task, label, tone, s, summary, pts, available=True)


def crypto_potential_agent(fd: dict | None) -> dict:
    name, task = "Potencial", "Avalia o potencial da rede: atividade dos programadores e interesse da comunidade"
    if not fd:
        return _op("potential", name, task, "Sem dados", "neutral", 0, "Não há dados da rede.", available=False)
    parts, pts = [], []
    c = fd.get("commits_4w")
    if c is not None:
        sc = 0.6 if c > 100 else 0.3 if c > 20 else 0 if c > 0 else -0.2
        parts.append((sc, 0.5))
        pts.append(f"{c} alterações ao código nas últimas 4 semanas ({'desenvolvimento muito ativo' if c > 100 else 'desenvolvimento ativo' if c > 20 else 'pouco desenvolvimento'}).")
    su = fd.get("sentiment_up")
    if su is not None:
        sc = 0.5 if su > 75 else 0.2 if su > 60 else -0.4 if su < 50 else 0
        parts.append((sc, 0.5))
        pts.append(f"{_n(su)}% da comunidade está otimista.")
    if not parts:
        return _op("potential", name, task, "Sem dados", "neutral", 0, "Não há dados suficientes da rede.", available=False)
    s = clamp(100 * sum(a * w for a, w in parts) / sum(w for _, w in parts), -100, 100)
    label = "Alto" if s >= 35 else "Baixo" if s <= -20 else "Moderado"
    tone = "pos" if s >= 35 else "neg" if s <= -20 else "neutral"
    return _op("potential", name, task, label, tone, s, {"Alto": "Rede em desenvolvimento ativo e com uma comunidade otimista.",
               "Moderado": "Potencial moderado.", "Baixo": "Pouco desenvolvimento ou comunidade pessimista."}[label], pts, available=True)


# ------------------------------------------------------------------ previsões
def forecasts_agent(fd: dict | None, asset_type: str, now_ts: float | None = None) -> dict:
    """O que os profissionais seguem para antecipar o preço: revisões das estimativas de lucro, surpresas nos
    resultados, subidas e cortes de recomendação recentes, compras/vendas dos administradores, próximos resultados."""
    import time as _time

    name, task = "Previsões", "Segue as previsões: revisões de estimativas, surpresas nos resultados, mudanças de recomendação e administradores"
    if asset_type == "crypto" or not fd:
        return _op("forecasts", name, task, "Sem dados", "neutral", 0,
                   "Não há previsões de analistas para criptomoedas." if asset_type == "crypto" else "Não há dados de previsões.", available=False)
    parts, pts = [], []
    rev = fd.get("eps_rev30_+1y") if fd.get("eps_rev30_+1y") is not None else fd.get("eps_rev30_0y")
    rev90 = fd.get("eps_rev90_+1y") if fd.get("eps_rev90_+1y") is not None else fd.get("eps_rev90_0y")
    if rev is not None or rev90 is not None:
        r30, r90 = rev or 0, rev90 or 0
        sc = clamp((1 if r30 > 3 else 0.5 if r30 > 1 else -0.5 if r30 < -1 else 0) * 0.6
                   + (1 if r90 > 6 else 0.5 if r90 > 2 else -0.5 if r90 < -2 else 0) * 0.4 + (-1 if r30 < -3 else 0) * 0.4, -1, 1)
        parts.append((sc, 0.4))
        pts.append(f"Os analistas {'subiram' if r90 >= 0 else 'baixaram'} as estimativas de lucro em {_n(abs(r90), 1)}% nos últimos 90 dias"
                   + (f" ({_f(r30, 1)}% no último mês)." if rev is not None else "."))
    sur = fd.get("surprises") or []
    if sur:
        beats = sum(1 for x in sur if x > 0)
        sc = {4: 0.8, 3: 0.4, 2: 0.0}.get(beats, -0.6)
        parts.append((sc, 0.25))
        pts.append(f"Nos últimos {len(sur)} trimestres, os lucros ficaram acima do esperado {beats} vez{'es' if beats != 1 else ''} "
                   f"(em média {_f(sum(sur) / len(sur), 1)}% face à previsão).")
    up, down = fd.get("upgrades_90d"), fd.get("downgrades_90d")
    if up is not None and down is not None and (up + down) > 0:
        sc = clamp((up - down) / (up + down) * min(1.0, (up + down) / 3), -1, 1)
        parts.append((sc, 0.25))
        firms = ", ".join(f"{c['firm']} ({'subiu' if c['action'] == 'up' else 'cortou'})" for c in (fd.get("last_changes") or [])[:3])
        pts.append(f"Nos últimos 90 dias: {up} subida{'s' if up != 1 else ''} e {down} corte{'s' if down != 1 else ''} de recomendação"
                   + (f" — {firms}." if firms else "."))
    elif up is not None:
        pts.append("Nenhuma mudança de recomendação nos últimos 90 dias.")
    b, sl = fd.get("insider_buys"), fd.get("insider_sells")
    if b is not None and sl is not None and (b + sl) > 0:
        sc = clamp((b - sl) / (b + sl) * 0.6, -0.6, 0.6)
        parts.append((sc, 0.1))
        pts.append(f"Administradores da empresa nos últimos 6 meses: {b} compra{'s' if b != 1 else ''} e {sl} venda{'s' if sl != 1 else ''}.")
    ne = fd.get("next_earnings")
    now_ts = now_ts or _time.time()
    if ne and ne > now_ts:
        days = int((ne - now_ts) // 86400)
        pts.append(f"Próximos resultados daqui a {days} dia{'s' if days != 1 else ''}" + (": o preço pode mexer muito nesse dia." if days <= 14 else "."))
    if not parts:
        return _op("forecasts", name, task, "Sem dados", "neutral", 0, "Não há previsões suficientes.", pts, available=False)
    s = clamp(100 * sum(a * w for a, w in parts) / sum(w for _, w in parts), -100, 100)
    label = "Positivas" if s >= 25 else "Negativas" if s <= -20 else "Neutras"
    tone = "pos" if s >= 25 else "neg" if s <= -20 else "neutral"
    summary = {"Positivas": "As previsões estão a melhorar: estimativas a subir, resultados acima do esperado ou recomendações a subir.",
               "Neutras": "Previsões estáveis: sem revisões nem mudanças de recomendação que mudem a conclusão.",
               "Negativas": "As previsões estão a piorar: estimativas a descer, resultados abaixo do esperado ou cortes de recomendação."}[label]
    return _op("forecasts", name, task, label, tone, s, summary, pts, available=True)


# ------------------------------------------------------------------ 3. gráfico
def chart_agent(f: dict) -> dict:
    """Análise técnica completa (como um analista técnico): tendência de longo e médio prazo, força da tendência,
    momento, volume, sobrecompra/sobrevenda e suportes/resistências. Usa o histórico, não só o preço de hoje."""
    name, task = "Gráfico", "Análise técnica: tendências, médias, RSI, MACD, ADX, Bollinger, volume, suportes e resistências"
    if (f.get("bars") or 0) < 60:
        return _op("chart", name, task, "Sem histórico", "neutral", 0, "Ainda não há histórico de preços suficiente para a análise técnica.", available=False)
    s, pts = 0.0, []
    # 1. tendência de longo prazo (35)
    if f.get("dist200") is not None:
        up = f["dist200"] > 0
        s += 15 if up else -15
        pts.append(f"Longo prazo: preço {'acima' if up else 'abaixo'} da média de 200 dias ({_f(f['dist200'])}%) — tendência de {'subida' if up else 'descida'}.")
    if f.get("golden") is not None:
        s += 10 if f["golden"] else -10
        if f.get("cross_recent"):
            pts.append("Cruzamento recente da média de 50 dias " + ("para cima da de 200 (\"cruz dourada\", sinal positivo)." if f["golden"] else "para baixo da de 200 (\"cruz da morte\", sinal negativo)."))
    if f.get("sma200_slope") is not None:
        s += clamp(f["sma200_slope"] * 2, -10, 10)
    # 2. tendência de médio prazo e força (20)
    if f.get("dist50") is not None:
        s += 10 if f["dist50"] > 0 else -10
        pts.append(f"Médio prazo: preço {'acima' if f['dist50'] > 0 else 'abaixo'} da média de 50 dias ({_f(f['dist50'])}%).")
    if f.get("dist20") is not None:
        s += 5 if f["dist20"] > 0 else -5
    if f.get("adx") is not None:
        strong = f["adx"] >= 25
        dir_up = f["pdi"] > f["mdi"]
        if strong:
            s += 5 if dir_up else -5
        pts.append(f"Força da tendência (ADX {_n(f['adx'])}): {'forte' if strong else 'fraca'}, com {'compradores' if dir_up else 'vendedores'} a dominar.")
    # 3. momento (25)
    if f.get("roc6m") is not None:
        s += clamp(f["roc6m"] / 2, -10, 10)
    if f.get("roc3m") is not None:
        s += clamp(f["roc3m"] / 2, -7, 7)
    mv = [x for x in ((f.get("roc1m"), "1 mês"), (f.get("roc3m"), "3 meses"), (f.get("roc6m"), "6 meses"), (f.get("roc12m"), "12 meses")) if x[0] is not None]
    if mv:
        pts.append("Variação: " + ", ".join(f"{_f(v_)}% em {k}" for v_, k in mv) + ".")
    h, hp = f.get("macd_hist"), f.get("macd_hist_prev")
    if h is not None and hp is not None:
        if h > 0 and h >= hp:
            s += 8
        elif h < 0 and h <= hp:
            s -= 8
        if f.get("macd_cross_up"):
            pts.append("MACD acabou de cruzar para cima (sinal de compra técnico).")
        elif f.get("macd_cross_down"):
            pts.append("MACD acabou de cruzar para baixo (sinal de venda técnico).")
        else:
            pts.append(f"MACD {'positivo' if h > 0 else 'negativo'} e a {'ganhar' if abs(h) >= abs(hp) else 'perder'} força.")
    # 4. volume (10)
    if f.get("obv_trend") is not None:
        ob = f["obv_trend"]
        s += clamp(ob * 10, -10, 10)
        pt = f.get("price_trend20") or 0
        if (ob > 0.15) != (pt > 0) and abs(ob) > 0.15:
            pts.append("Divergência de volume: o dinheiro está a " + ("entrar apesar da queda do preço (positivo)." if ob > 0 else "sair apesar da subida do preço (negativo)."))
        else:
            pts.append(f"Volume (OBV): dinheiro a {'entrar' if ob > 0 else 'sair'} nas últimas 4 semanas.")
    # 5. sobrecompra / sobrevenda (10)
    r = f.get("rsi")
    if r is not None:
        if r >= 75:
            s -= 8
            pts.append(f"RSI {_n(r)}: sobrecomprado, pode corrigir no curto prazo.")
        elif r <= 25:
            s += 8
            pts.append(f"RSI {_n(r)}: sobrevendido, pode recuperar no curto prazo.")
        else:
            pts.append(f"RSI {_n(r)}: {'sem excessos' if 35 <= r <= 65 else 'perto de sobrecompra' if r > 65 else 'perto de sobrevenda'}.")
    if f.get("boll_b") is not None:
        b = f["boll_b"]
        s += -4 if b > 1 else 4 if b < 0 else 0
        if b > 1 or b < 0:
            pts.append(f"Preço {'acima da banda superior' if b > 1 else 'abaixo da banda inferior'} de Bollinger (movimento esticado).")
    if f.get("stoch_k") is not None:
        k = f["stoch_k"]
        s += -3 if k > 85 else 3 if k < 15 else 0
    # 6. níveis (bónus)
    if f.get("from_high52") is not None:
        pts.append(f"{_f(f['from_high52'])}% face ao máximo de 52 semanas e {_f(f['from_low52'])}% face ao mínimo.")
        if f["from_high52"] > -2:
            s += 5
    if f.get("support") and f.get("price"):
        if f["price"] < f["support"]:
            s -= 5
            pts.append(f"Perdeu o suporte dos últimos 3 meses ({_n(f['support'], 2)}).")
        elif f.get("resistance") and f["price"] > f["resistance"]:
            s += 5
            pts.append(f"Rompeu a resistência dos últimos 3 meses ({_n(f['resistance'], 2)}).")
        else:
            pts.append(f"Entre o suporte de {_n(f['support'], 2)} e a resistência de {_n(f['resistance'], 2)} dos últimos 3 meses.")
    if f.get("atr_pct") is not None:
        pts.append(f"Oscilação diária típica (ATR): {_n(f['atr_pct'], 1)}% do preço.")
    s = clamp(s, -100, 100)
    if s >= 45:
        label, tone, summary = "Subida forte", "pos", "Gráfico claramente positivo: tendência de subida a longo e médio prazo, com momento a favor."
    elif s >= 15:
        label, tone, summary = "Subida", "pos", "Gráfico positivo, mas sem todos os indicadores a favor."
    elif s > -15:
        label, tone, summary = "Lateral", "neutral", "Gráfico sem tendência clara: indicadores divididos."
    elif s > -45:
        label, tone, summary = "Descida", "neg", "Gráfico negativo, mas sem todos os indicadores contra."
    else:
        label, tone, summary = "Descida forte", "neg", "Gráfico claramente negativo: tendência de descida a longo e médio prazo."
    return _op("chart", name, task, label, tone, s, summary, pts, available=True)


# ------------------------------------------------------------------ risco
def risk_agent(f: dict, price: float | None, asset_type: str, data_quality: float, direction: float = 0.0, fd: dict | None = None) -> dict:
    """Risco do investimento: volatilidade, ações de cêntimos, prejuízos, dívida e dados incompletos."""
    r, pts = 0.0, []
    va = f.get("vol_ann")
    if va is not None:
        r += clamp((va - 15) / 70, 0, 1) * 45
        pts.append(f"O preço oscila {_n(va)}% por ano ({'muito' if va > 80 else 'bastante' if va > 45 else 'pouco'}).")
    if asset_type != "crypto" and price is not None and price < 1:
        r += 35
        pts.append("Ação de cêntimos (abaixo de 1 US$): muito especulativa.")
    if fd and asset_type != "crypto":
        if (fd.get("profit_margin") or 0) < 0:
            r += 15
            pts.append("A empresa está a dar prejuízo.")
        if (fd.get("debt_to_equity") or 0) > 3 and (fd.get("sector") or "") not in ("Financial Services", "Real Estate"):
            r += 10
            pts.append("Dívida muito alta.")
        if (fd.get("free_cashflow") or 0) < 0:
            r += 5
            pts.append("Está a gastar mais dinheiro do que gera.")
    if fd and fd.get("next_earnings"):
        import time as _time

        days = (fd["next_earnings"] - _time.time()) / 86400
        if 0 <= days <= 7:
            r += 10
            pts.append(f"Apresenta resultados daqui a {int(days)} dia{'s' if int(days) != 1 else ''}: o preço pode mexer muito.")
    if data_quality < 45:
        r += 15
        pts.append("Dados incompletos.")
    r = clamp(r, 0, 100)
    label = "Muito alto" if r >= 75 else "Alto" if r >= 55 else "Moderado" if r >= 30 else "Baixo"
    tone = "neg" if r >= 75 else "warn" if r >= 55 else "neutral" if r >= 30 else "pos"
    summary = f"Risco {label.lower()}." + (f" {pts[0]}" if pts else "")
    return _op("risk", "Risco", "Mede o risco do investimento", label, tone, r, summary, pts, veto=r >= 75)


# ------------------------------------------------------------------ 5. mercado
def market_agent(mf: dict | None, asset_type: str, macro: dict | None = None) -> dict:
    """Contexto geral: tendência do S&P 500 (ações) ou do Bitcoin (cripto), índice do medo (VIX) ou de
    medo/ganância das cripto e peso do Bitcoin. Pesa pouco: o mercado ajuda ou dificulta, não decide."""
    ref = "Bitcoin" if asset_type == "crypto" else "mercado americano"
    name, task = "Mercado", f"Lê o mercado em geral ({ref}, {'medo/ganância' if asset_type == 'crypto' else 'índice do medo VIX'})"
    macro = macro or {}
    s, pts = 0.0, []
    if mf and (mf.get("bars") or 0) >= 60:
        if mf.get("dist200") is not None:
            s += 25 if mf["dist200"] > 0 else -25
            pts.append(f"{ref} {'acima' if mf['dist200'] > 0 else 'abaixo'} da média de 200 dias ({_f(mf['dist200'])}%): tendência de longo prazo {'positiva' if mf['dist200'] > 0 else 'negativa'}.")
        if mf.get("dist50") is not None:
            s += 15 if mf["dist50"] > 0 else -15
        if mf.get("roc1m") is not None:
            s += clamp(mf["roc1m"] * 3, -20, 20)
            pts.append(f"{ref}: {_f(mf['roc1m'])}% no último mês.")
    if asset_type != "crypto" and macro.get("vix") is not None:
        v = macro["vix"]
        s += 15 if v < 15 else 5 if v < 20 else -5 if v < 25 else -15 if v < 30 else -25
        lvl = "calma" if v < 15 else "normal" if v < 20 else "nervosismo" if v < 25 else "medo" if v < 30 else "pânico"
        pts.append(f"Índice do medo (VIX) em {_n(v, 1)}: {lvl} nos mercados" + (f" ({_f(macro['vix_5d'], 1)} pontos numa semana)." if macro.get("vix_5d") is not None else "."))
    if asset_type == "crypto" and macro.get("fng") is not None:
        g = macro["fng"]
        word = "medo extremo" if g < 25 else "medo" if g < 45 else "neutro" if g <= 55 else "ganância" if g <= 75 else "ganância extrema"
        s += 10 if g < 20 else -10 if g > 80 else 0  # extremos costumam inverter
        pts.append(f"Índice de medo/ganância das cripto: {g} ({word})" + (" — historicamente, o medo extremo tem sido boa altura para entrar a longo prazo." if g < 20 else "."))
        if macro.get("btc_dominance") is not None:
            pts.append(f"O Bitcoin vale {_n(macro['btc_dominance'], 1)}% de todo o mercado cripto.")
    if not pts:
        return _op("market", name, task, "Sem dados", "neutral", 0, f"Sem dados suficientes do {ref}.", available=False)
    s = clamp(s, -100, 100)
    label = "Favorável" if s >= 30 else "Desfavorável" if s <= -30 else "Neutro"
    tone = "pos" if s >= 30 else "neg" if s <= -30 else "neutral"
    summary = {"Favorável": "O mercado em geral está a ajudar.", "Neutro": "O mercado em geral não ajuda nem atrapalha.",
               "Desfavorável": "O mercado em geral está a atrapalhar: muitos ativos caem juntos nestas fases."}[label]
    return _op("market", name, task, label, tone, s, summary, pts, available=True)


def insiders_agent(d: dict | None, asset_type: str) -> dict:
    """Gestores e administradores a comprar ou vender ações da própria empresa (formulário 4 da SEC, últimos 90 dias)."""
    name, task = "Gestores", "Vê se quem gere a empresa está a comprar ou a vender ações com o próprio dinheiro"
    if asset_type == "crypto" or not d or not d.get("available"):
        return _op("insiders", name, task, "Sem dados", "neutral", 0, "Só há estes dados para empresas dos EUA.", available=False)
    b, bv, sl, sv = d.get("buyers") or 0, d.get("buy_value") or 0, d.get("sellers") or 0, d.get("sell_value") or 0
    pts = []
    if b:
        s = 55 if b >= 2 else 45 if bv >= 100_000 else 30
        who = f" (o maior: {d['top_buyer']}{', ' + d['top_buyer_role'] if d.get('top_buyer_role') else ''})" if d.get("top_buyer") else ""
        pts.append(f"{b} gestor{'es' if b > 1 else ''} comprou{'ram' if b > 1 else ''} ações em bolsa nos últimos 90 dias, cerca de {_money(bv)}{who}.")
        label, tone = "A comprar", "pos"
        summary = "Quem gere a empresa está a comprar ações com o próprio dinheiro: costuma ser bom sinal."
    elif sl >= 3 and sv >= 5_000_000:
        s, label, tone = -20, "A vender muito", "neg"
        pts.append(f"{sl} gestores venderam cerca de {_money(sv)} em ações nos últimos 90 dias, sem nenhuma compra.")
        summary = "Vários gestores a vender e nenhum a comprar. Pesa pouco: muitas vendas são planeadas ou para pagar impostos."
    else:
        s, label, tone = 0, "Sem sinal", "neutral"
        if sl:
            pts.append(f"{sl} gestor{'es' if sl > 1 else ''} vend{'eram' if sl > 1 else 'eu'} cerca de {_money(sv)}; vendas pequenas ou habituais não contam.")
        summary = "Sem compras dos gestores nos últimos 90 dias."
    return _op("insiders", name, task, label, tone, s, summary, pts, available=True)


def derivatives_agent(d: dict | None, asset_type: str) -> dict:
    """Posicionamento nos futuros de cripto: financiamento, contratos abertos e contas compradas/vendidas."""
    name, task = "Futuros", "Lê como os investidores estão posicionados nos futuros (Binance/OKX)"
    if asset_type != "crypto" or not d or not d.get("available"):
        return _op("derivatives", name, task, "Sem dados", "neutral", 0, "Esta moeda não tem futuros com dados públicos.", available=False)
    s, pts = 0.0, []
    f3 = d.get("funding_3d") or 0.0
    pct8 = f3 * 100
    if f3 > 0.0005:
        s -= 30
        pts.append(f"Quem aposta na subida paga muito para manter a posição ({_f(pct8, 3)}% a cada 8 h): excesso de otimismo, quedas bruscas mais prováveis.")
    elif f3 > 0.0002:
        s -= 10
        pts.append(f"Financiamento um pouco alto ({_f(pct8, 3)}% a cada 8 h): otimismo acima do normal.")
    elif f3 < -0.0002:
        s += 20
        pts.append(f"Quem aposta na descida está a pagar ({_f(pct8, 3)}% a cada 8 h): pessimismo em excesso, o que costuma anteceder subidas rápidas.")
    else:
        pts.append(f"Financiamento normal ({_f(pct8, 3)}% a cada 8 h): sem excessos.")
    ls = d.get("long_short")
    if ls is not None:
        if ls > 3:
            s -= 15
            pts.append(f"{_f(d.get('long_pct') or 0, 0)}% das contas estão a apostar na subida: a multidão está toda do mesmo lado.")
        elif ls < 0.8:
            s += 10
            pts.append(f"Só {_f(d.get('long_pct') or 0, 0)}% das contas apostam na subida: pessimismo generalizado.")
    oi, pc = d.get("oi_chg"), d.get("price_chg")
    if oi is not None and pc is not None and abs(oi) >= 10:
        if oi > 0 and pc > 0:
            s += 15
            pts.append(f"Entrou dinheiro novo nos futuros na última semana ({_f(oi, 0)}% mais contratos) com o preço a subir: confirma a subida.")
        elif oi > 0 and pc < 0:
            s -= 20
            pts.append(f"Mais {_f(oi, 0)}% de contratos numa semana com o preço a cair: há quem esteja a apostar forte na descida.")
        else:
            pts.append(f"{_f(abs(oi), 0)}% menos contratos numa semana: as apostas estão a ser fechadas.")
    s = clamp(s, -100, 100)
    label = "Equilibrado" if abs(s) < 15 else ("Excesso de otimismo" if s < 0 and f3 > 0.0002 else "Pressão vendedora" if s < 0 else "A favor")
    tone = "pos" if s >= 15 else "neg" if s <= -15 else "neutral"
    summary = {"pos": "O posicionamento nos futuros ajuda a subida.", "neg": "O posicionamento nos futuros pede cautela.",
               "neutral": "Os futuros não mostram excessos."}[tone]
    return _op("derivatives", name, task, label, tone, s, summary, pts, available=True, source=d.get("source"))


def experts_agent(d: dict | None, asset_type: str) -> dict:
    """Opiniões das casas de análise que mais acertam (medidas pela app) e movimentos dos grandes investidores (13F)."""
    from datetime import datetime as _dt, timezone as _tz

    name, task = "Os melhores", "Casas de análise que mais acertam e grandes investidores (Buffett, Druckenmiller, Tepper…)"
    if asset_type == "crypto" or not d or not d.get("available") or (not d.get("calls") and not d.get("investors")):
        why = "Não há casas de análise nem grandes investidores com dados públicos para criptomoedas." if asset_type == "crypto" else \
              "Nenhuma das casas de análise que mais acertam nem dos grandes investidores mexeu neste ativo recentemente."
        return _op("experts", name, task, "Sem opiniões", "neutral", 0, why, available=False)
    s, pts = 0.0, []
    for c in d.get("calls") or []:
        w = 18 + (c["score"] - 0.5) * 60  # casas mais certeiras pesam mais (≈ 22 a 30)
        s += w * c["dir"]
        when = _dt.fromtimestamp(c["at"], tz=_tz.utc).strftime("%d/%m")
        verb = {"up": "subiu a recomendação para", "down": "desceu a recomendação para", "init": "começou a seguir com"}.get(c["action"], "manteve")
        pts.append(f"{c['firm']} {verb} {c.get('to') or '—'} a {when}. Esta casa acertou {_f(c['rate'], 0)}% das {c['n']} mudanças que a app mediu.")
    for v in d.get("investors") or []:
        w = {"new": 20, "add": 12, "cut": -10, "sold": -18}[v["kind"]]
        s += w
        verb = {"new": "abriu uma posição", "add": "reforçou a posição", "cut": "reduziu a posição", "sold": "vendeu toda a posição"}[v["kind"]]
        extra = f" (agora {_f(v['weight'], 1)}% da carteira dele)" if v.get("weight") and v["kind"] in ("new", "add") else ""
        pts.append(f"{v['manager']} ({v['fund']}) {verb} no trimestre até {v['period'][8:10]}/{v['period'][5:7]}{extra}.")
    s = clamp(s, -60, 60)
    tone = "pos" if s >= 15 else "neg" if s <= -15 else "neutral"
    label = {"pos": "A favor", "neg": "Contra", "neutral": "Divididos"}[tone]
    summary = {"pos": "Os analistas mais certeiros e/ou grandes investidores estão a apostar neste ativo.",
               "neg": "Os analistas mais certeiros e/ou grandes investidores estão a afastar-se deste ativo.",
               "neutral": "As opiniões dos melhores estão divididas."}[tone]
    return _op("experts", name, task, label, tone, s, summary, pts, available=True)


# ------------------------------------------------------------------ coordenador
def value_phrase(v: dict, asset_type: str) -> str:
    what = "rede" if asset_type == "crypto" else "empresa"
    return {"Boa empresa": "empresa sólida", "Sólida": "rede sólida", "Razoável": f"{what} razoável",
            "Fraca": f"{what} fraca"}.get(v.get("label"), f"sem dados da {what}")


def pot_phrase(p: dict) -> str:
    return {"Alto": "potencial alto", "Moderado": "potencial moderado", "Baixo": "potencial baixo"}.get(p.get("label"), "sem dados de potencial")


# pesos de cada pilar na opinião conjunta (m4.0); sem dados, o peso é repartido pelos outros
WEIGHTS = {"news": 0.30, "value": 0.20, "potential": 0.15, "forecasts": 0.10, "chart": 0.15, "market": 0.10,
           "insiders": 0.08, "derivatives": 0.08, "experts": 0.05}
MAIN = ("news", "value", "potential", "forecasts", "chart")  # o mercado ajuda ou dificulta, mas não conta para a maioria


def composite(scores: dict[str, float | None], weights: dict[str, float] | None = None) -> float:
    """Opinião conjunta (−100..100) com os pesos de WEIGHTS (ou os aprendidos com os resultados)."""
    w = weights or WEIGHTS
    parts = [(v, w.get(k, WEIGHTS[k])) for k, v in scores.items() if v is not None and k in WEIGHTS]
    return sum(a * w for a, w in parts) / sum(w for _, w in parts) if parts else 0.0


def coordinate(result: dict, llm: dict | None, feats: dict, market_feats: dict | None, asset_type: str,
               price: float | None, stats: dict, n_arts: int, t: dict, max_confidence: float | None = None,
               fund: dict | None = None, tech: dict | None = None, macro: dict | None = None,
               weights: dict[str, float] | None = None, now_ts: float | None = None, extra: dict | None = None,
               rules: dict[str, int] | None = None, state_rules: dict | None = None) -> dict:
    """Junta as opiniões de todos os agentes e decide (BUY, SELL ou HOLD), como um investidor que pesa tudo:
    notícias, valor, potencial, previsões, gráfico e mercado. Um sinal forte exige a maioria a favor."""
    news = news_agent(result, llm, t, n_arts)
    ver = verifier_agent(result, llm, stats)
    value = value_agent(fund, asset_type)
    pot = potential_agent(fund, asset_type, price)
    fc = forecasts_agent(fund, asset_type)
    chart = chart_agent(tech if tech is not None else feats)
    mkt = market_agent(market_feats, asset_type, macro)
    ins = insiders_agent((extra or {}).get("insiders"), asset_type)
    der = derivatives_agent((extra or {}).get("derivatives"), asset_type)
    exp = experts_agent((extra or {}).get("experts"), asset_type)
    risk = risk_agent(feats, price, asset_type, result["components"].get("data_quality", 100), fd=fund)
    # força relativa: o ativo está a portar-se melhor ou pior do que o mercado nos últimos 3 meses?
    tf = tech if tech is not None else feats
    rs = None
    if chart.get("available", True) and tf.get("roc3m") is not None and market_feats and market_feats.get("roc3m") is not None:
        rs = tf["roc3m"] - market_feats["roc3m"]
        ref = "Bitcoin" if asset_type == "crypto" else "mercado americano"
        if abs(rs) >= 0.5:
            chart = dict(chart)
            chart["score"] = clamp(chart["score"] + clamp(rs * 0.5, -10, 10), -100, 100)
            chart["points"] = list(chart.get("points") or []) + [
                f"Últimos 3 meses: {_f(tf['roc3m'])}% contra {_f(market_feats['roc3m'])}% do {ref} — "
                + ("mais forte do que o mercado." if rs > 0 else "mais fraco do que o mercado.")]
    # notícias: só contam com o seu valor total se o Verificador as confirmar
    news_score = result["direction"] * (1.0 if ver["ok"] else 0.5)
    scores = {"news": news_score if n_arts else None,
              "value": value["score"] if value.get("available") else None,
              "potential": pot["score"] if pot.get("available") else None,
              "forecasts": fc["score"] if fc.get("available") else None,
              "chart": chart["score"] if chart.get("available", True) and (tech or feats).get("bars", 0) >= 60 else None,
              "market": mkt["score"] if mkt.get("available") else None,
              "insiders": ins["score"] if ins.get("available") else None,
              "derivatives": der["score"] if der.get("available") else None,
              "experts": exp["score"] if exp.get("available") else None}
    comp = composite(scores, weights)
    sign = 1 if comp > 0 else -1
    have = [k for k in MAIN if scores.get(k) is not None]
    pro = [k for k in have if scores[k] * sign >= 20]
    con = [k for k in have if scores[k] * sign <= -45]
    final, why = "HOLD", ""
    need = 3 if len(have) >= 4 else max(2, len(have) - 1)
    if risk["veto"]:
        why = "O risco é muito alto para recomendar."
    elif abs(comp) < 20 + _strict(rules, asset_type, sign, scores.get("market")):
        why = ("Somando todas as análises, o saldo não é claro o suficiente para um sinal forte."
               + (" A app está a ser mais exigente aqui, porque este tipo de recomendação tem falhado." if _strict(rules, asset_type, sign, scores.get("market")) > 0 and abs(comp) >= 20 else ""))
    elif len(pro) < need:
        why = f"Só {len(pro)} de {len(have)} análises apontam no mesmo sentido: falta maioria para um sinal forte."
    elif con:
        why = f"A maioria aponta para {'comprar' if sign > 0 else 'vender'}, mas {_join([AGENT_NAMES[k] for k in con])} aponta{'m' if len(con) > 1 else ''} claramente no sentido contrário."
    elif sign > 0 and news["vote"] == "SELL":
        why = "As notícias confirmadas são negativas: não há sinal forte de compra até isso mudar."
    elif sign < 0 and news["vote"] == "BUY":
        why = "As notícias confirmadas são positivas: não há sinal forte de venda até isso mudar."
    else:
        final = "BUY" if sign > 0 else "SELL"
    guard = None
    if final != "HOLD":
        guard, gwhy = _guards(final, comp, scores, rs, fund, asset_type, now_ts)
        if guard:
            final, why = "HOLD", gwhy
    if final != "HOLD":  # regras aprendidas com os resultados reais, pelo estado do preço (calibration.learn_states)
        from .calibration import price_state, state_blocked

        stt = price_state(feats, asset_type)
        if state_blocked(None, f"{asset_type}:{final}:{stt}", state_rules or {}):
            guard = f"state_{stt}"
            why = ("Já caiu muito nos últimos dias. Nos resultados reais da app, avisos de venda depois de quedas assim "
                   "falharam a maior parte das vezes (o preço costuma recuperar): não comprar, mas também não vender à pressa."
                   if final == "SELL" else
                   "Subiu muito depressa. Nos resultados reais da app, compras depois de subidas assim falharam a maior parte "
                   "das vezes: melhor esperar por um recuo.")
            final = "HOLD"
    out = dict(result)
    out["components"] = dict(result["components"])
    # confiança: maioria, dados disponíveis e confirmação das notícias (não calibrada: a taxa real está em Resultados)
    agree = len([k for k in have if scores[k] * sign >= 20])
    conf = 30 + 7 * agree + 3 * len(have) + (8 if ver["ok"] and news["vote"] in ("BUY", "SELL") else 0) - max(0.0, risk["score"] - 50) * 0.3
    conf = min(conf, 70.0 if final != "HOLD" else 50.0)
    if max_confidence is not None:
        conf = min(conf, max(max_confidence, 70.0))
    conf = clamp(conf, 0, 100)
    if final == "SELL" and asset_type == "stock" and conf < 65:  # vendas de ações com pouca confiança falharam quase sempre
        final, guard = "HOLD", "low_conf_sell"
        why = "Há sinais de venda, mas sem confiança suficiente: nos resultados reais, avisos de venda assim falharam. Fica a vigiar."
        conf = min(conf, 50.0)
    score = clamp(abs(comp), 0, 100)
    word = {"BUY": "comprar", "SELL": "vender"}.get(final)
    if final != "HOLD":
        why = f"{len(pro)} de {len(have)} análises a favor de {word} (" + _join([AGENT_NAMES[k] for k in pro]) + f"); opinião conjunta {_f(comp, 0)} em 100."
    out.update(signal=final, confidence=round(conf, 1), score=round(score, 1), direction=round(comp, 1),
               rank_score=round(score * t[f"type_weight_{final.lower()}"], 2))
    from .scoring import confidence_label

    out["confidence_label"] = confidence_label(conf)
    coord = _op("coordinator", "Coordenador", "Junta as opiniões de todos os agentes e decide", {"BUY": "Comprar", "SELL": "Vender", "HOLD": "Manter"}[final],
                {"BUY": "pos", "SELL": "neg", "HOLD": "neutral"}[final], comp, why)
    out["agents"] = [news, ver, value, pot, fc, chart, mkt] + [a for a in (ins, der, exp) if a.get("available")] + [risk, coord]
    out["coordinator_reason"] = why
    out["components"].update(composite=round(comp, 1), news_score=scores["news"], value_score=scores["value"],
                             potential_score=scores["potential"], forecasts_score=scores["forecasts"],
                             chart_score=scores["chart"], market_score=scores["market"], risk_agent=risk["score"],
                             insiders_score=scores["insiders"], derivatives_score=scores["derivatives"], experts_score=scores["experts"],
                             pillars_for=pro, pillars_available=have, guard=guard,
                             relative_strength=round(rs, 1) if rs is not None else None,
                             weights="learned" if weights else "base")
    return out


def _strict(rules: dict | None, asset_type: str, sign: int, market: float | None) -> int:
    """Exigência extra aprendida: por tipo e sentido, e por tipo, sentido e estado do mercado (fica a maior)."""
    if not rules:
        return 0
    side = "BUY" if sign > 0 else "SELL"
    regime = "down" if market is not None and market <= -30 else "up" if market is not None and market >= 30 else "flat"
    return max(rules.get(f"{asset_type}:{side}", 0), rules.get(f"{asset_type}:{side}:{regime}", 0))


def _guards(final: str, comp: float, scores: dict, rs: float | None, fund: dict | None, asset_type: str,
            now_ts: float | None) -> tuple[str | None, str]:
    """Filtros de prudência depois da maioria: evitam as compras e vendas que mais falham.
    1) gráfico claramente contra; 2) mercado a cair e o ativo ainda mais fraco; 3) resultados trimestrais à porta."""
    import time as _time

    ch, mk = scores.get("chart"), scores.get("market")
    if final == "BUY":
        if ch is not None and ch <= -30:
            return "chart", "As outras análises são boas, mas o gráfico está a cair com força. A app espera que pare de cair antes de comprar."
        # mercado a cair: não bloqueia (nos dados reais, bloquear não ajudou), mas o plano compra metade (strategy.py);
        # só bloqueia se o ativo estiver a cair ainda mais do que o mercado
        if mk is not None and mk <= -30 and rs is not None and rs <= -10 and comp < 40:
            return "market", ("O mercado em geral está a cair e este ativo está a cair ainda mais do que ele. "
                              "Nestas fases só passam compras muito fortes.")
        ne = (fund or {}).get("next_earnings")
        if asset_type != "crypto" and ne:
            days = (ne - (now_ts or _time.time())) / 86400
            if 0 <= days <= 4:
                return "earnings", f"Apresenta resultados daqui a {max(1, round(days))} dia(s): o preço pode saltar muito para qualquer lado. Melhor esperar pelos números."
    if final == "SELL" and ch is not None and ch >= 30:
        return "chart", "As notícias são más, mas o gráfico continua a subir com força. Ainda não é sinal de venda."
    return None, ""


AGENT_NAMES = {"news": "notícias", "value": "valor", "potential": "potencial", "forecasts": "previsões", "chart": "gráfico", "market": "mercado",
               "insiders": "gestores", "derivatives": "futuros", "experts": "os melhores"}


def _join(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " e " + xs[-1] if xs else ""
