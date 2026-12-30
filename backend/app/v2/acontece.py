"""Percebe o que um título diz e DE QUEM o diz.

Um título só conta para um ativo quando é ele o sujeito do acontecimento ("a Intel corta previsões"), e não quando é apenas citado
("analista do Citigroup corta a Intuit"). Perguntas, opiniões e "a ação subiu 5%" não contam: o preço já as mostra.
"""
from __future__ import annotations

import re

R = lambda p: re.compile(p, re.I)  # noqa: E731
Q = r"[^;|]"
PERGUNTA = R(r"\?\s*$|^(is|are|can|could|will|would|should|how|why|what|which|does|do|did|where|when|here'?s?|these|this|\d+ )\b|\?\s*[-–—:|]")
TALVEZ = R(r"\b(could|might|may|would|reportedly|rumou?rs?|mulls?|considers?|considering|weighs?|in talks|explores?|potential|possible|plans? to|set to|expected to)\b")
CORTA = R(r"\b(despite|even as|even after|shrugs? off|brushes? off|defies|ignoring|ahead of|before)\b.*$")

# (nome, frase para ações, frase para cripto)
FRASES = {
    "Falência ou incumprimento": ("está em risco de falência ou de não pagar dívidas",) * 2,
    "Resultados acima do esperado": ("apresentou resultados acima do esperado",) * 2,
    "Resultados abaixo do esperado": ("apresentou resultados abaixo do esperado",) * 2,
    "Previsões revistas em alta": ("subiu as próprias previsões de vendas ou lucros",) * 2,
    "Previsões revistas em baixa": ("baixou as previsões ou avisou para vendas e lucros mais fracos",) * 2,
    "Melhoria por analistas": ("passou a ser mais bem avaliada por analistas",) * 2,
    "Corte por analistas": ("passou a ser pior avaliada por analistas",) * 2,
    "Novo contrato ou parceria": ("anunciou um novo contrato ou parceria", "anunciou uma nova parceria ou utilização"),
    "Aprovação regulatória": ("recebeu uma aprovação das autoridades",) * 2,
    "Rejeição ou atraso regulatório": ("teve uma recusa ou um atraso das autoridades",) * 2,
    "Ensaio clínico com sucesso": ("teve bons resultados num ensaio clínico",) * 2,
    "Ensaio clínico falhado": ("falhou um ensaio clínico",) * 2,
    "Pode ser comprada": ("pode ser comprada por outra empresa",) * 2,
    "Recompra de ações ou dividendo maior": ("vai recomprar ações ou aumentar o dividendo",) * 2,
    "Corte do dividendo": ("cortou o dividendo",) * 2,
    "Investigação, processo ou multa": ("está envolvida numa investigação, processo ou multa",) * 2,
    "Processo resolvido a favor": ("viu um processo ser resolvido a seu favor",) * 2,
    "Despedimentos ou reestruturação": ("anunciou despedimentos ou uma reestruturação",) * 2,
    "Saída de gestor de topo": ("vai perder um gestor de topo",) * 2,
    "Emissão de ações ou dívida": ("vai emitir novas ações ou dívida que se troca por ações, o que dilui quem já tem", "vai ter mais moedas em circulação"),
    "Problema operacional ou de segurança": ("teve um problema de segurança ou de funcionamento", "sofreu um ataque informático ou uma falha"),
    "Procura forte": ("mostra procura forte pelos seus produtos",) * 2,
    "Procura fraca": ("mostra procura fraca pelos seus produtos",) * 2,
    "Restrições do governo": ("está a ser atingida por novas restrições do governo",) * 2,
    "Entrada num índice": ("vai entrar num índice importante, o que obriga fundos a comprá-la",) * 2,
    "ETF aprovado ou lançado": ("",) + ("teve um fundo de bolsa (ETF) aprovado ou lançado",),
    "Dinheiro a entrar nos fundos": ("",) + ("está a receber dinheiro através dos fundos de bolsa (ETF)",),
    "Dinheiro a sair dos fundos": ("",) + ("está a perder dinheiro através dos fundos de bolsa (ETF)",),
    "Grandes compras": ("",) + ("está a ser comprada por empresas ou grandes investidores",),
    "Grandes vendas": ("",) + ("está a ser vendida por empresas ou grandes investidores",),
    "Liquidações forçadas": ("",) + ("teve apostas com dinheiro emprestado fechadas à força",),
    "Melhoria da rede": ("",) + ("teve uma melhoria importante na sua rede",),
}
# lados opostos do mesmo assunto: fica só o que tem mais fontes e é mais recente, para nunca dizer uma coisa e o seu contrário
OPOSTOS = [("Dinheiro a entrar nos fundos", "Dinheiro a sair dos fundos"), ("Grandes compras", "Grandes vendas"), ("Previsões revistas em alta", "Previsões revistas em baixa"),
           ("Resultados acima do esperado", "Resultados abaixo do esperado"), ("Melhoria por analistas", "Corte por analistas"), ("Procura forte", "Procura fraca")]
GRAVES = {"Falência ou incumprimento", "Investigação, processo ou multa", "Problema operacional ou de segurança", "Previsões revistas em baixa", "Resultados abaixo do esperado",
          "Rejeição ou atraso regulatório", "Emissão de ações ou dívida", "Ensaio clínico falhado", "Restrições do governo", "Corte do dividendo"}

# (nome, peso, direção, padrão, tipo). tipo "s": o ativo tem de ser quem faz a ação; "x": o padrão já diz onde está o ativo (§)
_AC = [
    ("Falência ou incumprimento", 1.0, -1, r"\b(files? for (chapter 11|bankruptcy)|bankruptcy (filing|protection)|defaults? on|going[- ]concern|insolven\w+)\b", "s"),
    ("Ensaio clínico falhado", .9, -1, r"\b(trial (fails?|failure|disappoints?)|fails? (in |to )?.{0,30}\b(trial|study|phase [123])|miss(es|ed) .{0,20}endpoint|(halts?|ends?|discontinues?|scraps?) .{0,40}\b(trial|study|drug|program))\b", "s"),
    ("Ensaio clínico com sucesso", .7, 1, r"\b((meets?|met|hits?) .{0,25}endpoints?|positive .{0,25}\b(phase|topline|top-line|trial|data|results)\b.{0,30}(trial|study|phase|drug|treatment|patients)|(trial|study) (succeeds?|shows? .{0,25}(benefit|improve\w*|reduc\w*)))\b", "s"),
    ("Rejeição ou atraso regulatório", .9, -1, r"\b((FDA|EMA|regulators?|court) .{0,30}(rejects?|declines? to approve|delays?|refuses?)|complete response letter|clinical hold|fails? to (win|get|secure) approval)\b", "s"),
    ("Aprovação regulatória", .7, 1, r"\b((FDA|EMA|European Commission|CHMP|NRC|FAA|regulators?|federal) .{0,35}\b(approv\w+|clear(s|ed|ance)|grants?|greenlights?|authori[sz]\w+|nod)|(wins?|gets?|receives?|secures?|gains?|lands?) .{0,35}\b(approval|clearance|authori[sz]ation|breakthrough (therapy|device)|fast track))\b", "s"),
    ("Resultados abaixo do esperado", .8, -1, r"\b(miss(es|ed)? .{0,45}\b(estimates?|expectations?|forecasts?|consensus|views?|revenue|eps|earnings|profit)|(earnings|revenue|profit|eps|sales|results|q[1-4]) (miss|misses|disappoint\w*|falls? short)|(fall|falls|fell|comes? in) (short of|below) .{0,20}(estimates?|expectations?)|profits? (falls?|drops?|plunges?|slumps?|tumbles?|sinks?|declines?)|swings? to (a )?loss)\b", "s"),
    ("Resultados acima do esperado", .8, 1, r"\b((beats?|tops?|topped|exceeds?|surpass(es|ed)|crush(es|ed)|smash(es|ed)) .{0,45}\b(estimates?|expectations?|forecasts?|consensus|views?|revenue|eps|earnings|profit)|(earnings|revenue|profit|eps|sales|results|q[1-4]) (beats?|tops?)|better[- ]than[- ]expected .{0,30}(results?|earnings|profit|revenue|sales|quarter)|record (quarterly |annual |q[1-4] )?(revenue|profits?|earnings)|profits? (jumps?|surges?|soars?|rises?|climbs?|doubles?))\b", "s"),
    ("Previsões revistas em baixa", .9, -1, r"\b((cuts?|lowers?|slash(es|ed)?|trims?|reduces?|withdraws?|pulls?) (its |full[- ]year |annual |fy ?\d* |fiscal \d+ |20\d\d |sales |revenue |profit |earnings |production |delivery )*(outlook|guidance|forecasts?|targets?(?! price))|(outlook|guidance|forecast) (cut|lowered|slashed|disappoints?|misses|falls short|below)|profit warning|warns? (of|on|about) .{0,40}\b(sales|profits?|demand|margins?|revenue|earnings|slowdown|costs)|(weak|soft|disappointing|cautious|gloomy) (sales |revenue |profit |full[- ]year )?(outlook|guidance|forecast))\b", "s"),
    ("Previsões revistas em alta", .9, 1, r"\b((raises?|lifts?|boosts?|hikes?|ups|increases?) (its |full[- ]year |annual |fy ?\d* |fiscal \d+ |20\d\d |sales |revenue |profit |earnings |production |delivery )*(outlook|guidance|forecasts?|view)|(outlook|guidance|forecast) (raised|lifted|boosted|tops|beats|above)|(strong|upbeat|bullish|robust) (sales |revenue |profit |full[- ]year )?(outlook|guidance|forecast))\b", "s"),
    ("Pode ser comprada", 1.0, 1, r"(\b(to acquire|to buy|acquires?|acquiring|acquisition of|takeover of|merger with|(takeover|buyout|acquisition) (bid|offer) for|bids? for|buyout of|offers? to buy)\s+(all of |rival |drugmaker |biotech |chipmaker )?§(?! (stock|shares)))|(§.{0,25}\b(to be (acquired|bought|taken private)|agrees to be|receives? .{0,20}(takeover|buyout|acquisition)|(is|as|becomes|an?) takeover target|takeover interest|go(ing)? private|sale to ))", "x"),
    ("Corte do dividendo", .8, -1, r"\b((cuts?|suspends?|slashes?|scraps?|eliminates?) .{0,20}dividend|dividend (cut|suspended|slashed))\b", "s"),
    ("Recompra de ações ou dividendo maior", .4, 1, r"\b((\$[\d.]+ ?(billion|million|[bm]) |share |stock |new |expanded |announces? )+(buyback|repurchase)|(buyback|repurchase) (program|plan|authori[sz]ation)|(raises?|hikes?|boosts?|increases?|lifts?) .{0,25}dividend|dividend (increase|hike|raise))\b", "s"),
    ("Processo resolvido a favor", .4, 1, r"\b((judge|court|sec|doj|ftc|regulators?) .{0,30}(dismiss\w*|drops?|toss\w*|throws? out|ends?|clos\w+) .{0,40}(lawsuit|case|probe|investigation|suit|charges?)|(wins?|won) .{0,30}(lawsuit|court|appeal|case|ruling|patent)|(lawsuit|case|probe|suit|investigation) .{0,20}(dismissed|dropped|tossed|thrown out|closed))\b", "s"),
    ("Investigação, processo ou multa", .7, -1, r"(\b(sues?|suing|fines?|fined|probes?|investigates?|investigating|charges?|sanctions?|accuses?|indicts?|subpoenas?)\s+(tech giant |chipmaker |automaker )?§)|(\b(lawsuits?|probe|investigation|fine|penalty|antitrust case|suit|complaint|charges) (against|into|over|on|of|targeting)\s+§)|(§.{0,45}\b(is sued|sued (by|over|for)|faces? .{0,40}\b(lawsuits?|probe|investigation|fine|charges|antitrust|suit|scrutiny)|under (investigation|scrutiny)|hit with .{0,30}(lawsuit|fine|suit|penalty)|(to|must|agrees to|ordered to) pay .{0,40}(settle|fine|penalt\w+|damages|over)|fined|subpoena\w*|settles? .{0,30}(lawsuit|charges|claims|case)))|(\borders? §.{0,15} to pay)", "x"),
    ("Restrições do governo", .6, -1, r"(\b(bans?|blocks?|restricts?|curbs?|halts?) (sales of |exports of |imports of )?§)|(§.{0,60}\b(hit by|falls? on|fall on|drops? on|sinks?|slides?|tumbles?|slumps?|lower|down|dives?)\b.{0,60}\b(export (curbs?|controls?|ban|bill|restrictions?|rules?)|tariffs?|sanctions?))|(§.{0,40}\b(banned|barred|blacklisted)\b)", "x"),
    ("Problema operacional ou de segurança", .6, -1, r"(§.{0,30}\b(recalls?|suffers? .{0,30}(breach|outage|attack|hack)|hit by .{0,30}(cyberattack|breach|outage|hack|ransomware|strike)|(confirms?|discloses?|reports?) .{0,30}(breach|cyberattack|hack|outage)|data breach|outage|halts? (production|sales|deliveries|shipments|flights)|workers? (strike|walk out)|(plant|factory|refinery) (fire|explosion|shutdown)|hacked))|(\b(recall of|outage at|breach at|fire at|explosion at|strike at|crash of)\s+(a |an )?§)", "x"),
    ("Despedimentos ou reestruturação", .3, -1, r"\b(layoffs?|lays? off|laying off|(cuts?|cutting|slash(es|ing)?|eliminat\w+) .{0,25}\b(jobs|staff|workforce|roles|employees|positions)|job cuts|restructuring)\b", "s"),
    ("Saída de gestor de topo", .4, -1, r"\b((ceo|cfo|chief executive|chief financial officer|chairman|founder) .{0,40}\b(steps? down|resigns?|departs?|ousted|fired|to leave|leaves|exits?|to retire|retiring|dies)|(ousts?|fires?|replaces?) .{0,12}(ceo|cfo))\b", "s"),
    ("Emissão de ações ou dívida", .55, -1, r"\b((stock|share|equity|secondary|public|common stock|convertible( senior)? notes?|at-the-market|atm) offering|(prices?|announces?|launches?|proposes?|upsizes?) .{0,50}\b(offering|convertible)|convertible (senior )?notes|(sells?|to sell|issues?) .{0,20}(new shares|convertible)|share sale)\b", "s"),
    ("Entrada num índice", .4, 1, r"\b((to join|joins?|added to|to be added to|inclusion in|set to enter) .{0,15}(s&p|nasdaq-?100|dow jones|russell))\b", "s"),
    ("Novo contrato ou parceria", .55, 1, r"(\b(picks?|selects?|taps?|chooses?|awards?)\s+§)|(\b(contract|deal|order|partnership|agreement) (with|to|for)\s+§)|(§.{0,50}\b((wins?|won|secures?|lands?|awarded|signs?|inks?|bags?|scores?|announces?|gets?|books?|nabs?|receives?|strikes?|expands?|extends?|unveils?)\b.{0,60}\b(contracts?|deals?|agreements?|orders?|partnerships?|collaborations?|alliance)|partners? with|teams? (up )?with|collaborates? with|selected (by|for|to)|chosen (by|for|to)|joins? forces))", "x"),
    ("Procura forte", .4, 1, r"\b(demand (surges?|soars?|outstrips?|booms?|jumps?|exceeds?)|record (orders|backlog|deliveries|sales|bookings|demand)|(sales|orders|deliveries|bookings|backlog) (surges?|soars?|jumps?|climbs?|doubles?|triples?|hits? record)|sold out)\b", "s"),
    ("Procura fraca", .45, -1, r"\b(demand (slows?|weakens?|slumps?|falls?|drops?|softens?|wanes?)|(sales|orders|deliveries|bookings|shipments|traffic) (falls?|drops?|slumps?|declines?|plunges?|slides?|sinks?|tumbles?|shrinks?)|(slowing|weak|weaker|sluggish) (demand|sales)|(cuts?|slashes?) (production|output|prices))\b", "s"),
    ("Corte por analistas", .35, -1, r"\b(downgrad(es?|ed)|downgrade(?!\))|(cuts?|lowers?|trims?|slash(es)?|reduces?) .{0,45}\b(price target|target price|target|pt)\b|(price )?target (is |gets? )?(cut|lowered|trimmed|slashed|reduced)|(initiat\w+|starts?|assumed) .{0,40}\b(sell|underweight|underperform)|(cut|lowered|moved) to .{0,3}(neutral|sell|hold|underweight|underperform|equal[- ]weight|market perform))\b", "s"),
    ("Melhoria por analistas", .35, 1, r"\b(upgrad(es?|ed) (to|by|from|on|at|§|.{0,25}(stock|shares))|upgraded|gets? .{0,12}upgrade|(raises?|lifts?|hikes?|boosts?|ups|increases?) .{0,45}\b(price target|target price|target|pt)\b|(price )?target (is |gets? )?(raised|lifted|hiked|increased|boosted|upped)|(initiat\w+|starts?|assumed) .{0,40}\b(buy|outperform|overweight)|(raised|moved|boosted|lifted) to .{0,3}(buy|strong[- ]buy|outperform|overweight))\b", "s"),
]
_CR = [
    ("Problema operacional ou de segurança", .8, -1, r"(§.{0,45}\b(hack(ed)?|exploit(ed)?|drained|stolen|outage|goes down|halts?|vulnerability|breach|attack)\b)|(\b(hack|exploit|outage|attack|theft) (of|on|hits?|drains?)\s+(\S+ ){0,3}§)", "x"),
    ("ETF aprovado ou lançado", .7, 1, r"(\b(approv\w+|greenlights?|launch(es|ed)?|debuts?|lists?|clears?)\b.{0,40}§.{0,25}\b(etf|etp|fund)s?\b)|(§.{0,25}\b(etf|etp)s?\b.{0,30}\b(approv\w+|launch(es|ed)?|debuts?|go(es)? live|wins?|cleared)\b)", "x"),
    ("Dinheiro a sair dos fundos", .5, -1, r"(§.{0,40}\b(etf|etp|fund|product)s?\b.{0,45}\b(outflows?|bleed\w*|shed|los(e|es|ing|t)|redemptions?|exodus|pull\w*)\b)|(\b(outflows?|redemptions?)\b.{0,30}§.{0,12}\b(etf|fund)s?)", "x"),
    ("Dinheiro a entrar nos fundos", .5, 1, r"(§.{0,40}\b(etf|etp|fund|product)s?\b.{0,45}\b(inflows?|attract\w*|pull(s|ed)? in|draws?|record (day|week)|add(s|ed)? \$)\b)|(\binflows?\b.{0,30}§.{0,12}\b(etf|fund)s?)", "x"),
    ("Grandes vendas", .5, -1, r"(\b(sells?|sold|selling|dumps?|dumped|offloads?|offloaded|unloads?|liquidates?)\b(?!-?off)\s(\S+ ){0,6}§)|(§.{0,30}\b(whales?|holders?|miners?)\b.{0,20}\b(sell|sold|dump|offload|capitulat)\w*)|(\b(whales?|holders?|miners?)\b.{0,20}\b(sell|dump|offload)\w*\b.{0,25}§)", "x"),
    ("Grandes compras", .5, 1, r"(\b(buys?|bought|adds?|acquires?|acquired|purchases?|purchased|accumulat\w+|scoops? up)\b(?! or| and sell)\s(\S+ ){0,6}§)|(§.{0,20}\b(purchases?|buys?|buying spree|treasury (buy|add|purchase)\w*)\b)|(\b(whales?|holders?)\b.{0,20}\b(accumulat|buy|scoop)\w*\b.{0,25}§)", "x"),
    ("Processo resolvido a favor", .6, 1, r"\b((judge|court|sec|doj|cftc) .{0,30}(dismiss\w*|drops?|toss\w*|ends?|clos\w+) .{0,40}(lawsuit|case|probe|investigation|suit)|(lawsuit|case|probe) .{0,20}(dismissed|dropped|tossed|closed))\b", "s"),
    ("Investigação, processo ou multa", .6, -1, r"(\b(sues?|charges?|probes?|investigates?|bans?|cracks? down on|sanctions?)\s+(\S+ ){0,3}§)|(§.{0,40}\b(faces? .{0,30}(lawsuit|probe|ban|charges)|sued|banned|delisted|delisting)\b)", "x"),
    ("Rejeição ou atraso regulatório", .5, -1, r"\b(sec|regulators?) .{0,30}(delays?|rejects?|postpones?|denies)\b", "s"),
    ("Aprovação regulatória", .6, 1, r"\b((sec|cftc|regulators?|mica|fca|bafin) .{0,35}\b(approv\w+|clear(s|ed)|grants?|greenlights?)|(wins?|gets?|receives?|secures?) .{0,30}\b(approval|licen[cs]e|clearance))\b", "s"),
    ("Emissão de ações ou dívida", .4, -1, r"\b(token unlocks?|unlocks? .{0,30}(tokens?|million)|inflation proposal)\b", "s"),
    ("Liquidações forçadas", .3, -1, r"\b(liquidations?|liquidated|long squeeze)\b", "s"),
    ("Melhoria da rede", .35, 1, r"\b((upgrade|hard fork|mainnet|update) .{0,30}(goes live|activat\w+|launch\w*|complet\w+|ships?)|(activates?|launches?|completes?|deploys?|rolls? out) .{0,40}(upgrade|hard fork|mainnet))\b", "s"),
    ("Novo contrato ou parceria", .4, 1, r"(§.{0,50}\b(partners? with|partnership|integrat(es?|ion)|teams? up|collaborat\w+|adopt(s|ed|ion) by|selected by)\b)|(\b(integrates?|adopts?|picks?|selects?|chooses?|launch(es)? .{0,25} on|expands? to|goes live on|built on|settles? on|taps?)\s+(the )?§)", "x"),
]
ACOES = [(a, b, c, R(p), t) for a, b, c, p, t in _AC]
CRIPTO = [(a, b, c, R(p), t) for a, b, c, p, t in _CR]
NAO = {"Aprovação regulatória": R(r"\b(files?|filed|filing|seeks?|seeking|appl(y|ies|ied)|submit\w*|awaits?|pending|ahead of|hopes?|eyes?|decision date|pdufa)\b"),
       "Investigação, processo ou multa": R(r"\b(freez\w+|pauses?|dismiss\w*|drops?|toss\w*|wins?|beats?|rejects?|clears?|cleared|ends?|avoids?|(§) sues|(linked|tied) to|supplier|customers? of)\b"),
       "Grandes vendas": R(r"\b(your|tells?|urges?|should|never|won.t|not|refuses?|stops?|without)\b"), "Grandes compras": R(r"\b(tax\w*|dates?|how|your|stops?|pauses?|halts?|not|options?|futures|with (their )?§|using)\b"),
       "Liquidações forçadas": R(r"\bshorts?\b"), "Problema operacional ou de segurança": R(r"\b(jump in|response|protects?|prevents?|defen[cd]\w*|helps?|thwart\w*|recover\w*|warns?|quantum|51%)\b")}
OPINIAO = R(r"upgrades?/downgrades?|\(rating (up|down)grade\)|\b(thesis|undervalued|overvalued|valuation|weekly recap|in focus|what (investors|to|it|you)|worth|too (expensive|cheap)|market cap|bulls?|bears?|breakout|weighs)\b|^\S+( \S+){0,3}: (a |the |still |why )?[A-Z][a-z]+ing\b")
ENT = re.compile(r"[§¤]")


def marcar(titulo: str, sym: str, outros: list[str]) -> str:
    """Troca o nome do ativo por § e o dos outros por ¤, para as regras saberem quem faz o quê."""
    from .noticias import chaves

    t = titulo
    for s in [sym, *[x for x in outros if x != sym]]:
        for p in chaves(s):
            t = p.sub("§" if s == sym else "¤", t)
    t = re.sub(r"\(\s*(?:[A-Za-z]+:\s*)?[§¤]?[A-Z.]*\s*\)", "", t)
    return re.sub(r"\s+", " ", t)


def evento(titulo: str, sym: str, outros: list[str] = (), cripto: bool = False) -> tuple[str, float, int] | None:
    """(acontecimento, peso 0–1, +1/−1) ou None se o título não traz nada de concreto sobre este ativo."""
    if PERGUNTA.search(titulo) or OPINIAO.search(titulo):
        return None
    t = CORTA.sub("", marcar(titulo, sym, list(outros)))
    if "§" not in t:
        return None
    talvez = bool(TALVEZ.search(t))
    for nome, peso, d, rx, tipo in (CRIPTO if cripto else ACOES):
        m = rx.search(t)
        if not m:
            continue
        if tipo == "s":  # quem faz a ação é o último nome antes dela; sem nome antes, é o primeiro a seguir
            antes = ENT.findall(t[:m.start()])
            dono = antes[-1] if antes else (ENT.search(t, m.start()) or [None])[0]
            if "analistas" in nome and re.match(r"(downgrades|upgrades|cuts?|lowers?|trims?|slash(es)?|reduces?|raises?|lifts?|hikes?|boosts?|ups|initiat\w+|starts?)\b", m.group(0), re.I):
                dono = (ENT.search(t, m.start()) or [dono])[0]  # quem corta é o banco; o visado vem a seguir
            if dono != "§":
                continue
        elif "¤" in m.group(0).split("§")[0] and nome != "Pode ser comprada":
            continue
        if nome in NAO and NAO[nome].search(t):
            continue
        return nome, peso * (0.5 if talvez else 1), d
    return None
