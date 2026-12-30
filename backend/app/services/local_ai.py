"""Motor de análise local (gratuito, sem contas nem chaves, corre no computador).

Lê TODAS as notícias recolhidas sobre um ativo, identifica o tipo de acontecimento em cada uma
(resultados, guidance, recomendações de analistas, contratos, investigações, despedimentos...),
a direção e a força, pondera pela credibilidade da fonte e pela atualidade, junta notícias repetidas
do mesmo facto, e produz uma análise única no MESMO formato que um modelo de IA produziria.
O sinal final continua a ser calculado pelo scoring determinístico da app.

Não é IA generativa: é um classificador de eventos financeiros por regras, transparente e reproduzível.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import datetime

from .news import credibility

MODEL_ID = "motor-local-v1"

# (rótulo em português, peso do catalisador 0..1, direção -1..1, padrões)
EVENTS: list[tuple[str, float, float, list[str]]] = [
    ("Resultados acima do esperado", 0.9, 0.45, [r"\bbeats?\b.*\b(estimates?|expectations|forecasts?|consensus)", r"\btops?\b.*\b(estimates?|expectations|forecasts?)", r"\b(record|blowout|stronger[- ]than[- ]expected|better[- ]than[- ]expected)\b.*\b(revenue|sales|earnings|profit|quarter|results)", r"\bearnings beat\b"]),
    ("Resultados abaixo do esperado", 0.9, -0.8, [r"\bmiss(es|ed)?\b.*\b(estimates?|expectations|forecasts?|consensus)", r"\b(weaker|worse)[- ]than[- ]expected\b", r"\bfalls? short\b", r"\bearnings miss\b"]),
    ("Previsões revistas em alta", 0.9, 0.7, [r"\b(raises?|raised|lifts?|boosts?|hikes?|ups)\b.*\b(guidance|outlook|forecast|full[- ]year|target)", r"\bguidance (raise|hike|boost)", r"\bupbeat (outlook|forecast|guidance)\b"]),
    ("Previsões revistas em baixa", 0.9, -0.85, [r"\b(cuts?|lowers?|lowered|slashes?|trims?|reduces?)\b.*\b(guidance|outlook|forecast|full[- ]year)", r"\b(weak|disappointing|soft|gloomy) (outlook|forecast|guidance)\b", r"\bwarns?\b.*\b(sales|revenue|profit|earnings|demand)\b", r"\bprofit warning\b"]),
    ("Melhoria de recomendação por analistas", 0.7, 0.6, [r"\bupgrade[sd]?\b", r"\b(price target|pt)\b.*\b(raised|lifts?|hiked|boosted|increased)\b", r"\b(raises?|lifts?|hikes?|boosts?)\b.*\bprice target\b", r"\binitiated? (at|with) (buy|outperform|overweight)\b"]),
    ("Corte de recomendação por analistas", 0.7, -0.6, [r"\bdowngrade[sd]?\b", r"\b(price target|pt)\b.*\b(cut|lowered|slashed|reduced)\b", r"\b(cuts?|lowers?|slashes?|trims?)\b.*\bprice target\b", r"\b(underperform|underweight|sell rating)\b"]),
    ("Novo contrato ou parceria", 0.7, 0.55, [r"\b(wins?|won|awarded|secures?|lands?|signs?)\b.*\b(contract|deal|order|agreement)\b", r"\b(partnership|partners with|collaboration|strategic alliance)\b", r"\bmulti[- ]?(year|billion)\b.*\b(deal|contract|agreement)\b"]),
    ("Aprovação regulatória", 0.85, 0.75, [r"\b(fda|ema|regulator[s]?)\b.*\b(approv\w*|clear\w*|authori[sz]\w*)\b", r"\bwins? approval\b"]),
    ("Rejeição ou atraso regulatório", 0.85, -0.75, [r"\b(fda|regulator[s]?)\b.*\b(reject\w*|declin\w*|delay\w*|complete response letter)\b", r"\bclinical hold\b", r"\btrial (fails?|failed|misses?)\b"]),
    ("Fusão ou aquisição (alvo)", 0.9, 0.7, [r"\bto be (acquired|bought)\b", r"\b(takeover|buyout) (bid|offer|approach)\b", r"\bagrees? to be (acquired|bought)\b", r"\bgoes? private\b"]),
    ("Aquisição anunciada (comprador)", 0.6, 0.1, [r"\b(to acquire|agrees? to (buy|acquire)|will acquire|acquisition of)\b"]),
    ("Recompra de ações ou dividendo maior", 0.6, 0.45, [r"\b(buyback|share repurchase|repurchase program)\b", r"\b(raises?|hikes?|increases?|boosts?)\b.*\bdividend\b", r"\bspecial dividend\b"]),
    ("Investigação, processo ou multa", 0.75, -0.6, [r"\b(probe|investigat\w*|subpoena|lawsuit|sued|sues|class action|antitrust|charged|indict\w*|fine[sd]?|penalt\w*|settle\w* with (the )?(sec|doj|ftc))\b"]),
    ("Despedimentos ou reestruturação", 0.55, -0.3, [r"\b(layoffs?|job cuts?|cut(s|ting)? jobs|restructur\w*|lay off)\b"]),
    ("Saída de gestor de topo", 0.6, -0.35, [r"\b(ceo|cfo|chief executive|chairman)\b.*\b(resigns?|steps? down|exits?|departs?|ousted|fired|retire\w*)\b", r"\b(resignation|departure|exit) of (its )?(ceo|cfo)\b"]),
    ("Emissão de ações (diluição)", 0.6, -0.45, [r"\b(stock|share|equity|secondary|public) offering\b", r"\bprices? offering\b", r"\bat[- ]the[- ]market\b", r"\bdilut\w*\b"]),
    ("Falência ou incumprimento", 1.0, -0.95, [r"\b(bankrupt\w*|chapter 11|insolven\w*|default(s|ed)? on|delist\w*|going concern)\b"]),
    ("Problema operacional ou de segurança", 0.6, -0.5, [r"\b(recall\w*|outage|breach|hack\w*|cyberattack|halt(s|ed)? production|grounded|explosion|fire at)\b"]),
    ("Forte procura ou crescimento", 0.5, 0.4, [r"\b(strong|surging|soaring|record|robust) (demand|growth|orders|sales|bookings)\b", r"\bdemand (surges?|soars?|booms?)\b"]),
    ("Procura fraca", 0.5, -0.4, [r"\b(weak|slowing|sluggish|falling|soft) (demand|growth|orders|sales)\b", r"\bdemand (slumps?|slows?|weakens?|falls?)\b"]),
    ("Forte subida do preço", 0.2, 0.1, [r"\b(soars?|surges?|jumps?|rall(y|ies)|skyrockets?|spikes?|rockets?|climbs?)\b"]),
    ("Forte queda do preço", 0.2, -0.1, [r"\b(plunges?|plummets?|tumbles?|sinks?|slumps?|crash(es)?|tanks?|dives?|sell[- ]?off|drops? sharply)\b"]),
]
# acontecimentos que só fazem sentido para empresas (não para criptomoedas)
STOCK_ONLY = {"Resultados acima do esperado", "Resultados abaixo do esperado", "Fusão ou aquisição (alvo)",
              "Aquisição anunciada (comprador)", "Recompra de ações ou dividendo maior", "Despedimentos ou reestruturação",
              "Emissão de ações (diluição)", "Saída de gestor de topo"}
# acontecimentos próprios das criptomoedas
CRYPTO_EVENTS: list[tuple[str, float, float, list[str]]] = [
    ("Aprovação de ETF", 0.85, 0.7, [r"\b(sec|regulator\w*)\b.*\b(approv\w*|green[- ]light\w*)\b.*\betfs?\b", r"\betfs?\b.*\b(approv\w*|green[- ]light\w*)\b"]),
    ("Entrada de capital em ETFs", 0.7, 0.55, [r"\betfs?\b.*\b(net )?inflows?\b", r"\binflows?\b.*\betfs?\b"]),
    ("Saída de capital de ETFs", 0.7, -0.55, [r"\betfs?\b.*\b(net )?outflows?\b", r"\boutflows?\b.*\betfs?\b"]),
    ("Compras por empresas ou grandes investidores", 0.6, 0.45, [r"\b(buys?|bought|acquires?|adds?|purchases?|accumulat\w*)\b.*\b(bitcoin|btc|ether|eth|solana|sol|xrp|tokens?|coins?)\b", r"\b(treasury|strategic reserve)\b", r"\bwhales?\b.*\b(accumulat\w*|buy\w*|pull\w*|scoop\w*)\b"]),
    ("Vendas por grandes investidores", 0.55, -0.45, [r"\bwhales?\b.*\b(sell\w*|dump\w*|offload\w*|deposit\w*)\b", r"\b(sells?|sold|dumps?|offloads?)\b.*\b(bitcoin|btc|ether|eth|tokens?|coins?)\b"]),
    ("Liquidações no mercado", 0.5, -0.35, [r"\bliquidat\w*\b"]),
    ("Ataque informático ou falha", 0.75, -0.6, [r"\b(hack\w*|exploit\w*|drained|stolen|breach\w*)\b"]),
]
_COMPILED = [(lbl, w, d, [re.compile(p, re.I) for p in pats]) for lbl, w, d, pats in EVENTS]
_COMPILED_CRYPTO = [x for x in _COMPILED if x[0] not in STOCK_ONLY] + \
    [(lbl, w, d, [re.compile(p, re.I) for p in pats]) for lbl, w, d, pats in CRYPTO_EVENTS]
SPECULATIVE = re.compile(r"\b(rumou?r\w*|reportedly|sources? (say|said)|people familiar|could|may|might|considering|weighing|explor\w*|talks? to|in talks|speculat\w*|\?)", re.I)
OPINION = re.compile(r"\b(should you|is it time|buy now|top \d+|\d+ (stocks?|reasons?)|best stocks?|my (top|favorite)|why i|here'?s why|what to (know|watch|expect))\b", re.I)

POS_WORDS = set("""gain gains gained rise rises rising rose strong stronger strength improve improved improvement growth grow grew
record beat beats upgrade upgraded profit profitable bullish rally rebound recover recovery outperform positive optimistic boost
boosted surge expand expansion win wins won success successful raise raised higher upside momentum robust solid""".split())
NEG_WORDS = set("""loss losses lose losing fall falls falling fell drop drops dropped weak weaker weakness decline declined declines
miss misses missed downgrade downgraded bearish slump plunge cut cuts cutting lawsuit probe risk risks concern concerns warning warn
warns negative pessimistic lower worse worst crash fear fears pressure pressured slowdown layoffs default debt dilution halt""".split())


# frases para o resumo em português (ações / criptomoedas)
PHRASES = {
    "Resultados acima do esperado": ("apresentou resultados acima do que os analistas esperavam", "teve resultados ou indicadores acima do esperado"),
    "Resultados abaixo do esperado": ("apresentou resultados abaixo do que os analistas esperavam", "teve resultados ou indicadores abaixo do esperado"),
    "Previsões revistas em alta": ("subiu as previsões de vendas ou lucros", "viu bancos e analistas subirem as previsões de preço"),
    "Previsões revistas em baixa": ("baixou as previsões ou deixou um aviso sobre vendas e lucros", "viu bancos e analistas cortarem as previsões de preço"),
    "Melhoria de recomendação por analistas": ("recebeu melhorias de recomendação ou de preço-alvo de analistas", "recebeu análises mais positivas de analistas"),
    "Corte de recomendação por analistas": ("sofreu cortes de recomendação ou de preço-alvo de analistas", "recebeu análises mais negativas de analistas"),
    "Novo contrato ou parceria": ("anunciou um novo contrato ou parceria", "anunciou uma nova parceria ou adoção"),
    "Aprovação regulatória": ("obteve uma aprovação regulatória", "obteve uma aprovação regulatória (por exemplo, de um ETF)"),
    "Rejeição ou atraso regulatório": ("sofreu uma rejeição ou atraso regulatório", "sofreu uma rejeição ou atraso regulatório"),
    "Fusão ou aquisição (alvo)": ("pode vir a ser comprada por outra empresa", "está envolvida numa aquisição"),
    "Aquisição anunciada (comprador)": ("anunciou a compra de outra empresa", "anunciou uma aquisição"),
    "Recompra de ações ou dividendo maior": ("anunciou recompra de ações ou aumento do dividendo", "anunciou compras de tokens"),
    "Investigação, processo ou multa": ("está envolvida numa investigação, processo ou multa", "está envolvida numa investigação, processo ou multa"),
    "Despedimentos ou reestruturação": ("anunciou despedimentos ou uma reestruturação", "teve despedimentos ou reestruturação no ecossistema"),
    "Saída de gestor de topo": ("perdeu um gestor de topo", "teve a saída de uma figura importante do projeto"),
    "Emissão de ações (diluição)": ("vai emitir novas ações, o que dilui os acionistas", "vai ter nova oferta de tokens (diluição)"),
    "Falência ou incumprimento": ("enfrenta risco de falência ou incumprimento", "está ligada a falências ou incumprimentos no setor"),
    "Problema operacional ou de segurança": ("teve um problema operacional ou de segurança", "teve um ataque, falha de segurança ou interrupção"),
    "Forte procura ou crescimento": ("mostra forte procura ou crescimento", "mostra forte procura (entradas de capital, adoção)"),
    "Procura fraca": ("mostra procura fraca", "mostra procura fraca (saídas de capital)"),
    "Aprovação de ETF": ("", "teve um ETF aprovado, o que abre a porta a mais investimento"),
    "Entrada de capital em ETFs": ("", "recebeu entradas de dinheiro nos ETFs"),
    "Saída de capital de ETFs": ("", "teve saídas de dinheiro dos ETFs"),
    "Compras por empresas ou grandes investidores": ("", "está a ser comprada por empresas ou grandes investidores"),
    "Vendas por grandes investidores": ("", "está a ser vendida por grandes investidores"),
    "Liquidações no mercado": ("", "sofreu liquidações forçadas de posições alavancadas"),
    "Ataque informático ou falha": ("", "foi afetada por um ataque informático ou falha de segurança"),
}


def classify(text: str, crypto: bool = False) -> list[tuple[str, float, float]]:
    """Acontecimentos identificados num texto: [(rótulo, peso, direção)]."""
    found = []
    for lbl, w, d, pats in (_COMPILED_CRYPTO if crypto else _COMPILED):
        if any(p.search(text) for p in pats):
            found.append((lbl, w, d))
    # "Aquisição (comprador)" só conta se não for o alvo
    labels = {f[0] for f in found}
    if "Fusão ou aquisição (alvo)" in labels:
        found = [f for f in found if f[0] != "Aquisição anunciada (comprador)"]
    # movimento de preço só é relevante se não houver um catalisador concreto
    concrete = [f for f in found if f[1] >= 0.5]
    if concrete:
        found = concrete
    return found


_BUT = re.compile(r"[,;:]?\s+\b(but|however|yet|while)\b\s+", re.I)
_DESPITE = re.compile(r"[,;:]?\s*\b(despite|although|though|even as|even though|in spite of)\b\s+", re.I)


def split_contrast(text: str) -> tuple[str, str] | None:
    """Separa um título com contraste em (parte que conta, parte secundária).
    "X bate estimativas, mas cai" → conta o que vem depois do "mas";
    "Cai 3% apesar de bons resultados" → conta o que vem antes do "apesar"."""
    m = _DESPITE.search(text)
    if m:
        if m.start() == 0 or not text[: m.start()].strip():  # "Despite X, Y"
            rest = text[m.end():]
            if "," in rest:
                sec, dom = rest.split(",", 1)
                return dom, sec
            return None
        return text[: m.start()], text[m.end():]
    m = _BUT.search(text)
    if m:
        return text[m.end():], text[: m.start()]
    return None


def classify_headline(title: str, crypto: bool = False) -> list[tuple[str, float, float]]:
    """Como classify, mas num título com contraste ("…, mas…", "…apesar de…") descarta os
    acontecimentos da parte secundária que vão no sentido contrário ao da parte principal."""
    parts = split_contrast(title)
    if not parts:
        return classify(title, crypto)
    dom, sec = parts
    ev_dom = classify(dom, crypto)
    sign = sum(d for _, _, d in ev_dom) if ev_dom else lexicon_sentiment(dom)
    ev_sec = classify(sec, crypto)
    if sign:
        ev_sec = [e for e in ev_sec if e[2] * sign > 0]
    seen = {e[0] for e in ev_dom}
    return ev_dom + [e for e in ev_sec if e[0] not in seen]


def lexicon_sentiment(text: str) -> float:
    words = re.findall(r"[a-z]+", text.lower())
    p = sum(w in POS_WORDS for w in words)
    n = sum(w in NEG_WORDS for w in words)
    return 0.0 if p + n == 0 else (p - n) / (p + n)


def pt(x: float, sign: bool = True, unit: str = "%") -> str:
    """Número em formato português: +9,9%"""
    s = f"{x:+.1f}" if sign else f"{x:.1f}"
    return s.replace("-", "−").replace(".", ",") + unit


def short_name(name: str, symbol: str) -> str:
    """'Palo Alto Networks Inc.' -> 'Palo Alto Networks'; 'Jd.Com Inc.' -> 'JD'."""
    n = re.sub(r"\b(Inc|Corp|Corporation|Ltd|Co|Plc|Holdings?|Group|Sa|Nv|Ag|Class [A-C])\b\.?", "", name or "").strip(" ,.")
    n = re.sub(r"\s+", " ", n)
    if not n or n.upper() == symbol or "." in n:
        return symbol
    return n


def _fmt_date(iso: str | datetime) -> str:
    d = iso if isinstance(iso, datetime) else datetime.fromisoformat(str(iso).replace("Z", ""))
    return d.strftime("%d/%m %H:%M")


def analyse(info: dict, feats: dict, quote: dict | None, articles: list[dict], now: datetime) -> dict:
    """articles: [{id, event_id, title, publisher, published_at, summary}] — devolve o formato LLMAnalysis."""
    per_event: dict[int, dict] = {}
    n_relevant = 0  # notícias com informação útil para investir (um acontecimento concreto)
    crypto = info.get("asset_type") == "crypto"
    for a in articles:
        text = f"{a['title']}. {a.get('summary', '')}"
        evs = classify_headline(a["title"], crypto) or classify(text, crypto)
        if evs:
            n_relevant += 1
        cred = credibility(a.get("publisher", ""))
        age_h = max(0.0, (now - a["published_at"]).total_seconds() / 3600)
        e = per_event.setdefault(a["event_id"], {"articles": [], "events": [], "cred": 0.0, "age_h": 1e9,
                                                 "spec": True, "opinion": True, "sent": []})
        e["articles"].append(a)
        e["events"] += evs
        e["cred"] = max(e["cred"], cred)
        e["age_h"] = min(e["age_h"], age_h)
        e["spec"] = e["spec"] and bool(SPECULATIVE.search(a["title"]))
        e["opinion"] = e["opinion"] and bool(OPINION.search(a["title"]))
        e["sent"].append(lexicon_sentiment(text))

    scored = []
    for eid, e in per_event.items():
        if e["events"]:
            lbl, w, d = max(e["events"], key=lambda x: x[1] * abs(x[2]))
        else:
            lbl, w, d = ("Notícia sem catalisador claro", 0.15, 0.0)
        sent = sum(e["sent"]) / len(e["sent"])
        recency = math.exp(-e["age_h"] / 48)  # meia-vida ~33 h
        weight = e["cred"] * recency * (0.4 if e["spec"] else 1.0) * (0.35 if e["opinion"] else 1.0) * (0.5 + 0.5 * len(e["articles"]) ** 0.5)
        direction = d if d else 0.3 * sent
        scored.append({"eid": eid, "label": lbl, "w": w, "dir": direction, "sent": sent, "weight": weight,
                       "spec": e["spec"], "opinion": e["opinion"], "lead": max(e["articles"], key=lambda x: credibility(x.get("publisher", ""))),
                       "ids": [x["id"] for x in e["articles"]], "n": len(e["articles"]), "age_h": e["age_h"]})
    # notícias sem catalisador concreto pesam pouco: não diluem os acontecimentos relevantes
    eff = [s["weight"] * s["w"] for s in scored]
    total_w = sum(eff) or 1.0
    impact = sum(s["dir"] * w for s, w in zip(scored, eff)) / total_w
    sentiment = sum(s["sent"] * s["weight"] for s in scored) / (sum(s["weight"] for s in scored) or 1.0)
    concrete = [s for s in scored if s["w"] >= 0.5 and not s["opinion"]]
    catalyst = max((s["w"] * min(1.0, s["weight"] / 0.6) for s in concrete), default=0.1)
    # coverage: muitos meios a noticiar o mesmo reforça a relevância
    coverage = sum(s["n"] for s in scored)
    impact = max(-1.0, min(1.0, impact * (1 + min(0.3, coverage / 100))))

    ret1 = feats.get("ret_1d") or 0.0
    vol = feats.get("vol_daily") or 2.0
    newest = min((s["age_h"] for s in scored), default=999)
    if newest > 72:
        novelty = "priced_in"
    elif impact * ret1 > 0 and abs(ret1) > 1.5 * vol:
        novelty = "partially_priced"
    elif newest <= 24:
        novelty = "new"
    else:
        novelty = "unclear"
    stance = "bullish" if impact > 0.15 else "bearish" if impact < -0.15 else "neutral"
    speculative = bool(scored) and all(s["spec"] or s["opinion"] for s in concrete or scored)
    neg_events = [s for s in concrete if s["dir"] < 0]
    risk = min(1.0, (feats.get("vol_ann") or 35) / 90 + 0.15 * len(neg_events) + (0.2 if speculative else 0))

    top = sorted(scored, key=lambda s: s["w"] * abs(s["dir"]) * s["weight"], reverse=True)
    name = short_name(info.get("name") or info["symbol"], info["symbol"])
    sign = lambda x: "+" if x > 0.05 else "-" if x < -0.05 else "="  # noqa: E731

    # agrupa por tipo de acontecimento: "Resultados acima do esperado — 11 notícias (CNBC, Reuters, Barron's)"
    groups: dict[str, dict] = {}
    for s_ in concrete:
        g = groups.setdefault(s_["label"], {"label": s_["label"], "dir": s_["dir"], "w": s_["w"], "n": 0, "score": 0.0,
                                            "ids": [], "pubs": [], "spec": True})
        g["n"] += s_["n"]
        g["score"] += s_["w"] * abs(s_["dir"]) * s_["weight"]
        g["ids"] += s_["ids"]
        g["spec"] = g["spec"] and (s_["spec"] or s_["opinion"])
        for a in per_event[s_["eid"]]["articles"]:
            p = (a.get("publisher") or "").strip()
            if p and p not in g["pubs"]:
                g["pubs"].append(p)
    ranked = sorted(groups.values(), key=lambda g: g["score"], reverse=True)
    lead_dir = [g for g in ranked if (g["dir"] > 0) == (impact >= 0)]
    against = [g for g in ranked if (g["dir"] > 0) != (impact >= 0)]

    def pubs(g, k=3):
        best = sorted(g["pubs"], key=lambda p: -credibility(p))[:k]
        return ", ".join(best)

    factors = []
    for g in [x for x in lead_dir if abs(x["dir"]) >= 0.2][:3]:
        strength = "forte" if g["w"] * abs(g["dir"]) >= 0.6 else "moderado"
        what = "positivo" if g["dir"] > 0 else "negativo"
        spec = " Baseado sobretudo em rumores/opinião." if g["spec"] else ""
        factors.append({"title": g["label"], "direction": sign(g["dir"]), "evidence_ids": g["ids"][:6],
                        "explanation": f"{g['n']} notícia{'s' if g['n'] != 1 else ''} ({pubs(g)}). Impacto {what} {strength}.{spec}"})
    r1, r5 = feats.get("ret_1d"), feats.get("ret_5d")
    if r5 is not None:
        big1 = r1 is not None and abs(r1) >= 1.5 * vol
        ref = r1 if big1 else r5
        moved = big1 or abs(r5) >= vol * math.sqrt(5)
        same = (ref > 0) == (impact >= 0)
        note = ("o mercado já está a reagir no mesmo sentido" if same else "o preço está a ir no sentido contrário às notícias") \
            if moved else "o preço ainda não reagiu de forma relevante"
        when = f"{pt(r1)} no último dia, {pt(r5)} em 5 dias úteis" if r1 is not None else f"{pt(r5)} em 5 dias úteis"
        factors.append({"title": "Preço", "direction": sign(ref), "evidence_ids": [0], "explanation": f"{when}: {note}."})
    if feats.get("volume_ratio") and feats["volume_ratio"] >= 1.5:
        factors.append({"title": "Volume", "direction": "=", "evidence_ids": [0],
                        "explanation": f"{pt(feats['volume_ratio'], sign=False, unit='×')} o volume habitual: há interesse invulgar no ativo."})
    if len(factors) < 2:
        factors.append({"title": "Sem catalisador concreto", "direction": "=", "evidence_ids": [scored[0]["ids"][0]] if scored else [0],
                        "explanation": f"{coverage} notícias, mas nenhuma com um acontecimento relevante para o preço."})

    # frase principal: o essencial numa linha
    strong_lead = [g for g in lead_dir if abs(g["dir"]) >= 0.2]
    moves = [s_ for s_ in scored if s_["label"].startswith("Forte ") and (s_["dir"] > 0) == (impact >= 0)]
    if strong_lead:
        parts = [strong_lead[0]["label"].lower()] + ([strong_lead[1]["label"].lower()] if len(strong_lead) > 1 else [])
        main = f"{name}: {' e '.join(parts)}, segundo {coverage} notícias."
    elif moves:
        n_moves = sum(m["n"] for m in moves)
        main = f"{name}: {moves[0]['label'].lower()} ({n_moves} notícias), sem causa concreta identificada."
    elif against:
        main = f"{name}: sinais mistos nas notícias ({coverage} notícias), sem direção dominante."
    else:
        main = f"{name}: muito noticiado ({coverage} notícias), mas sem acontecimento relevante para o preço."
    main = main[0].upper() + main[1:]

    risks = [f"{g['label']} ({g['n']} notícia{'s' if g['n'] != 1 else ''})." for g in against[:2]]
    if novelty in ("partially_priced", "priced_in"):
        risks.append("Parte da notícia pode já estar no preço.")
    if speculative:
        risks.append("Assenta sobretudo em rumores ou artigos de opinião.")
    if (feats.get("vol_ann") or 0) > 60:
        risks.append(f"Ativo muito volátil ({feats['vol_ann']:.0f}% ao ano).")
    if not risks:
        risks.append("Nenhum acontecimento contrário relevante nas notícias recolhidas.")

    price = (quote or {}).get("price")
    cur = info.get("currency", "USD")
    invalid = []
    if price:
        move = max(0.03, 1.5 * vol * math.sqrt(5) / 100)
        lvl = price * (1 - move) if impact >= 0 else price * (1 + move)
        invalid.append(f"Fecho {'abaixo' if impact >= 0 else 'acima'} de {f'{lvl:.2f}'.replace('.', ',')} {cur} ({'−' if impact >= 0 else '+'}{move * 100:.0f}%).")
    invalid.append("Desmentido ou revisão da notícia principal.")

    # resumo das notícias em frases simples (o que aconteceu, o que vai contra, e como o preço reagiu)
    is_crypto = info.get("asset_type") == "crypto"
    phrase = lambda g: PHRASES.get(g["label"], (g["label"].lower(),) * 2)[1 if is_crypto else 0]  # noqa: E731
    summary: list[str] = []
    main_groups = [g for g in lead_dir if abs(g["dir"]) >= 0.2]
    if main_groups:
        first = main_groups[0]
        s1 = f"{name} {phrase(first)}"
        if len(main_groups) > 1:
            s1 += f" e {phrase(main_groups[1])}"
        n_main = sum(g["n"] for g in main_groups[:2])
        s1 += f". O tema aparece em {n_main} notícia{'s' if n_main != 1 else ''}, de fontes como {pubs(first)}."
        summary.append(s1)
        if len(main_groups) > 2:
            summary.append(f"Também {phrase(main_groups[2])} ({main_groups[2]['n']} notícia{'s' if main_groups[2]['n'] != 1 else ''}).")
    else:
        summary.append(f"Nas {coverage} notícias recolhidas sobre {name} não há um acontecimento concreto que mexa com o preço: "
                       f"são sobretudo comentários e análises de mercado.")
    contra = [g for g in against if abs(g["dir"]) >= 0.2]
    if contra:
        g = contra[0]
        summary.append(f"Em sentido contrário, {phrase(g)} ({g['n']} notícia{'s' if g['n'] != 1 else ''}).")
    if speculative and main_groups:
        summary.append("Atenção: parte do que se diz são rumores ou opiniões, não factos confirmados.")

    conclusion = main  # o veredicto final é escrito depois do scoring (pipeline.verdict_text)
    relations = [{"id": s["lead"]["id"], "relation": f"{s['label']} ({'+' if s['dir'] > 0 else '−' if s['dir'] < 0 else '='})",
                  "event_date": None} for s in top[:10]]
    return {
        "asset_relevant": True, "stance": stance, "news_impact": round(impact, 3), "sentiment": round(sentiment, 3),
        "catalyst_relevance": round(catalyst, 3), "novelty": novelty, "speculative": speculative,
        "risk_level": round(risk, 3), "horizon": "short", "main_reason": main[:480], "factors": factors[:5],
        "risks": risks[:5], "invalidation": invalid, "conclusion": conclusion, "evidence_relations": relations,
        "news_summary": summary, "_stats": {"events": len(scored), "coverage": coverage, "publishers": len({
            (a.get("publisher") or "") for a in articles if a.get("publisher")}), "top_pubs": sorted(
            {(a.get("publisher") or "") for a in articles if a.get("publisher")}, key=lambda p: -credibility(p))[:4],
            "articles": len(articles), "relevant": n_relevant,
            # o acontecimento principal e quantas fontes DIFERENTES o confirmam (o que conta para o Verificador)
            "main_event": main_groups[0]["label"] if main_groups else None,
            "main_pubs": len(main_groups[0]["pubs"]) if main_groups else 0,
            "main_pub_names": sorted(main_groups[0]["pubs"], key=lambda p: -credibility(p))[:4] if main_groups else [],
            "against_event": (against[0]["label"] if against and abs(against[0]["dir"]) >= 0.2 else None),
            "against_pubs": (len(against[0]["pubs"]) if against and abs(against[0]["dir"]) >= 0.2 else 0)},
    }
