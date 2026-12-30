"""Os temas que mais pesam no mercado agora, em poucas linhas e em português.

Lê as notícias das últimas horas (todas, não só as de empresas), junta-as por tema (juros, inflação, tarifas,
petróleo, geopolítica, IA, cripto…) e pelos acontecimentos mais citados de empresas, e escreve uma linha por tema,
ordenada por quantas fontes diferentes e credíveis falam disso. Sem tradução automática: cada tema tem frases
próprias em português, escolhidas pelo sentido das notícias (a subir / a descer / em foco).
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Asset, NewsArticle, utcnow
from .local_ai import PHRASES, classify_headline, short_name
from .news import credibility
from .universe import CRYPTO

UP = re.compile(r"\b(rise|rises|rising|rose|surge[sd]?|jump(s|ed)?|gain(s|ed)?|rall(y|ies|ied)|soar(s|ed)?|climb(s|ed)?|record high|all-time high|higher|boost(s|ed)?|rebound(s|ed)?)\b", re.I)
DOWN = re.compile(r"\b(fall|falls|falling|fell|drop(s|ped)?|slump(s|ed)?|plunge[sd]?|tumble[sd]?|slide[sd]?|sink(s)?|sank|lower|decline[sd]?|sell-?off|rout|crash(es|ed)?|slip(s|ped)?)\b", re.I)

# (chave, rótulo, padrão, frases {sinal: texto}, sinal_pela_subida)  sinal_pela_subida: o que "subir" significa para o mercado
THEMES = [
    ("fed", "Juros nos EUA", r"\bfed\b|federal reserve|powell|\bfomc\b|rate cut|rate hike|interest rates?",
     {"cut": "cresce a expectativa de que a Reserva Federal corte os juros", "hike": "a Reserva Federal admite manter os juros altos mais tempo",
      "=": "as atenções estão na Reserva Federal e nos próximos passos dos juros"}),
    ("ecb", "Juros na Europa", r"\becb\b|lagarde|european central bank|eurozone rates",
     {"cut": "o BCE pode voltar a baixar os juros", "hike": "o BCE resiste a baixar os juros", "=": "o Banco Central Europeu está em foco"}),
    ("inflation", "Inflação", r"inflation|\bcpi\b|\bpce\b|consumer prices",
     {"+": "a inflação veio acima do esperado, o que pressiona os juros e as bolsas", "-": "a inflação está a abrandar, o que anima os mercados",
      "=": "os números da inflação estão a ser seguidos de perto"}),
    ("jobs", "Emprego nos EUA", r"jobs report|payrolls|unemployment|jobless claims|labor market",
     {"+": "o mercado de trabalho continua forte", "-": "sinais de arrefecimento no emprego", "=": "os dados do emprego estão em foco"}),
    ("trade", "Tarifas e comércio", r"tariffs?|trade war|trade deal|trade talks|export controls?|sanctions?",
     {"deal": "há avanços nas negociações comerciais", "+": "novas tarifas ou restrições ao comércio preocupam os mercados",
      "=": "as tarifas e o comércio internacional continuam a pesar"}),
    ("china", "China", r"\bchina\b|chinese economy|beijing|\byuan\b",
     {"+": "sinais de recuperação da economia chinesa", "-": "a economia chinesa continua fraca", "=": "notícias da China mexem com os mercados"}),
    ("oil", "Petróleo", r"\boil\b|\bopec\b|crude|\bbrent\b",
     {"+": "o petróleo está a subir", "-": "o petróleo está a descer", "=": "o petróleo está em foco"}),
    ("geo", "Geopolítica", r"\bwar\b|missile|airstrike|invasion|ceasefire|ukraine|russia|israel|\biran\b|gaza|taiwan|middle east",
     {"peace": "conversas de cessar-fogo aliviam a tensão", "=": "tensões internacionais aumentam a cautela"}),
    ("ai", "Inteligência artificial e chips", r"artificial intelligence|\bai\b|semiconductor|chipmakers?|\bchips?\b|data cent(er|re)s?",
     {"+": "a IA e os chips continuam a puxar pela tecnologia", "-": "dúvidas sobre a IA pesam nas tecnológicas", "=": "a IA domina as notícias de tecnologia"}),
    ("earnings", "Resultados das empresas", r"earnings|quarterly results|beats estimates|misses estimates|guidance",
     {"+": "a época de resultados está a correr bem", "-": "resultados fracos de algumas empresas pesam", "=": "várias empresas a apresentar resultados"}),
    ("yields", "Juros da dívida dos EUA", r"treasury yields?|bond yields?|10-year|treasuries",
     {"+": "os juros da dívida estão a subir, o que pesa nas ações", "-": "os juros da dívida estão a descer, o que ajuda as ações", "=": "a dívida pública dos EUA está em foco"}),
    ("dollar", "Dólar", r"\bdollar\b|\busd\b|greenback",
     {"+": "o dólar está a ganhar força (o que faz descer os valores em euros)", "-": "o dólar está a perder força", "=": "o câmbio do dólar está em foco"}),
    ("stocks", "Bolsas", r"wall street|s&p 500|\bnasdaq\b|\bdow\b|stock market|stocks",
     {"+": "as bolsas estão a subir", "-": "as bolsas estão a cair", "=": "as bolsas estão sem direção clara"}),
    ("crypto", "Cripto", r"bitcoin|\bcrypto|ether(eum)?|\bbtc\b",
     {"+": "as criptomoedas estão a subir", "-": "as criptomoedas estão a cair", "=": "as criptomoedas estão em foco"}),
    ("politics", "Política nos EUA", r"shutdown|white house|congress|trump|senate|election",
     {"=": "decisões políticas nos EUA estão a ser seguidas pelos investidores"}),
]
_RX = {k: re.compile(p, re.I) for k, _, p, _ in THEMES}


def _variant(key: str, titles: list[str]) -> tuple[str, str]:
    """Escolhe a frase do tema pelo sentido das notícias. Devolve (variante, tom +/-/=)."""
    blob = " ".join(titles).lower()
    up = down = 0
    for t in titles:  # conta a primeira palavra de sentido de cada título ("Oil falls as output rises" = desce)
        u, d = UP.search(t), DOWN.search(t)
        if u and (not d or u.start() < d.start()):
            up += 1
        elif d:
            down += 1
    if key in ("fed", "ecb"):
        cut = len(re.findall(r"rate cuts?|cut rates|cutting rates|dovish|lower rates|easing", blob))
        hike = len(re.findall(r"rate hikes?|hawkish|higher for longer|raise rates|hold rates|keep rates", blob))
        if cut > hike and cut >= 2:
            return "cut", "+"
        if hike > cut and hike >= 2:
            return "hike", "-"
        return "=", "="
    if key == "trade" and len(re.findall(r"trade deal|agreement|truce|talks progress", blob)) >= 2:
        return "deal", "+"
    if key == "trade":
        return ("+", "-") if len(re.findall(r"new tariffs?|raise tariffs?|tariff hike|export controls?", blob)) >= 2 else ("=", "=")
    if key == "geo":
        return ("peace", "+") if len(re.findall(r"ceasefire|peace talks|truce", blob)) >= 2 else ("=", "-")
    if key == "politics":
        return "=", "="
    if up >= down * 1.5 and up >= 2:
        v = "+"
    elif down >= up * 1.5 and down >= 2:
        v = "-"
    else:
        return "=", "="
    # para a inflação, os juros da dívida e o dólar, subir é mau para as bolsas
    tone = {"inflation": "-", "yields": "-", "dollar": "="}.get(key, v) if v == "+" else {"inflation": "+", "yields": "+", "dollar": "="}.get(key, v)
    return v, tone


def market_topics(s: Session, hours: int = 12, limit: int = 6) -> list[dict]:
    since = utcnow() - timedelta(hours=hours)
    rows = s.scalars(select(NewsArticle).where(NewsArticle.published_at >= since, NewsArticle.is_demo.is_(False))
                     .order_by(NewsArticle.published_at.desc()).limit(4000)).all()
    if not rows:
        return []
    # 1. temas do mercado
    by_theme: dict[str, list[NewsArticle]] = defaultdict(list)
    for a in rows:
        text = a.title
        for k, _, _, _ in THEMES:
            if _RX[k].search(text):
                by_theme[k].append(a)
    out = []
    for k, label, _, phrases in THEMES:
        arts = by_theme.get(k) or []
        pubs = {a.publisher for a in arts if a.publisher}
        if len(arts) < 3 or len(pubs) < 2:
            continue
        var, tone = _variant(k, [a.title for a in arts])
        text = phrases.get(var) or phrases["="]
        weight = sum(credibility(p) for p in pubs) + 0.15 * len(arts)
        best = max(arts, key=lambda a: credibility(a.publisher))
        out.append({"kind": "market", "topic": label, "text": text, "tone": tone, "n": len(arts), "sources": len(pubs),
                    "weight": round(weight, 2), "url": best.url, "symbols": []})
    # 2. acontecimentos de empresas e cripto mais citados
    ev: dict[tuple[str, str], list[NewsArticle]] = defaultdict(list)
    for a in rows:
        for sym in (a.tickers or [])[:2]:
            crypto = sym in CRYPTO
            found = classify_headline(a.title, crypto=crypto)
            if found:
                lbl = max(found, key=lambda x: x[1] * abs(x[2]))[0]
                ev[(sym, lbl)].append(a)
    comp = []
    for (sym, lbl), arts in ev.items():
        pubs = {a.publisher for a in arts if a.publisher}
        if len(pubs) < 3 or lbl not in PHRASES:
            continue
        crypto = sym in CRYPTO
        phrase = PHRASES[lbl][1 if crypto else 0]
        if not phrase:
            continue
        asset = s.scalar(select(Asset).where(Asset.symbol == sym))
        name = short_name(asset.name, sym) if asset else sym
        d = max(classify_headline(arts[0].title, crypto=crypto) or [("", 0, 0)], key=lambda x: x[1] * abs(x[2]))[2]
        best = max(arts, key=lambda a: credibility(a.publisher))
        comp.append({"kind": "asset", "topic": name, "text": phrase, "tone": "+" if d > 0.15 else "-" if d < -0.15 else "=",
                     "n": len(arts), "sources": len(pubs), "weight": round(sum(credibility(p) for p in pubs) + 0.15 * len(arts), 2),
                     "url": best.url, "symbols": [sym]})
    comp.sort(key=lambda x: x["weight"], reverse=True)
    out.sort(key=lambda x: x["weight"], reverse=True)
    n_market = min(len(out), max(3, limit - min(2, len(comp))))
    merged = out[:n_market] + comp[: limit - n_market]
    merged.sort(key=lambda x: x["weight"], reverse=True)
    return merged[:limit]
