"""Perceber a pergunta: divide-a em partes e diz, para cada parte, que análise é precisa e com que dados.

Uma pergunta como "porque caiu a Nvidia esta semana, compara-a com a AMD e diz-me se devo vender a Solana" dá três pedidos.
Cada pedido é um dicionário simples ({"f": "porque", "syms": ["NVDA"], "dias": 7}), igual ao que uma IA de linguagem também sabe escrever.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from difflib import get_close_matches

from . import cerebro as B
from . import dados as D

FERRAMENTAS = ("ativo", "comparar", "lista", "porque", "cenario", "tema", "padrao", "chega", "hipotese", "relacao", "carteira", "mercado", "noticias", "agenda",
               "plano", "custos", "impostos", "epoca", "melhor", "termo", "dividir", "nunca", "resumo", "erros", "resultados", "funciona", "conversa", "corrida", "alvos", "rapida", "mudou")
ETF_DE = {"GC=F": "GLD", "SPY": "SPY", "^STOXX50E": "VGK"}  # o que se compra quando se fala do ouro ou da bolsa inteira
PEDE_ATIVO = ("ativo", "porque", "padrao", "chega", "hipotese", "epoca", "comparar", "relacao")


def n(t: str) -> str:
    return unicodedata.normalize("NFD", t.lower()).encode("ascii", "ignore").decode()


def _pos(t: str) -> str:
    """Sem acentos e em minúsculas, mas com o mesmo comprimento: as posições servem para os dois textos."""
    return "".join((n(c) or " ")[:1] for c in t)


# palavras portuguesas que também são símbolos na bolsa: só contam em maiúsculas
COMUNS = {"a", "e", "o", "se", "de", "da", "do", "em", "no", "na", "ou", "so", "all", "on", "it", "u", "s", "t", "f", "m", "c", "d", "p", "j", "ma", "mo", "pm", "br", "cb", "ip", "now", "net", "well", "low", "app",
          "key", "ice", "este", "sou", "sera", "ate", "tem", "sol", "has", "are", "dia", "mar", "ser", "ver", "vai", "bem", "cat", "gas", "com", "fui", "fora", "link", "cost", "open", "team", "real", "core", "ever", "eat",
          "trump", "sui", "jup", "ena", "dot", "ada", "fas", "lei", "mas", "ha", "ai", "ia", "etf", "usd", "eur", "irs", "ceo", "ipo", "vix", "app", "eua", "bce", "fed", "ouro", "nos", "seu", "nem", "sao", "low"}
MAIUSCULAS = {"IA", "AI", "ETF", "USD", "EUR", "IRS", "CEO", "IPO", "EUA", "BCE", "FED", "APP", "OK", "PDF", "USDC", "A", "E", "O", "UE", "VIX", "RSI", "PIB", "NÃO", "SIM"}
APELIDOS = {"google": "GOOGL", "facebook": "META", "instagram": "META", "whatsapp": "META", "youtube": "GOOGL", "amazon": "AMZN", "tsmc": "TSM", "taiwan semi": "TSM", "coca cola": "KO", "cocacola": "KO", "pepsi": "PEP",
            "mcdonalds": "MCD", "mcdonald s": "MCD", "disney": "DIS", "jp morgan": "JPM", "jpmorgan": "JPM", "bitcoins": "BTC", "etherium": "ETH", "ether": "ETH", "ripple": "XRP", "eli lilly": "LLY", "lilly": "LLY", "exxon": "XOM",
            "visa": "V", "mastercard": "MA", "micron": "MU", "broadcom": "AVGO", "walmart": "WMT", "costco": "COST", "netflix": "NFLX", "uber": "UBER", "berkshire": "BRK.B", "buffett": "BRK.B", "chainlink": "LINK", "boeing": "BA",
            "nvidea": "NVDA", "microestrategia": "MSTR", "microstrategy": "MSTR", "delta air": "DAL", "target": "TGT", "ford": "F", "at&t": "T", "ibm": "IBM", "amd": "AMD", "polkadot": "DOT", "shiba": "SHIB", "binance coin": "BNB"}
GENERICOS = {"general", "first", "american", "united", "international", "global", "super", "applied", "advanced", "western", "energy", "capital", "digital", "royal", "southern", "delta", "target", "block", "carnival", "constellation",
             "public", "progressive", "discover", "simon", "marvell", "northern", "national", "standard", "trade", "union", "waste", "dollar", "arista", "vertical", "realty", "social", "banco", "bank", "charles", "morgan", "state", "ventura",
             "monster", "liberty", "principal", "regions", "citizens", "market", "power", "service", "texas", "virtu", "viva", "corning", "summit", "alliance", "consolidated", "universal", "phillips", "news", "prime"}

SETORES = [  # (padrão, setores da app)
    (r"inteligencia artificial|\bia\b|\bai\b", ["chips", "tecnologia"]), (r"chips?\b|semicondutor", ["chips"]), (r"tecnolog|software|\btech\b", ["tecnologia"]), (r"banca\b|\bbancos?\b|bancari", ["banca"]),
    (r"financeir", ["serviços financeiros", "banca"]), (r"petrolif|petroleo e gas|energia\b|empresas de petroleo", ["energia"]), (r"\bdefesa\b|armament|\bmilitar|aeroespac|armas\b", ["aeroespacial e defesa"]),
    (r"farmac|medicament", ["farmacêutica"]), (r"biotec", ["biotecnologia"]), (r"\bsaude\b|hospita", ["saúde", "farmacêutica", "biotecnologia"]), (r"retalho|\blojas\b|supermercad", ["retalho"]), (r"aviacao|aereas?\b|companhias de avi", ["aviação"]),
    (r"automove|\bcarros\b|eletricos", ["automóveis"]), (r"seguros\b|seguradora", ["seguros"]), (r"imobiliar", ["imobiliário"]), (r"\bmedia\b|streaming|entreten", ["media"]), (r"telecom", ["telecomunicações"]),
    (r"mineracao|mineiras|metais\b", ["metais e mineração"]), (r"eletricidade|\bagua\b|utilities", ["eletricidade, gás e água"]), (r"hotel|hoteis|restaura|viagens|turismo|cruzeiro", ["hotéis, restauração e lazer"]),
    (r"bebidas", ["bebidas"]), (r"alimenta|comida", ["alimentação"]), (r"luxo|\bmoda\b", ["moda e luxo"]), (r"ligadas a cripto|mineiros de bitcoin", ["empresas ligadas à cripto"]), (r"quimic", ["química"]), (r"\btabaco", ["tabaco"]),
    (r"transportes?\b|logistica", ["logística e transportes", "transporte rodoviário e ferroviário", "transporte marítimo"]), (r"\bconstru", ["construção", "materiais de construção"]), (r"\bmaquinas", ["máquinas"])]

# o que move os mercados e tem preço na app
MOTORES = [(r"\bouro\b", "GC=F"), (r"petroleo\b|barril|brent|crude", "CL=F"), (r"\bdolar\b(?!es)", "DX-Y.NYB"), (r"\bcobre\b", "HG=F"), (r"\bvix\b|medo na bolsa", "^VIX"),
           (r"bolsa europeia|bolsas europeias|\beuropa\b", "^STOXX50E"), (r"(bolsa|mercado|mercados|bolsas|wall street|acoes americanas)\b", "SPY")]
NOME_MOTOR = {"GC=F": "o ouro", "CL=F": "o petróleo", "DX-Y.NYB": "o dólar", "HG=F": "o cobre", "^VIX": "o medo na bolsa", "^STOXX50E": "a bolsa europeia", "SPY": "a bolsa americana", "^TNX": "os juros da dívida americana"}

TEMAS = [  # (padrão, tema, variante) para "e se …"
    (r"(fed|reserva federal|juros|taxas de juro).*(cort|desc|baix)|(cort|desc|baix)\w* (d?os |as |de )?(juros|taxas)", "fed", "cut"), (r"(fed|reserva federal|juros|taxas de juro).*(sub|aument|alt)|(sub|aument)\w* (d?os |as |de )?(juros|taxas)", "fed", "hike"),
    (r"inflacao.*(sub|aument|dispar|alta)|(sub|aument)\w* (d?a )?inflacao", "inflation", "+"), (r"inflacao.*(desc|baix|cai)|(desc|baix|cai)\w* (d?a )?inflacao", "inflation", "-"),
    (r"cessar.?fogo|\bpaz\b|acabar a guerra|guerra.*(acab|termin)", "geo", "peace"), (r"guerra|conflito|escalada|invasao|ataque militar", "geo", "-"), (r"acordo comercial", "trade", "deal"), (r"tarifas?", "trade", "+"),
    (r"recessao|crise economica|crash|colapso", "recessao", "-"), (r"(bolha|investimento em|gastos? em).*(ia\b|inteligencia artificial)|(ia|inteligencia artificial).*(rebent|bolha|desiludir|falh)", "ai", "-"),
    (r"petroleo.*(sub|dispar|aument)", "oil", "+"), (r"petroleo.*(desc|cai|baix)", "oil", "-"), (r"dolar.*(sub|fort)", "dollar", "+"), (r"dolar.*(desc|cai|baix|frac)", "dollar", "-")]

NUMS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "doze": 12, "quinze": 15, "vinte": 20}
MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
_CD = r"(?:cai|caiu|cair|caem|cairam|caindo|caia|caisse|caido|desc\w*|desce\w*|queda|quedas|perd\w+|afund\w+|desab\w+|baix(?:a|ar|ou|aram|asse|am)\b|tomb\w+|tombo|recu\w+|vermelho|derret\w+|crash)"
DESCE = r"\b" + _CD
_CS = r"(?:sub(?:iu|ir|iram|a|isse|ida|idas|indo|ido)|sobe\w*|ganh(?:ar|ou|aram|asse)|dispar\w+|valoriz\w+|salt\w+|verde|recuper\w+|dobr\w+|duplic\w+)\b"
SOBE = r"\b" + _CS


def _achar_pos(texto: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    t = " " + re.sub(r"[^a-z0-9&. ]", " ", _pos(texto)) + " "
    for m in re.finditer(r"[A-Za-z][A-Za-z.\-]*", texto):
        w = m.group().rstrip(".-")
        u = w.upper()
        if u in D.FECHOS and "=" not in u and u not in MAIUSCULAS and (w == u and len(w) > 1 and not (texto.isupper() and n(w) in COMUNS) or n(w) not in COMUNS and len(w) >= 3):
            out.append((m.start(), u))
    limpo = t.replace(".", " ")
    for s, nm in D.CRIPTO.items():
        for m in re.finditer(rf" {re.escape(n(nm))} ", limpo) if len(nm) > 3 or s in ("XRP", "BNB") else ():
            out.append((m.start(), s))
    if m := re.search(r" (na|a|de|da|em|minha|ou|e|com) sol ", limpo):
        out.append((m.start() + 3, "SOL"))
    for ap, s in APELIDOS.items():
        if s in D.FECHOS and (m := re.search(rf" {re.escape(ap)} ", t if "&" in ap else limpo)):
            if ap not in ("target", "ford") or re.search(rf"(da|na|a) {ap} ", limpo):
                out.append((m.start(), s))
    for s in D.UNIVERSO:
        nm = re.sub(r"[^a-z0-9 ]", "", n(B.nome(s))).strip()
        prim = nm.split(" ")[0] if nm else ""
        if len(nm) >= 4 and (m := re.search(rf" {re.escape(nm)} ", limpo)) or len(prim) >= 5 and prim not in GENERICOS and (m := re.search(rf" {re.escape(prim)} ", limpo)):
            out.append((m.start(), s))
    vistos: dict[str, int] = {}
    for i, s in sorted(out):
        if s == "GOOG" and "GOOGL" in {x for _, x in out}:
            continue
        vistos.setdefault(s, i)
    return [(i, s) for s, i in vistos.items() if not s.startswith("^")]


def _parecido(texto: str) -> list[str]:
    """Nomes mal escritos ("nvidea", "bitcoim"): só se nada mais bateu certo e a palavra vem a seguir a um artigo ou com maiúscula."""
    nomes: dict[str, str] = {n(v): s for s, v in D.CRIPTO.items() if len(v) > 4}
    for s in list(D.UNIVERSO)[:250]:
        p = re.sub(r"[^a-z0-9 ]", "", n(B.nome(s))).split(" ")[0]
        if len(p) >= 5 and p not in GENERICOS and s in D.FECHOS:
            nomes.setdefault(p, s)
    out = []
    for m in re.finditer(r"\b(?:na|da|a|em|de|comprar|vender|sobre|ou|e|com)\s+([A-Za-zÀ-ú]{5,})|\b([A-ZÀ-Ú][a-zà-ú]{4,})", texto):
        w = n(m.group(1) or m.group(2))
        if w in VOCAB or w.upper() in D.FECHOS or w in APELIDOS:
            continue
        g = get_close_matches(w, nomes, 1, 0.84)
        if g and g[0][0] == w[0]:
            out.append(nomes[g[0]])
    return list(dict.fromkeys(out))


VOCAB = {"compra", "comprar", "vender", "bolsa", "cripto", "criptomoeda", "criptomoedas", "moeda", "moedas", "empresa", "empresas", "acoes", "mercado", "semana", "energia", "carteira", "tecnologia", "melhor", "melhores", "quais", "quanto",
         "quando", "porque", "compara", "mostra", "analise", "explica", "preco", "noticias", "resultados", "dinheiro", "euros", "dolares", "ganhar", "perder", "subir", "descer", "media", "maximo", "minimo", "apple", "costco", "minha", "minhas",
         "lista", "defesa", "saude", "banca", "retalho", "guerra", "inflacao", "juros", "revolut", "trading", "medio", "longo", "curto", "prazo", "outra", "outras", "todas", "todos", "mundo", "america", "europa", "china", "russia", "ucrania"}


def achar(texto: str) -> list[str]:
    s = [x for _, x in sorted(_achar_pos(texto))]
    return list(dict.fromkeys(s + _parecido(texto)))[:8]


def _numero(s: str) -> float | None:
    s = s.strip().replace("\u202f", " ")
    s = re.sub(r"(?<=\d)[ .](?=\d{3}(\D|$))", "", s).replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


NUM = r"(\d{1,3}(?:[ .\u202f]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)"


def montante(t: str) -> float | None:
    m = re.search(NUM + r"\s*(mil|k|m)?\s*(€|euros?\b|eur\b|usdc\b|paus\b)", t) or re.search(r"\b()(mil)\s*(€|euros?\b|eur\b|usdc\b)", t)
    if not m:
        return None
    v = _numero(m.group(1)) if m.group(1) else 1
    return v * (1e6 if m.group(2) == "m" else 1000 if m.group(2) else 1) if v else None


def percentagem(t: str) -> float | None:
    m = re.search(NUM + r"\s*(%|por cento|pontos)", t)
    v = _numero(m.group(1)) if m else None
    if v is None:
        if re.search(r"\b(para|pela) metade\b", t):
            return -0.5
        if re.search(r"\b(dobr|duplic)\w+", t):
            return 1.0
        return None
    ini = t[max(0, m.start() - 60):m.start()] + " " + t[m.end():m.end() + 14]
    d, s = [x.start() for x in re.finditer(DESCE, ini)], [x.start() for x in re.finditer(SOBE, ini)]
    neg = bool(d) and (not s or d[-1] > s[-1]) or re.search(r"-\s*$", t[:m.start()])
    return -v / 100 if neg else v / 100


def periodo(t: str) -> tuple[int, str] | None:
    """(dias de calendário, como se diz)."""
    m = re.search(r"\b(\d+|" + "|".join(NUMS) + r")\s*(dias?|semanas?|mes(?:es)?|anos?|sessoes)\b", t)
    if m:
        k = int(m.group(1)) if m.group(1).isdigit() else NUMS[m.group(1)]
        u = m.group(2)
        f = 365 if u.startswith("ano") else 30 if u.startswith("mes") else 7 if u.startswith("sem") else 1
        nome = {365: ("ano", "anos"), 30: ("mês", "meses"), 7: ("semana", "semanas"), 1: ("dia", "dias")}[f][k != 1]
        if k * f:
            return min(3650, k * f), f"{'nos últimos' if f != 7 else 'nas últimas'} {k} {nome}" if k != 1 else {365: "num ano", 30: "num mês", 7: "numa semana", 1: "no último dia"}[f]
    hoje = date.today()
    if re.search(r"este ano|desde (o inicio do ano|janeiro)|no ano em curso", t):
        return max(1, (hoje - date(hoje.year, 1, 1)).days), "desde janeiro"
    if m := re.search(r"desde (o inicio de |o ano de )?(20[12]\d)\b", t):
        return min(3650, (hoje - date(int(m.group(2)), 1, 1)).days), f"desde {m.group(2)}"
    if m := re.search(r"desde (" + "|".join(MESES) + ")", t):
        k = MESES.index(m.group(1)) + 1
        a = hoje.year if k <= hoje.month else hoje.year - 1
        return max(1, (hoje - date(a, k, 1)).days), f"desde {('março' if k == 3 else m.group(1))}"
    for p, d, x in ((r"\bhoje\b|\bagora mesmo\b|\bontem\b|neste dia", 1, "no último dia"), (r"semana", 7, "numa semana"), (r"trimestre", 91, "em três meses"), (r"semestre", 182, "em seis meses"), (r"\bmes\b", 30, "num mês"), (r"\bano\b|anual", 365, "num ano")):
        if re.search(p, t):
            return d, x
    return None


def quantos(t: str) -> int | None:
    m = re.search(r"\btop\s*(\d+)|\b(\d{1,2}|" + "|".join(k for k in NUMS if k not in ("um", "uma")) + r")\s+(?:\w+ )?(?:melhores|piores|maiores|mais|acoes|empresas|moedas|criptos?|criptomoedas|opcoes|ideias|sugestoes|que)", t)
    if not m:
        return None
    x = m.group(1) or m.group(2)
    k = int(x) if x.isdigit() else NUMS[x]
    return max(1, min(25, k))


def setores(t: str) -> tuple[list[str], list[str]]:
    """(os que quer, os que não quer)"""
    sim, nao = [], []
    for p, v in SETORES:
        if m := re.search(p, t):
            antes = t[max(0, m.start() - 34):m.start()]
            (nao if re.search(r"\b(sem|nao|exceto|menos|fora|tirando|nada)\b[^,]*$", antes) else sim).extend(v)
    if {"tecnologia"} <= set(sim) and re.search(r"inteligencia artificial|\bia\b", t) and not re.search(r"tecnolog", t):
        sim = ["chips", "tecnologia"]
    return list(dict.fromkeys(sim)), list(dict.fromkeys(nao))


def filtros(t: str) -> tuple[list[list], str | None, bool]:
    """Condições [medida, sinal, valor], a medida por que se ordena e se é do maior para o menor."""
    f: list[list] = []
    ordem, desc = None, True

    def perto(p: str) -> float | None:  # o número com % que vem logo a seguir a esta ideia
        m = re.search("(?:" + p + r")[^,;?]{0,40}?" + NUM + r"\s*(%|por cento)", t)
        return _numero(m.group(m.lastindex - 1)) / 100 if m else None
    if m := re.search(r"\bnota (?:acima|superior|maior|mais)(?: alta)?(?: d[eo]| a| que| do que)* ?(\d+)", t):
        f.append(["nota", ">", float(m.group(1))])
    if m := re.search(r"(?:custem?|preco|valham?|abaixo|menos)[^,;?%]{0,24}?" + NUM + r"\s*(?:€|euros|dolares|\$)", t):
        if re.search(r"menos|abaixo|ate|inferior|barat", m.group()):
            f.append(["preco", "<", _numero(m.group(1))])
    if re.search(r"vendas?[^,;?]{0,18}(cresc|aument|sub)|cresc\w*[^,;?]{0,12}(vendas|receita|negocio)|(que|a) (mais )?cresc|crescimento", t):
        v = perto(r"cresc\w*|crescimento|vendas")
        f.append(["cresce", ">", v or 0.0])
        ordem = "cresce"
    if re.search(r"(mais|maior(es)?) lucros?\b", t):
        f.append(["lucro", ">", 0.0])
        ordem = "lucro"
    elif re.search(r"\blucrativ|(dao|deem|tenham|com|ter|tem) (muito |bons? |grandes? )?lucros?\b(?! de)|ganh(am|em) dinheiro|rentave", t) and "lucro pequeno" not in t:
        f.append(["lucro", ">", 0.0])
    if m := re.search(r"\bp/?e\b|preco face ao lucro|multiplo", t):
        k = re.search(r"(?:abaixo|menos|inferior|menor)[^0-9]{0,14}(\d+)|(?:<)\s*(\d+)", t[m.start():])
        f.append(["pe", "<", float(k.group(1) or k.group(2))] if k else ["pe", ">", 0.0])
        ordem, desc = "pe", bool(re.search(r"\b(alto|altos|elevad|mais car)", t))
    elif re.search(r"\bbarat[ao]s? (para|face a)o? ?(o )?(lucro|que ganham)", t):
        f.append(["pe", ">", 0.0])
        ordem, desc = "pe", False
    if re.search(r"(pouca|sem|menos|baixa|nenhuma) divida|divida (baixa|pequena)|pouco endividad", t):
        f.append(["divida", "<", 0.5])
        ordem, desc = ("divida", False) if not ordem else (ordem, desc)
    elif re.search(r"(muita|mais|maior) divida|endividad", t):
        ordem, desc = "divida", True
    if re.search(r"analistas", t):
        f.append(["previsao", ">", perto(r"analistas") or 0.0])
        ordem, desc = ("previsao", True) if not ordem else (ordem, desc)
    if re.search(r"margem|margens", t):
        f.append(["margem", ">", perto(r"margem|margens") or 0.0])
        ordem = "margem"
    if re.search(r"(mex|oscil|abal|agit|salt)\w*[^,;?]{0,6}\b(pouco|menos)|(nao|sem) (se )?(mex|oscil|salt)\w* (muito|demais)|\bcalm[ao]s?\b|estave(l|is)|menos arriscad|mais segur|pouco arriscad|baixo risco|pouco risco|defensiv", t):
        f.append(["atr", "<", perto(r"mex\w*|oscil\w*") or 0.022])
        ordem = ordem or "atr"
        desc = ordem != "atr"
    elif re.search(r"(mex|oscil|salt)\w*[^,;?]{0,6}\b(muito|mais)|mais arriscad|mais agitad|volat", t):
        ordem = ordem or "atr"
    if re.search(r"\b(em|com) (tendencia de )?subida\b|tendencia de subida|acima da media", t):
        f.append(["tend", ">", 0.0])
    if re.search(r"em queda\b|abaixo da media|tendencia de (queda|descida)", t):
        f.append(["tend", "<", 0.0])
    if re.search(r"(perto|proxim\w+|junto) d[oae]s? (maximo|recorde|topo)|em maximos", t):
        f.append(["maximo", ">", -0.05])
    elif re.search(r"longe d[oae]s? (maximo|recorde|topo)|\bbarat|em desconto|abaixo d[oe]s? (maximo|recorde)", t):
        ordem, desc = ordem or "maximo", False if not ordem else desc
    if re.search(r"europeia|na europa|em euros\b", t):
        f.append(["europa", ">", 0.5])
    if re.search(r"boas noticias|noticias (boas|positivas)", t):
        f.append(["tom", ">", 0.05])
        ordem = ordem or "tom"
    if re.search(r"mas noticias|noticias (mas|negativas)", t):
        f.append(["tom", "<", -0.05])
        ordem, desc = (ordem, desc) if ordem else ("tom", False)
    if re.search(r"em saldo|recuaram|em pausa", t):
        f.append(["saldo", ">", 0.5])
    if re.search(r"(que|para) (sejam|sao|estejam|estao)[^,;?]{0,12}(compra|comprar)\b", t):
        f.append(["compra", ">", 0.5])
    if re.search(r"sem resultados|nao apresent\w+ (contas|resultados)", t):
        f.append(["sem_res", ">", 0.5])
    if re.search(r"mais fortes?\b|\bfortes\b|que lideram|lideres", t):
        ordem = ordem or "forca"
    # quanto subiram ou caíram, cada movimento com o seu prazo ("subiram 50% este ano mas caíram este mês")
    outros = {x[0] for x in f}
    for seg in re.split(r"\bmas\b|[,;]|\be\b", t):
        mv = re.search(rf"(mais )?({DESCE}|{SOBE})( mais)?", seg)
        if not mv or re.search(r"(vendas|receita|lucros?)[^,;?]{0,12}$", seg[:mv.start()]) or outros & {"tend", "saldo", "cresce"} and not re.search(r"\b(que|mais|e|ja)\b[^,;?]{0,14}$", seg[:mv.start()] + "") and not re.search(r"\bmais\b", mv.group()):
            continue
        baixo = bool(re.search(DESCE, mv.group()))
        lim = percentagem(seg) if re.search(NUM + r"\s*(%|por cento)", seg[mv.start():]) else None
        per = periodo(seg)
        f.append(["ret", "<" if baixo else ">", lim if lim is not None else 0.0, *([per[0], per[1]] if per else [])])
        if re.search(r"\bmais\b(?! de)", seg[max(0, mv.start() - 8):mv.end() + 8]) or not ordem:
            ordem, desc = "ret", not baixo
    if re.search(r"\b(piores|pior)\b", t) and not ordem:
        ordem, desc = "nota", False
    return f, ordem, desc


def alvo_preco(t: str) -> float | None:
    m = re.search(r"\b(?:cheg\w+|atin\w+|bat\w+|volt\w+|pass\w+|ultrapass\w+|ir|vai|toc\w+)\b[^,;?]{0,30}?\b(?:aos?|os|nos|a|de|dos)\s+" + NUM + r"\s*(mil|k|milhoes|milhao)?(?!\s*(?:%|por cento|dias|semanas|meses|anos|mes|ano))", t)
    if not m:
        return None
    v = _numero(m.group(1))
    if v is None or v in range(2020, 2036) and not m.group(2):
        return None
    return v * (1000 if m.group(2) in ("mil", "k") else 1e6 if m.group(2) else 1)


GATILHO = (r"(?:(?:a |as |os )?\d{1,2} (?:melhores|piores)\b|qua(?:l|is)\b|quant[oa]s?\b|quando\b|porque\b|por que\b|como\b|o que\b|onde\b|em que\b|diz(?:-me|e)?\b|mostra(?:-me)?\b|compara\w*|devo\b|vale a pena|sera que|explica(?:-me)?\b|faz(?:-me)?\b|d(?:a|iz)-me\b"
           r"|ha (?:alguma|algum)\b|a que preco\b|e se\b|se (?:eu|a|o|as|os|houver)\b|analisa\w*|procura\w*|encontra\w*|quero saber|queria saber|vendo\b|compro\b|lista\w*|resume\w*)")


def partes(texto: str) -> list[str]:
    p = _pos(texto)
    cortes = {0, len(texto)}
    for m in re.finditer(r"[?!;\n]+|\.(?=\s|$)", p):
        cortes.add(m.end())
    for m in re.finditer(r"(?:,\s*(?:e\s+|e tambem\s+|e depois\s+|mas\s+|depois\s+)?|\s+e\s+(?:tambem\s+|depois\s+)?|\s+(?:depois|e ainda)\s+)(?=" + GATILHO + ")", p):
        cortes.add(m.end() - (len(m.group()) - len(m.group().lstrip(", ")) if "e se" == p[m.end():m.end() + 4] else 0))
    c = sorted(cortes)
    v = [texto[a:b].strip(" ,;\n") for a, b in zip(c, c[1:])]
    v = [re.sub(r"\s+(e|mas|depois|e também|e depois)$", "", x, flags=re.I).strip(" ,") for x in v if re.search(r"\w{2}", x)]
    out: list[str] = []
    for x in v:  # uma condição ("se a Bitcoin cair 10%") só faz sentido com a pergunta ao lado
        a = n(x)
        so_se = lambda z: bool(re.match(r"(e )?(se|quando|sempre que|caso) ", z)) and not z.rstrip().endswith("?")  # noqa: E731
        if out and so_se(n(out[-1])) and not re.search(r"\?\s*$", out[-1]):
            out[-1] += ", " + x
        elif out and so_se(a) and re.search(r"(o que (e que )?(acontece|me acontece|faco)|como (fica|e que fica|reage)|quanto (perco|ganho|cai|sobe)|devo)[^?]*$", n(out[-1])) and not out[-1].endswith("?"):
            out[-1] += " " + x
        else:
            out.append(x)
    return out[:5] or [texto]


def _um(texto: str, ant: dict | None) -> dict:
    t = re.sub(r"\s+", " ", n(texto.replace("€", " euros "))).strip()
    q = lambda *p: any(re.search(x, t) for x in p)  # noqa: E731
    syms = achar(texto)
    p: dict = {"f": None, "syms": syms}
    per, pct, eur = periodo(t), percentagem(t), montante(t)
    if q(r"(por|cada|todas as|a) semana") and eur:
        p["semanal"] = True
    cri, aco = q(r"\bcripto|\bmoedas?\b|\bcoins?\b|revolut"), q(r"\bac(ao|oes)\b|\bempresas?\b|\bbolsa\b|trading ?212")
    p["classe"] = "crypto" if cri and not aco else "stock" if aco and not cri else None
    if per:
        p["dias"], p["quando"] = per
    if eur:
        p["euros"] = eur
    sim, nao = setores(t)
    tema = next(((i, v) for pa, i, v in TEMAS if re.search(pa, t)), None)
    motor = next((s for pa, s in MOTORES if re.search(pa, t)), None)
    minhas = q(r"\bcarteira\b", r"\b(minhas?|meus?)\b (compras|acoes|moedas|investimentos?|dinheiro|posic|cripto)", r"o que (eu )?(ja )?(tenho|comprei)", r"\bas que tenho\b", r"\btenho (comprad|investid)")
    se = q(r"\b(e se|se|caso|quando|sempre que|impacto|efeito|consequencia|aguenta\w*|resiste\w*|com uma (queda|subida)|numa (queda|subida))\b")
    mexe = q(DESCE, SOBE)
    f, ordem, desc = filtros(t)
    ident = bool(sim or nao or [x for x in f if x[0] != "ret"])

    def fica(nome: str, **k) -> dict:
        p["f"] = nome
        p.update({a: b for a, b in k.items() if b is not None})
        return p

    if q(r"^(ola|oi|hey|boas|viva|obrigad\w+|valeu|ok|certo|fixe|adeus|ate (logo|amanha))[ !.,]*$", r"^quem es tu", r"o que (e que )?(sabes|consegues|podes) (fazer|responder)", r"que perguntas"):
        return fica("conversa")
    if not syms and (q(r"^(bom dia|boa tarde|boa noite)", r"\bnovidades\b", r"\bresumo (do dia|de hoje|da semana)|^resumo\b", r"o que (e que )?(tenho|devo|ha) (de |para |a )?fazer")):
        return fica("resumo")
    if not syms and q(r"\b(errou|erraste|erros?|falhou|falhaste|falhas|perdeste|perdi)\b", r"corr(eu|eram) mal"):
        return fica("erros")
    if not syms and q(r"resultados? (da|desta) app", r"correr a app", r"a app (esta|tem|vai)", r"\bir bem\b", r"taxa de acerto", r"^(os )?resultados\W*$", r"mostra\w* os resultados"):
        return fica("resultados")
    if q(r"o que (e que )?mudou|que mudancas|alguma novidade"):
        return fica("mudou")
    if q(r"\bimpostos?\b|\birs\b|declarar|mais.?valias|\bfinancas\b"):
        return fica("impostos")
    if not syms and q(r"comiss|\btaxas? (de|da|na|cobr)|\bcustos?\b|quanto (pago|custa) (de|por|para|em|comprar)|\bfees?\b|cambio"):
        return fica("custos")
    if syms and q(r"\b(minha|meu|eu)\b") and q(r"recuper|voltar (ao|a) (preco|zero|que)|deixar de perder|sair a ganhar"):
        return fica("chega", meu=True)
    if len(syms) == 1 and (cri or aco) and q(r"\b(acoes|empresas|moedas|criptos|criptomoedas)\b[^?]*\b(que|mais|menos|melhor(es)?)\b[^?]*\b(que|do que|como)\b"):
        m = ("atr" if q(r"mex|oscil|arrisc|calm|segur|volat") else "cresce" if q(r"cresc|vendas") else "nota" if q(r"\bnota\b|melhor") else "ret")
        menos = q(r"\bmenos\b|mais (calm|segur)") != (m == "ret" and q(DESCE))
        return fica("lista", ref=syms[0], filtros=[[m, "<" if menos else ">", 0.0]], ordem=m, desc=not menos, n=quantos(t))
    if q(r"\btivesse|\bteria\b|\btinha ganho|se (eu )?(investisse|comprasse|metesse|pusesse)", r"(por|todos os|cada) (mes|semana)\b.*(eur|invest|met|p[ou]r)|euros? (por|todos os|todas as|cada) (mes|semana)"):
        p["mensal"] = q(r"(por|todos os|cada|ao) mes(es)?\b")
        return fica("hipotese")
    if not syms and q(r"prejuizo|perda|a perder") and q(r"vend|nunca|espero|aguardo") and q(r"nunca|so vend|espero|aguardo"):
        return fica("nunca")
    perde_ganha = q(r"quanto (e que )?(posso |vou |e que )?(perd|ganh)\w*|dividi")
    if eur and syms and perde_ganha and not q(r"\btivesse\b"):
        return fica("plano", pct=pct)
    if pct is not None and pct > 0 and not eur and q(r"\bvend\w+|\btir(o|ar|e)\b|realiz") and q(r"esper|\bou\b|melhor|compensa|vale a pena"):
        return fica("alvos")
    if not syms and q(r"mais (depressa|rapid)|rapidamente|em poucos dias") and q(r"ganh|lucr|sub|\d ?%"):
        return fica("rapida", pct=abs(pct) if pct else 0.03)
    if syms and q(r"(melhor|pior)(es)? dias?\b(?! da semana)|dias? em que mais"):
        return fica("ativo", foco="dias")
    if syms and (q(r"desde o (maximo|topo|recorde)|(abaixo|longe) d[oe]s? (maximo|recorde|topo)|maiores quedas") or q(r"quanto tempo|recuper") and (pct or 0) < 0):
        return fica("ativo", foco="quedas", pct=pct)
    dir_ = next(((i, v) for pa, i, v in (("inflacao", "inflation", "+"), (r"juros|\bfed\b", "fed", "hike"), ("guerra", "geo", "-"), ("petroleo", "oil", "+"), (r"dolar\b", "dollar", "+"), ("tarifas?", "trade", "+"), ("recessao", "recessao", "-")) if re.search(pa, t)), None)
    if dir_ and not syms and q(r"\b(vai|vao|pode|podem|costuma\w*)? ?(fazer|faz|fazem) .*(cair|subir|descer)|\bafeta\w*|\bprejudica\w*|\binfluencia\w*"):
        return fica("tema", tema=dir_[0], variante=(tema[1] if tema and tema[0] == dir_[0] and q(r"(cort|desc|baix)\w* (os |d[eo]s? )?juros") else dir_[1]), setores=sim or None, minhas=minhas or None)
    todas = q(r"\b(criptos?|criptomoedas|moedas|acoes|empresas)\b.*\b(menos|mais)\b.*\b(quando|se)\b")
    if todas and se and mexe and (syms or motor):
        return fica("cenario", causa=(syms or [motor])[0], pct=pct if pct is not None else -0.1 if q(DESCE) else 0.1, todas=True, desc=q(r"\bmais\b.*\b(quando|se)\b"))
    if not syms and motor and q(r"costuma|melhor(es)? mes|\bnatal\b|\bverao\b|janeiro|sazonal") and q(r"\bmes\b|\bnatal\b|\bverao\b|" + "|".join(MESES)):
        return fica("epoca", syms=[motor])
    if len(syms) + bool(motor) > 1 and motor in ("GC=F", "CL=F", "SPY", "^STOXX50E") and q(r"\bou\b|\bvs\b|versus|compar|melhor (do )?que|bate|contra\b") and not (se and mexe):
        return fica("corrida", syms=[*syms, motor])
    if q(r"longo prazo|(para|durante) (varios|muitos|\d+) anos|reforma\b") and not eur and not (len(syms) and not q(r"quais|que ac")):
        return fica("lista", longo=True, setores=sim or None, filtros=[["lucro", ">", 0.0], ["cresce", ">", 0.08], ["tend", ">", 0.0], ["atr", "<", 0.03]], ordem="cresce", desc=True, n=quantos(t), classe="stock")
    if q(r"melhor(es)? (mes|dia|altura do ano|epoca)|pior(es)? (mes|dia da semana)|que mes|dia da semana|sazonal|costuma\w* .*\b(em|no|nos) (" + "|".join([*MESES, "natal", "fim do ano", "verao"]) + ")"):
        return fica("epoca")
    alvo = alvo_preco(t)
    if syms and (alvo and not eur or q(r"\b(chega\w*|atin\w+|volta\w*|recuper\w+|bat\w+)\b[^?]*(maximo|recorde|topo)", r"previs|preves|prever|onde (e que )?(vai )?estar", r"\bvai (continuar a )?(subir|cair|descer|recuperar|disparar|chegar)", r"ate onde|quanto (e que )?(pode|vai) (subir|cair|descer|perder|ganhar|valer)",
                                           r"(chance|probabilidade|hipotese)s? de")):
        if q(r"maximo|recorde|topo"):
            p["maximo"] = True
        return fica("chega", preco=alvo, pct=pct)
    # "se X cair 10%, o que acontece a Y"
    if se and (mexe or tema) and (tema or motor or len(syms) > 1 or syms and (minhas or q(r"\boutras?\b|resto|\bcripto\b|mercado"))) or tema and q(r"impacto|efeito|afeta|consequencia|ganha com|ganham com|perde com|perdem com|benefici|prejudic"):
        causa, alvos = None, list(syms)
        c = re.search(r"\b(?:e se|se|caso|quando|sempre que|queda|subida|de)\b(.*)", t)
        dep = achar(texto[c.start():] if c and len(t) == len(texto) else texto) if syms else []
        if syms and (not motor or not re.search(next(pa for pa, s in MOTORES if s == motor), (c.group(1) if c else t)[:28])):
            causa = (dep or syms)[0]
            alvos = [x for x in syms if x != causa]
        elif motor:
            causa = motor
        if causa and (pct is not None or not tema or causa in D.CRIPTO):
            baixo = q(DESCE)
            return fica("cenario", causa=causa, pct=pct if pct is not None else (-0.1 if baixo else 0.1), alvos=alvos, minhas=minhas or None)
        if tema:
            return fica("tema", tema=tema[0], variante=tema[1], setores=sim or None, alvos=alvos or None, minhas=minhas or None)
    if syms and q(r"costuma", r"das outras vezes|outras vezes", r"historicamente|no passado|historico de", r"quantas vezes", r"sempre que", r"normalmente", r"a seguir\b|(depois|a seguir) (de|a) (uma |umas )?(cair|subir|descer|queda|subida)", r"quando .*\b(" + _CD + "|" + _CS + ")"):
        return fica("padrao", pct=pct, baixo=q(DESCE) or None)
    if len(syms) > 1 and q(r"correla", r"andam? juntas?", r"mexem? (juntas?|igual)", r"parecid", r"\brelacao\b", r"diversific", r"ao contrario"):
        return fica("relacao")
    if syms and q(r"diversific|equilibr|compensar|ao contrario d|protege|parecid[ao]s? (com|a)|alternativas? (a|ao)\b"):
        return fica("relacao")
    if syms and q(r"\bporque\b|por ?que|razao|motivo") and q(r"escolh|em primeiro|a frente|nota|compra\b|sugere|recomend|aconselh"):
        return fica("comparar" if len(syms) > 1 else "ativo", foco="geral")
    if q(r"\bporque\b|por ?que (e que )?|\brazao\b|\bmotivos?\b|o que (e que )?(aconteceu|se passa|se passou|fez)|que se passa|explica") and (mexe or q(r"\bmex(eu|e|er|ida)\b|moviment|agitad|salto")) or syms and q(r"o que (e que )?(aconteceu|se passa|se passou)|que se passa com"):
        if syms or cri or motor or aco:
            return fica("porque") if syms else fica("mercado", porque=True, causa=motor if motor not in (None, "SPY") else None)
    if len(syms) > 1:
        return fica("plano") if eur and q(r"invest|met|dividi|p[ou]r|comprar") else fica("comparar")
    if q(r"\bagenda\b|marcad[oa]s?\b|calendario|proximos dias|semana que vem|proxima semana|\bamanha\b|\bvigiar\b|quando (e|sao|apresenta)\w* .*(resultados|contas)") and not (ident or q(r"compr|invest")):
        return fica("agenda")
    if syms:
        if pct is not None and pct < 0 and q(r"o que (e que )?(faco|devo fazer|fazia)|vendo\b|devo vender|aguent"):
            return fica("ativo", foco="caiu", pct=pct)
        foco = ("vender" if q(r"o que (e que )?(devo |hei de )?(faco|fazer|faria)s? (com|a|as)\b|\bvend|\bsai[ro]?\b|largar|tirar o dinheiro|realizar") else "contas" if q(r"analistas") and not q(r"notici") else "noticias" if q(r"notici|\bdizem\b|falam|imprensa") else "entrada" if q(r"agora ou (esper|daqui|depois)|esperar (um|uma|mais)") else "caro" if q(r"ainda vou a tempo|tarde demais|ja subiu (muito|demais)|\bcar[oa]\b|sobrevaloriz|subvaloriz|valor justo|esticad") else "risco" if q(r"risco|(pior|maior)(es)? quedas?|correr mal|perigo|segur[ao]|perder|medo|preocup|contra\b") else
                "contas" if q(r"\bcontas\b|\bcresce(m|r|u)?\b|\blucros?\b|vendas\b|receita|resultados|negocio|fundament|margem|divida|endivid|analistas|\bp/?e\b|preco face ao lucro") else "entrada" if q(r"a que preco|em que preco|preco de (compra|entrada)|quando (e que )?(devo |posso )?(compr|entr)|esperar por") else "geral")
        if eur and foco == "geral" and q(r"invest|\bmet|p[ou]r\b|\bponho|comprar|compro|ganho|ganhar"):
            return fica("plano")
        if minhas and foco == "geral" and not q(r"compr|vale a pena"):
            foco = "vender"
        if foco == "geral" and q(r"quantos (?!%|euros)\w+|quem (e|sao|fundou|manda)|funcionarios|trabalhadores|fabricas|\bsede\b|fundador|\bdono|\bceo\b|presidente|concorr"):
            p["duvida"] = True
        elif foco == "geral" and len(t.split()) > 4 and not q(r"compr|vale|ideia|opin|analis|\bach|pens|fala|sobre|como (esta|vai|anda)|\bnota\b|invest|\bbo[am]\b|entr|melhor|agora|resum|escolh|aconselh|sugere|recomend|momento|oportun|barat|dizes|porque"):
            p["duvida"] = True
        return fica("ativo", foco=foco)
    if minhas or q(r"o que (e que )?(devo|posso) vender|\bvendo (alguma|algo)|tenho (alguma|algo) para vender"):
        return fica("carteira")
    if q(r"\bcripto") and q(r"\b(bolsa|acoes)\b") and q(r"\bou\b") and not ident and not q(r"compr|invest"):
        return fica("mercado")
    if q(r"\bdividir\b|\bpartes\b|\blugares\b|quanto (devo |e que devo )?(p[ou]r|meter|meto|ponho|investir)\b|tudo numa so|\bmedo\b|nervos") and not (eur and q(r"onde|em que")) and not q(r"^o que (e|sao)"):
        return fica("dividir")
    if q(r"^(e )?(o que (e|sao|significa|quer dizer)|que e|explica\w*( me)?|significado|como se calcula|como (e )?calcul|define)\b") and not q(r"mercado|carteira", r"^(e )?o que e que", r"compr(o|ar)\b"):
        return fica("termo", termo=re.sub(r"^(e )?(explica\w*([ -]me)? ?)?(o que (e|sao|significa|quer dizer)( que e)?|que e|significado d[eoa]|como se calcula|como (e )?calcul\w*|define)?\s*(estar |ter |um |uma |o |a |os |as )?", "", t).strip(" ?.!"))
    if q(r"europeia|na europa|em euros\b") and q(r"\bac(ao|oes)\b|empresas?\b"):
        return fica("lista", classe="stock", setores=sim or None, menos=nao or None, filtros=f or None, ordem=ordem, desc=desc, n=quantos(t))
    if eur and q(r"\bplano\b|invest|\bmet|p[ou]r\b|\bponho|compr|onde|aplic|tenho|dividi|coloc|ganhar"):
        if cri and aco:
            p["ambas"] = True
        p["n"] = quantos(t) or (int(m.group(1)) if (m := re.search(r"\bem (\d) ", t)) else None)
        return fica("plano")
    lista = quantos(t) or q(r"\bquais\b|\blista\b|\branking\b|\btop\b|\bmelhores\b|\bpiores\b|\bprocura|\bencontra|\bha alguma|\bfiltra|mostra\w*( me)? (as|os|acoes|empresas|criptos)|\b(acoes|empresas|moedas|criptos|criptomoedas)\b[^?]*\bque\b")
    if not syms and ordem in ("pe", "divida", "previsao"):
        lista = ident = True
    if not syms and ordem == "ret" and q(r"\bquem\b|o que (mais )?(sub|ca|desc|ganh)"):
        lista = ident = True
    if q(r"\bqual\b|\bque\b") and (ordem or f) and (cri or aco or sim):
        lista = True
        if ordem == "forca" and p.get("dias"):
            ordem = "ret"
    if (ident or f and (lista or q(r"\bqual\b|\bque (acoes|acao|empresas?|moedas?|cripto)"))) or lista and ordem or lista and q(r"acoes|empresas|cripto|moedas|melhores|piores|compr|oportunidad"):
        return fica("lista", setores=sim or None, menos=nao or None, filtros=f or None, ordem=ordem, desc=desc, n=quantos(t))
    if tema and q(r"afeta|influencia|significa|bom|mau|ganha|perde"):
        return fica("tema", tema=tema[0], variante=tema[1], setores=sim or None)
    if q(r"\bnotici|\bmanchetes\b|o que se diz"):
        return fica("noticias")
    if q(r"\bnota\b|pontua|\bdecides|\bfunciona|\bcalcul|\bconfia|\bacert|\bprovas?\b|de onde vem"):
        return fica("funciona")
    if not q(r"compr|invest|oportunidad") and (motor or q(r"\bmercados?\b|\bmundo\b|\beconom|\bvento\b|\btemas\b|acontec|\bcripto\b") or tema):
        return fica("mercado", porque=mexe or None, causa=motor if motor not in (None, "SPY") else None)
    if q(r"\bcompr|invest|oportunidad|\bmelhor\b|suger|recomend|aconselh|\bideias?\b|aposta|meter|\bponho\b|hot asset|curto prazo|lucro"):
        return fica("melhor")
    if q(r"tens (a )?certeza|confias|de certeza"):
        return fica("ativo", foco="risco") if ant and ant.get("syms") else fica("funciona")
    return p


def entender(texto: str, historico: list[dict] | None = None) -> list[dict]:
    """A pergunta inteira, em pedidos prontos a executar. O que faltar numa parte vem da parte anterior ou da conversa."""
    ant = next((h["pedido"] for h in reversed(historico or []) if isinstance(h.get("pedido"), dict)), None)
    if ant is None:
        s = next((h["ativos"] for h in reversed((historico or [])[-6:]) if h.get("ativos")), None)
        ant = {"f": "ativo", "syms": list(s)[:1]} if s else None
    out: list[dict] = []
    for x in partes(texto):
        t = n(x)
        p = _um(x, (out[-1] if out else ant))
        a = out[-1] if out else ant
        aponta = bool(re.search(r"\b(ela|ele|elas|eles|essas?|esses?|estas?|estes?|delas?|deles?|nessas?|nesses?|isso|disso|dessas?|desses?|a mesma|o mesmo|entre as duas|as duas|os dois)\b|\w-[ao]s?\b", t))
        curta = len(t.split()) <= 7
        if a and a.get("syms") and not p["syms"]:
            if p["f"] in ("padrao", "porque", "chega", "hipotese", "epoca", "relacao") or aponta and p["f"] not in ("carteira", "agenda", "resumo", "erros", "resultados", "funciona", "termo", "conversa"):
                k = len(a["syms"]) if re.search(r"\b(elas|eles|delas|deles|as duas|os dois|essas|esses|dessas)\b", t) else 1
                q2 = _um(x + " " + " ".join(a["syms"][:k]), a)  # a mesma pergunta, agora com o nome no sítio
                p = q2 if q2["f"] else {**p, "syms": a["syms"][:k]}
        if a and a.get("syms") and not p["syms"] and not p.get("classe") and p["f"] in (None, "mercado", "melhor", "lista") and re.search(r"costuma|outras vezes|a seguir\b|e depois\b", t) and not re.search(r"mercado|bolsa|cripto", t):
            p = {"f": "padrao", "syms": a["syms"][:1], "pct": p.get("pct") or a.get("pct"), "dias": p.get("dias") or a.get("dias") or 7, "agora": True}
        if out and aponta and p["f"] == "comparar" and len(p["syms"]) == 1 or p["f"] in ("ativo", "comparar") and re.search(r"\bcompara\w*|\bversus\b|\bvs\b", t) and len(p["syms"]) == 1 and a and a.get("syms"):
            p.update(f="comparar", syms=list(dict.fromkeys([*a["syms"][:1], *p["syms"]])))
        # continuação curta: "e a AMD?", "e num mês?", "e em cripto?"
        if a and a.get("f") in FERRAMENTAS and curta and re.match(r"(e|mas e|entao e)\b", t) and not re.match(r"e se\b", t):
            if p["f"] in (None, "ativo") and p.get("foco", "geral") == "geral" and p["syms"] and a["f"] in ("ativo", "porque", "padrao", "chega", "hipotese", "epoca", "cenario"):
                p = {**a, **{k: v for k, v in p.items() if k not in ("f", "foco") and v}, **({"alvos": p["syms"], "syms": a["syms"]} if a["f"] == "cenario" else {})}
            elif p["f"] in (None, "melhor", "mercado") and (p.get("dias") or p.get("classe") or p.get("euros")) and a["f"] not in ("conversa", "termo", "resumo"):
                troca = {k: p[k] for k in ("dias", "quando", "classe", "euros") if p.get(k)}
                p = {**a, **troca, **({"syms": []} if p.get("classe") else {})}
        if a and p["f"] == "melhor" and not p["syms"] and not p.get("classe") and not a.get("syms") and curta and a.get("causa") in ETF_DE:
            p.update(f="ativo", foco="geral", syms=[ETF_DE[a["causa"]]])
        if a and a.get("syms") and not p["syms"] and p["f"] in ("melhor", "lista") and re.search(r"a que preco|quando (e que )?(devo|posso|a compro|o compro)", t):
            p.update(f="ativo", foco="entrada", syms=a["syms"][:1])
        if p["f"] is None and out and curta:
            continue
        if out and p["f"] == "lista" and len(out[-1]["syms"]) > 1 and not (p.get("classe") or p.get("setores")):
            continue  # "e diz qual caiu menos": a comparação já responde
        p["texto"] = x
        if p["f"] or not out:
            out.append(p)
    vistos, fim = set(), []
    for p in out:
        k = (p["f"], tuple(p["syms"]), p.get("dias"), p.get("foco"), p.get("causa"), p.get("classe"))
        if k not in vistos:
            vistos.add(k)
            fim.append(p)
    return fim[:4]


def valida(p: dict) -> dict | None:
    """Um pedido vindo de fora (da IA ou da página): só passa o que a app conhece."""
    if not isinstance(p, dict) or p.get("f") not in FERRAMENTAS:
        return None
    o: dict = {"f": p["f"], "syms": [s for s in (str(x).upper() for x in p.get("syms") or [] if isinstance(x, (str, int))) if s in D.FECHOS and (s in NOME_MOTOR or "=" not in s and not s.startswith("^"))][:8]}
    num = lambda k, a, b: isinstance(p.get(k), (int, float)) and not isinstance(p.get(k), bool) and a <= p[k] <= b  # noqa: E731
    for k, a, b in (("dias", 1, 3650), ("euros", 1, 1e7), ("pct", -0.95, 10), ("preco", 1e-9, 1e8), ("n", 1, 25)):
        if num(k, a, b):
            o[k] = p[k] if k not in ("dias", "n") else int(p[k])
    for k, v in (("classe", ("stock", "crypto")), ("foco", ("geral", "vender", "noticias", "risco", "contas", "entrada", "caiu", "caro", "dias", "quedas")), ("tema", tuple({x[1] for x in TEMAS})), ("variante", ("cut", "hike", "+", "-", "deal", "peace", "=")),
                 ("ordem", ("nota", "ret", "atr", "forca", "cresce", "margem", "maximo", "tom", "preco", "lucro"))):
        if p.get(k) in v:
            o[k] = p[k]
    for k in ("minhas", "mensal", "semanal", "maximo", "porque", "baixo", "desc", "meu", "ambas", "agora", "todas", "longo"):
        if isinstance(p.get(k), bool):
            o[k] = p[k]
    if isinstance(p.get("termo"), str):
        o["termo"] = n(p["termo"])[:60]
    if p.get("causa") in NOME_MOTOR or p.get("causa") in D.FECHOS:
        o["causa"] = p["causa"]
    o["alvos"] = [s for s in (str(x).upper() for x in p.get("alvos") or []) if s in D.FECHOS][:8]
    todos = {y for _, v in SETORES for y in v}
    for k in ("setores", "menos"):
        if v := [x for x in p.get(k) or [] if x in todos]:
            o[k] = v
    med = ("nota", "preco", "cresce", "lucro", "margem", "atr", "tend", "maximo", "tom", "saldo", "compra", "sem_res", "ret", "forca", "europa", "pe", "divida", "previsao")
    if p.get("ref") in D.FECHOS:
        o["ref"] = p["ref"]
    if v := [[x[0], x[1], float(x[2]), *([int(x[3]), periodo(f"{int(x[3])} dias")[1] if len(x) < 5 else str(x[4])[:40]] if len(x) > 3 and isinstance(x[3], (int, float)) and 1 <= x[3] <= 3650 else [])] for x in p.get("filtros") or [] if isinstance(x, (list, tuple)) and 3 <= len(x) <= 5 and x[0] in med and x[1] in "<>" and isinstance(x[2], (int, float))]:
        o["filtros"] = v[:6]
    if o.get("dias"):
        q = periodo(f"{o['dias']} dias")
        o["quando"] = str(p.get("quando") or q[1])[:40]
    if o["f"] in PEDE_ATIVO and not o["syms"] or o["f"] == "cenario" and "causa" not in o or o["f"] == "tema" and "tema" not in o:
        return None
    if o["f"] == "cenario":
        o.setdefault("pct", -0.1)
    return o


def desconhecidos(texto: str) -> list[str]:
    """Nomes ou símbolos que parecem empresas mas que a app não segue: "Galp ou EDP?"."""
    sei = {i for i, _ in _achar_pos(texto)}
    out = []
    for m in re.finditer(r"\b([A-Z][A-Z.]{1,5}|[A-ZÀ-Ú][a-zà-ú]{2,}(?:\s[A-ZÀ-Ú][a-zà-ú]{2,})?)\b", texto):
        w = m.group(1)
        a = n(w)
        if any(abs(m.start() - i) <= 1 for i in sei) or w in MAIUSCULAS or a in VOCAB or a in COMUNS or a in MESES or _parecido("a " + w) or re.search(r"[A-Z]{2}", texto) and texto.isupper():
            continue
        if (m.start() == 0 or re.search(r"[.!?\n]\s*$", texto[:m.start()])) and not w.isupper() and not re.match(r"\s*(\?|$|ou\b|vs\b)", texto[m.end():]):  # a primeira palavra da frase tem sempre maiúscula
            continue
        if a in ("trading", "revolut", "bitcoin", "fed", "reserva federal", "reserva", "china", "trump", "wall street", "banco central", "portugal", "europa", "estados unidos", "natal", "ano novo", "app", "mac", "hot assets", "powell", "irao", "israel", "russia", "ucrania", "taiwan", "japao", "alemanha"):
            continue
        out.append(w)
    return list(dict.fromkeys(out))[:3]


# assuntos que aparecem nas notícias (em inglês) e como se perguntam
ASSUNTOS = [(r"\btrump\b", "Trump", r"\btrump\b"), (r"tarifa", "tarifas", r"\btariff"), (r"\biran|\birao\b", "o Irão", r"\biran"), (r"israel", "Israel", r"\bisrael"), (r"russia|ucrania", "a guerra na Ucrânia", r"\b(russia|ukrain|putin)"), (r"taiwan", "Taiwan", r"\btaiwan"),
            (r"\bchina\b|chines", "a China", r"\b(china|chinese|beijing)\b"), (r"\bfed\b|reserva federal", "a Reserva Federal", r"\b(fed|fomc|federal reserve)\b"), (r"\bjuros\b", "os juros", r"\b(interest rate|rate (cut|hike)|yields?)"), (r"inflacao", "a inflação", r"\b(inflation|cpi)\b"), (r"petroleo", "o petróleo", r"\b(oil|crude|opec)\b"),
            (r"\bouro\b", "o ouro", r"\bgold\b"), (r"inteligencia artificial|\bia\b", "a inteligência artificial", r"\b(ai|artificial intelligence)\b"), (r"stablecoin|moedas estaveis", "as moedas estáveis", r"\bstablecoin"), (r"\betfs?\b", "os ETF", r"\betfs?\b"), (r"regula\w+|\bsec\b|\blei\b", "a regulação", r"\b(sec|regulat|bill|senate|congress)"),
            (r"recessao", "uma recessão", r"\brecession"), (r"\bbolha\b", "uma bolha", r"\bbubble"), (r"emprego|desemprego", "o emprego", r"\b(jobs?|payrolls?|unemployment)\b"), (r"dolar\b", "o dólar", r"\bdollar\b"), (r"guerra|conflito", "a guerra", r"\b(war|attack|strike|ceasefire|missile)"), (r"musk", "Elon Musk", r"\bmusk\b")]


def assunto(texto: str) -> tuple[str, str] | None:
    t = n(texto)
    return next(((nm, en) for p, nm, en in ASSUNTOS if re.search(p, t)), None)
