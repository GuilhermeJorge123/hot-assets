"""O mercado global, lido como um todo: o que está a empurrar as ações e as criptomoedas, os temas das notícias,
o que cada tema pode provocar a seguir e a agenda dos próximos dias."""
from __future__ import annotations

from collections import defaultdict
import re
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone

from ..services.headlines import THEMES as _TH1
from ..services.news import credibility
from . import dados as D
from . import noticias as Q
from . import tec as T

# tema -> variante -> (efeito nas ações, efeito na cripto, setores que ganham, setores que perdem, o que pode vir a seguir)
TEC = ("Technology", "Semiconductors", "Communications")
EFEITOS: dict[str, dict[str, tuple]] = {
    "fed": {"cut": (1, 1, ("Real Estate", "Utilities", *TEC), ("Banking",), "Juros mais baixos costumam empurrar dinheiro para ações de crescimento e cripto. O risco é a Reserva Federal desiludir: basta um discurso mais duro para o mercado devolver a subida."),
            "hike": (-1, -1, ("Banking", "Insurance"), ("Real Estate", "Utilities", *TEC), "Juros altos mais tempo tiram dinheiro às ações caras e à cripto. A pressão só alivia com dados de inflação ou emprego mais fracos."),
            "=": (0, 0, (), (), "O próximo discurso ou dado económico dos EUA pode mexer com ações e cripto ao mesmo tempo.")},
    "ecb": {"cut": (1, 0, (), (), "Um corte na Europa ajuda as bolsas europeias e tende a baixar o euro face ao dólar."),
            "hike": (-1, 0, (), (), "Juros altos na Europa travam as empresas europeias e tendem a segurar o euro."),
            "=": (0, 0, (), (), "Mexe sobretudo com o euro-dólar, que muda o valor em euros do que compras em dólares.")},
    "inflation": {"+": (-1, -1, ("Energy", "Metals & Mining"), ("Retail", *TEC), "Inflação alta afasta os cortes de juros: más notícias para tecnologia e cripto nas semanas seguintes."),
                  "-": (1, 1, (*TEC, "Retail"), (), "Inflação a descer abre a porta a juros mais baixos, o que costuma ajudar ações e cripto."),
                  "=": (0, 0, (), (), "O próximo número da inflação pode mudar a expectativa para os juros de um dia para o outro.")},
    "jobs": {"+": (0, -1, ("Retail", "Banking"), (), "Emprego forte é bom para os lucros, mas dá razões para manter os juros altos."),
             "-": (0, 1, ("Utilities",), ("Retail",), "Emprego fraco aproxima cortes de juros, mas também o medo de recessão."), "=": (0, 0, (), (), "")},
    "trade": {"deal": (1, 1, ("Semiconductors", "Automobiles", "Retail", "Machinery"), (), "Um acordo comercial alivia empresas que importam e exportam. Os acordos anunciados demoram a ser assinados e podem recuar."),
              "+": (-1, -1, (), ("Semiconductors", "Automobiles", "Retail", "Machinery", "Textiles, Apparel & Luxury Goods"), "Novas tarifas sobem custos e podem trazer retaliações: os setores que dependem da China são os primeiros a sofrer."),
              "=": (0, 0, (), (), "Um anúncio inesperado sobre tarifas pode fazer o mercado cair ou subir em minutos.")},
    "chips": {"=": (-1, 0, (), ("Semiconductors",), "Vender menos chips à China corta receitas às empresas de chips, e uma resposta chinesa pode encarecer peças e metais. Costuma abanar toda a tecnologia.")},
    "china": {"deal": (1, 0, (), (), "Uma trégua tira incerteza às empresas que vendem ou fabricam na China. Acaba se um dos lados voltar às tarifas."), "+": (1, 0, ("Metals & Mining", "Semiconductors"), (), "Uma China mais forte puxa por metais, chips e luxo."),
              "-": (-1, 0, (), ("Metals & Mining", "Textiles, Apparel & Luxury Goods"), "Uma China fraca pesa nos metais e nas marcas que lá vendem."), "=": (0, 0, (), (), "")},
    "oil": {"+": (-1, 0, ("Energy",), ("Airlines", "Logistics & Transportation", "Road & Rail"), "Petróleo mais caro ajuda as petrolíferas, mas encarece viagens e transportes e pode reacender a inflação."),
            "-": (1, 0, ("Airlines", "Logistics & Transportation", "Retail"), ("Energy",), "Petróleo mais barato alivia companhias aéreas e consumidores, e pesa nas petrolíferas."), "=": (0, 0, (), (), "")},
    "geo": {"peace": (1, 1, ("Airlines",), ("Aerospace & Defense", "Energy"), "Um cessar-fogo costuma baixar o petróleo e o ouro. Se falhar, o movimento inverte-se depressa."),
            "-": (-1, -1, ("Aerospace & Defense", "Energy", "Metals & Mining"), ("Airlines",), "Uma escalada faz subir petróleo e ouro e cair ações e cripto. É o tipo de risco que nenhum gráfico avisa."), "=": (0, 0, (), (), "Qualquer notícia pode virar isto num dia, para um lado ou para o outro.")},
    "ai": {"+": (1, 0, ("Semiconductors", "Technology", "Electrical Equipment", "Utilities"), (), "Enquanto as grandes empresas gastarem em centros de dados, os chips e a eletricidade ganham. O risco é uma delas cortar esse investimento."),
           "-": (-1, 0, (), ("Semiconductors", "Technology"), "Dúvidas sobre o retorno da IA atingem primeiro as ações que mais subiram com ela."), "=": (0, 0, (), (), "")},
    "earnings": {"+": (1, 0, (), (), "Bons resultados sustentam os preços. O que conta a seguir são as previsões para o próximo trimestre."),
                 "-": (-1, 0, (), (), "Resultados fracos em empresas grandes costumam arrastar o setor todo."), "=": (0, 0, (), (), "")},
    "yields": {"+": (-1, -1, ("Banking",), ("Real Estate", "Utilities", *TEC), "Quando a dívida paga mais, as ações caras e a cripto perdem atração."),
               "-": (1, 1, ("Real Estate", "Utilities", *TEC), (), "Dívida a pagar menos empurra dinheiro para ações e cripto."), "=": (0, 0, (), (), "")},
    "dollar": {"+": (0, -1, (), ("Metals & Mining",), "Dólar forte costuma travar a cripto e o ouro. Para ti, em euros, aumenta o valor do que tens em dólares."),
               "-": (0, 1, ("Metals & Mining",), (), "Dólar fraco costuma ajudar cripto e ouro, mas em euros come parte do ganho das ações americanas."), "=": (0, 0, (), (), "")},
    "stocks": {"+": (1, 1, (), (), ""), "-": (-1, -1, (), (), ""), "=": (0, 0, (), (), "")},
    "crypto": {"+": (0, 1, ("Crypto",), (), "Se a Bitcoin confirmar a subida, as outras moedas costumam subir mais depois dela."),
               "-": (0, -1, (), ("Crypto",), "Quando a Bitcoin cai, as outras moedas costumam cair mais. Só a inversão da Bitcoin muda isto."), "=": (0, 0, (), (), "")},
    "politics": {"=": (0, 0, (), (), "Decisões sobre impostos, tarifas ou cripto em Washington podem mudar as regras de um setor inteiro.")},
}


# frases próprias da v2; onde existe preço (petróleo, dólar, juros, bolsa, chips, cripto) é o preço que escolhe a frase, não o tom dos títulos
FRASES = {
    "fed": {"cut": "espera-se que a Reserva Federal corte os juros", "hike": "espera-se que a Reserva Federal suba os juros ou os mantenha altos", "=": "as atenções estão na Reserva Federal e nos próximos passos dos juros"},
    "ecb": {"cut": "o Banco Central Europeu pode voltar a baixar os juros", "hike": "o Banco Central Europeu admite subir os juros", "pausa": "o Banco Central Europeu deve deixar os juros como estão", "=": "o Banco Central Europeu está em foco"},
    "inflation": {"+": "a inflação continua alta, o que pressiona os juros e as bolsas"},
    "jobs": {"=": "os dados do emprego nos EUA estão em foco"},
    "trade": {"deal": "há tréguas ou acordos nas negociações comerciais", "+": "novas tarifas preocupam os mercados"},
    "china": {"deal": "os EUA e a China estão em tréguas no comércio", "=": "notícias da China mexem com os mercados"},
    "chips": {"=": "os EUA querem apertar a venda de chips à China, e a China ameaça responder"},
    "geo": {"peace": "há sinais de alívio nas guerras e conflitos", "-": "guerras e tensões internacionais aumentam a cautela", "=": "os conflitos internacionais dividem-se entre tréguas e ameaças"},
    "ai": {"+": "as empresas de chips e IA voltaram a subir", "-": "as empresas de chips e IA estão a cair", "=": "a IA domina as notícias de tecnologia"},
    "earnings": {"+": "a maioria das empresas está a bater o esperado", "-": "várias empresas ficaram abaixo do esperado"},
}
THEMES = [(k, n, p, {**f, **FRASES.get(k, {})}) for k, n, p, f in _TH1]
THEMES.insert(5, ("chips", "Venda de chips à China", r"(export (controls?|curbs?|bill|ban|restrictions?)|chip (curbs?|controls?|war|bill)).*|chips? .{0,30}(china|export)|china .{0,30}chips?", FRASES["chips"]))
_PAD = {"jobs": r"jobs report|payrolls|u\.?s\.? (jobless|unemployment|job)|labor market", "trade": r"tariffs?|trade (war|deal|talks|truce|agreement)", "geo": r"missile|airstrikes?|invasion|ceasefire|peace (deal|talks|plan)|\b(ukraine|gaza|taiwan|iran)\b.*\b(war|strikes?|attack|peace|deal|truce|talks|tension)|middle east|\bwar\b.*\b(iran|russia|ukraine|israel|oil)"}
_RX = {k: re.compile(_PAD.get(k, p), re.I) for k, _, p, _ in THEMES}
_PRECO = {"oil": ("CL=F", 5, .02), "dollar": ("DX-Y.NYB", 5, .004), "yields": ("^TNX", 5, .015), "stocks": ("SPY", 5, .007), "ai": ("SMH", 5, .015), "crypto": ("BTC", 7, .03)}


def _conta(p: str, ts: list[str]) -> int:
    r = re.compile(p, re.I)
    return sum(bool(r.search(t)) for t in ts)


def _sentido(k: str, arts: list) -> str:
    """Que frase descreve o tema. Só toma partido com sinais claros (o dobro de um lado face ao outro)."""
    ts = [a.title for a in arts]
    lado = lambda a, b, x, y: x if a >= 3 and a >= 2 * b else y if b >= 3 and b >= 2 * a else "="  # noqa: E731
    if k in _PRECO:
        s, n, lim = _PRECO[k]
        r = T.ret(D.serie(s), n)
        return "=" if r is None or D.velho(s) else "+" if r > lim else "-" if r < -lim else "="
    if k in ("fed", "ecb"):
        if k == "ecb" and _conta(r"\b(pause|hold|steady|unchanged)", ts) >= 3:
            return "pausa"
        return lado(_conta(r"rate cuts?|cut(ting|s)? (interest )?rates|dovish|lower rates|easing", ts), _conta(r"(rate|fed) (hikes?|increases?|rises?)|hawk|higher for longer|rais(e|es|ing) (interest )?rates|tighten", ts), "cut", "hike")
    if k == "inflation":
        return lado(_conta(r"inflation.{0,40}(tops|rises?|hot|elevated|persist|sticky|accelerat|above|surge|jump|fuels?)|(hot|high|persistent|sticky|rising|elevated) (\w+ )?inflation", ts), _conta(r"inflation.{0,40}(cools?|slows?|eases?|soft|falls?|drops?|below)|(cooling|softer|lower|slowing) (\w+ )?inflation", ts), "+", "-")
    if k == "trade":
        return lado(_conta(r"truce|trade deal|agreement|avoid", ts), _conta(r"(new|fresh|higher|raise|hike|impose|threat\w*) .{0,20}tariffs?|tariff (hike|hit|threat)|trade war", ts), "deal", "+")
    if k == "china":
        return "deal" if _conta(r"truce", ts) >= 4 else "="
    if k == "geo":
        return lado(_conta(r"ceasefire|peace|truce|eases?|easing", ts) - _conta(r"violat|reject|mock|collapse|fail", ts), _conta(r"violat|strikes? (on|hit)|attack|escalat|worsen|threat|missile|invasion|airstrike", ts), "peace", "-")
    if k == "earnings":
        from .leitura import evento

        ev = [e[0] for a in arts for s in a.tickers[:2] if (e := evento(a.title, s, a.tickers))]
        return lado(ev.count("Resultados acima do esperado"), ev.count("Resultados abaixo do esperado"), "+", "-")
    return "="


@lru_cache(maxsize=40000)
def _quais(titulo: str) -> tuple:
    return tuple(k for k, *_ in THEMES if _RX[k].search(titulo))


def temas(s, horas: int = 24, max_: int = 8) -> list[dict]:
    """Os temas mais falados, por número de fontes diferentes e credíveis, e a quem fazem bem ou mal."""
    por: dict[str, list] = defaultdict(list)
    for r in Q.recentes(horas):
        for k in _quais(r.title):
            por[k].append(r)
    out = []
    for k, nome, _p, frases in THEMES:
        arts = por.get(k) or []
        pubs = {a.publisher for a in arts if a.publisher}
        if len(arts) < 4 or len(pubs) < 4:
            continue
        var = _sentido(k, arts)
        ef = (EFEITOS.get(k) or {}).get(var) or (0, 0, (), (), "")
        vistos, fontes = set(), []
        for a in sorted(arts, key=lambda a: (credibility(a.publisher), a.published_at), reverse=True):
            if a.publisher not in vistos:
                vistos.add(a.publisher)
                fontes.append({"titulo": a.title, "fonte": a.publisher, "url": a.url, "quando": a.published_at.isoformat() + "Z"})
        out.append({"id": k, "tema": nome, "texto": frases.get(var) or frases["="], "acoes": ef[0], "cripto": ef[1],
                    "ganham": list(ef[2]), "perdem": list(ef[3]), "depois": ef[4], "n": len(arts), "fontes": len(pubs),
                    "peso": round(sum(credibility(p) for p in pubs) + 0.05 * len(arts), 1), "noticias": fontes[:4]})
    out.sort(key=lambda x: x["peso"], reverse=True)
    return out[:max_]


def _motor(id_: str, nome: str, valor: str, mov: str, ac: int, cr: int, texto: str) -> dict:
    return {"id": id_, "nome": nome, "valor": valor, "mov": mov, "acoes": ac, "cripto": cr, "texto": texto}


def _amplitude(syms) -> float | None:
    n = k = 0
    for x in syms:
        c = D.serie(x)
        m = T.media(c, 50)
        if m:
            n += 1
            k += c[-1] > m
    return k / n if n >= 10 else None


def clima(sent: dict, tms: list[dict]) -> dict:
    """O vento para as ações e para a cripto (0 a 100) e os motores que o explicam, cada um em palavras simples."""
    ms: list[dict] = []
    spy, btc = D.serie("SPY"), D.serie("BTC")
    va = T.voto(spy) if len(spy) >= 200 else None
    vb = T.voto(btc) if len(btc) >= 200 else None
    pa = pb = 0.0  # soma ponderada −1…+1
    wa = wb = 0.0

    def soma(a: float | None, ta: float, b: float | None, tb: float):
        nonlocal pa, pb, wa, wb
        if a is not None:
            pa += a * ta
            wa += ta
        if b is not None:
            pb += b * tb
            wb += tb

    if va:
        soma((va["n"] - 2) / 2, 5, (va["n"] - 2) / 2, 1)
        r = T.ret(spy, 21)
        ms.append(_motor("bolsa", "Bolsa americana", f"{va['n']} de 4 sinais de subida", T.pc(r) + " num mês", 1 if va["favor"] else -1 if va["n"] <= 1 else 0, 0,
                         "A tendência de fundo da bolsa é de subida." if va["favor"] else "A bolsa perdeu a tendência de subida." if va["n"] <= 1 else "A bolsa está indecisa, entre subida e descida."))
    if vb:
        soma(None, 0, (vb["n"] - 2) / 2, 7)
        r = T.ret(btc, 30)
        ms.append(_motor("btc", "Bitcoin", f"{vb['n']} de 4 sinais de subida", T.pc(r) + " num mês", 0, 1 if vb["favor"] else -1 if vb["n"] <= 1 else 0,
                         "A Bitcoin está em subida e costuma levar as outras moedas atrás." if vb["favor"] else
                         f"A Bitcoin está em queda, e quando ela cai quase todas caem. Muda se fechar um dia acima de {T.num(vb['limiar'], 0)} dólares." if vb["n"] <= 1 else
                         f"A Bitcoin está a tentar virar: falta fechar acima de {T.num(vb['limiar'], 0)} dólares."))
    x = D.serie("^VIX")
    if x:
        v = x[-1]
        soma(1 if v < 17 else 0.3 if v < 20 else -0.4 if v < 27 else -1, 2, None, 0)
        ms.append(_motor("medo", "Medo na bolsa (VIX)", T.num(v, 1), T.pc(T.ret(x, 5)) + " numa semana", 1 if v < 18 else -1 if v > 24 else 0, 0,
                         "Os investidores estão calmos." if v < 18 else "Há pânico na bolsa. No passado, foi das melhores alturas para comprar boas empresas em queda." if v > 30 else
                         "Há nervosismo: os preços vão mexer mais do que o normal." if v > 24 else "Nível normal de cautela."))
    x = D.serie("^TNX")
    if len(x) > 22:
        d = x[-1] - x[-22]
        t = -1 if d > 0.2 else 1 if d < -0.2 else 0
        soma(t, 1.5, t, 1)
        ms.append(_motor("juros", "Juros dos EUA a 10 anos", T.num(x[-1], 2) + "%", ("+" if d > 0 else "") + T.num(d, 2) + " pontos num mês", t, t,
                         "Os juros estão a subir, o que tira força às ações caras e à cripto." if t < 0 else "Os juros estão a descer, o que ajuda ações e cripto." if t > 0 else "Os juros estão parados: não ajudam nem atrapalham."))
    x = D.serie("DX-Y.NYB")
    if len(x) > 22:
        r = T.ret(x, 21)
        t = -1 if r > 0.015 else 1 if r < -0.015 else 0
        soma(None, 0, t, 1.2)
        ms.append(_motor("dolar", "Dólar", T.num(x[-1], 1), T.pc(r) + " num mês", 0, t,
                         "Um dólar a ganhar força costuma travar a cripto." if t < 0 else "Um dólar mais fraco costuma ajudar a cripto." if t > 0 else "O dólar está estável."))
    x = D.serie("HYG")
    if len(x) > 50:
        t = 1 if x[-1] > T.media(x, 50) else -1
        soma(t, 1.5, None, 0)
        ms.append(_motor("credito", "Confiança no crédito", "boa" if t > 0 else "fraca", T.pc(T.ret(x, 21)) + " num mês", t, 0,
                         "Quem empresta dinheiro às empresas está tranquilo, bom sinal para as ações." if t > 0 else "Quem empresta às empresas está a pedir mais juros: costuma avisar problemas antes das ações."))
    x = D.serie("CL=F")
    if len(x) > 22:
        r = T.ret(x, 21)
        t = -1 if r > 0.1 else 1 if r < -0.1 else 0
        soma(t * 0.6, 1, None, 0)
        ms.append(_motor("petroleo", "Petróleo", T.num(x[-1], 1) + " dólares", T.pc(r) + " num mês", t, 0,
                         "Subiu muito: bom para petrolíferas, mau para a inflação e para quem transporta." if t < 0 else "Desceu muito: alivia consumidores e companhias aéreas." if t > 0 else "Sem grandes mexidas."))
    x = D.serie("GC=F")
    if len(x) > 22:
        r = T.ret(x, 21)
        ms.append(_motor("ouro", "Ouro", T.num(x[-1], 0) + " dólares", T.pc(r) + " num mês", 0, 0,
                         "A procura por refúgio está a aumentar." if r > 0.04 else "Os investidores não estão a fugir para o ouro." if r < 0.01 else "Procura normal por refúgio."))
    eu, jp = T.ret(D.serie("^STOXX50E"), 21), T.ret(D.serie("^N225"), 21)
    if eu is not None and jp is not None:
        t = 1 if eu > 0.01 and jp > 0.01 else -1 if eu < -0.02 and jp < -0.02 else 0
        soma(t, 0.8, None, 0)
        ms.append(_motor("mundo", "Europa e Japão", f"Europa {T.pc(eu)}", f"Japão {T.pc(jp)} num mês", t, 0,
                         "O resto do mundo acompanha a subida." if t > 0 else "As outras bolsas também estão a cair." if t < 0 else "As bolsas de fora estão sem direção comum."))
    a = _amplitude(D.UNIVERSO)
    if a is not None:
        soma((a - 0.5) * 2, 2, None, 0)
        ms.append(_motor("amplitude", "Ações em subida", T.num(a * 100, 0) + "%", "acima da média de 50 dias", 1 if a > 0.58 else -1 if a < 0.42 else 0, 0,
                         "A maioria das ações está a subir: a subida é saudável." if a > 0.58 else "Poucas ações sobem: é preciso escolher melhor." if a < 0.42 else "Metade sobe e metade desce."))
    b = _amplitude(D.CRIPTO)
    if b is not None:
        soma(None, 0, (b - 0.5) * 2, 2)
        ms.append(_motor("amplitude_c", "Moedas em subida", T.num(b * 100, 0) + "%", "acima da média de 50 dias", 0, 1 if b > 0.58 else -1 if b < 0.42 else 0,
                         "A maioria das moedas está a subir." if b > 0.58 else "Quase todas as moedas estão em queda." if b < 0.25 else "Poucas moedas conseguem subir." if b < 0.42 else "Metade sobe e metade desce."))
    f = (sent or {}).get("fng")
    if f is not None:
        ms.append(_motor("fng", "Medo e ganância na cripto", f"{f} em 100", f"há uma semana {sent.get('fng_semana', f)}", 0, 0,
                         "Medo extremo. Já marcou fundos no passado, mas também durou meses: sozinho não chega para comprar." if f < 25 else
                         "Ganância extrema: é quando mais gente compra tarde." if f > 75 else "Sentimento sem exageros."))
    from . import empresa

    dg = empresa.ler().get("dolares")
    if dg:
        m_ = dg["mes"]
        ms.append(_motor("digitais", "Dinheiro à espera na cripto", T.num(dg["total"] / 1e9, 0) + " mil milhões $", T.pc(m_) + " num mês", 0, 1 if m_ > 0.01 else -1 if m_ < -0.01 else 0,
                         "Há mais dólares digitais (USDC, USDT): é dinheiro novo pronto a comprar moedas." if m_ > 0.01 else "Há menos dólares digitais (USDC, USDT): está a sair dinheiro da cripto." if m_ < -0.01 else "O dinheiro parado em dólares digitais está igual ao de há um mês."))
        ms[-1]["serie"] = dg["serie"]
    series = {"bolsa": "SPY", "btc": "BTC", "medo": "^VIX", "juros": "^TNX", "dolar": "DX-Y.NYB", "credito": "HYG", "petroleo": "CL=F", "ouro": "GC=F", "mundo": "^STOXX50E"}
    for m in ms:
        if m["id"] in series:
            m["serie"] = D.FECHOS.get(series[m["id"]], [])[-90:]
    na = sum(t["acoes"] * t["peso"] for t in tms)
    nc = sum(t["cripto"] * t["peso"] for t in tms)
    tot = sum(t["peso"] for t in tms) or 1
    if tms:
        soma(na / tot, 1.5, nc / tot, 1.5)

    def nota(p, w):
        return round(max(3, min(97, 50 + 47 * p / w))) if w else 50

    A, B = nota(pa, wa), nota(pb, wb)
    B = min(B, 45) if vb and not vb["favor"] else max(B, 55) if vb else B
    rot = lambda n: "a favor" if n >= 60 else "contra" if n < 42 else "misto"  # noqa: E731
    ra, rb = rot(A), rot(B)
    if vb and not vb["favor"] and rb == "misto" and vb["n"] <= 1:
        rb = "contra"
    fa = {"a favor": "O mercado de ações está com vento a favor", "contra": "O mercado de ações está com vento contra", "misto": "O mercado de ações está indeciso"}[ra]
    fb = {"a favor": "a cripto está em subida", "contra": "a cripto está em queda", "misto": "a cripto está a tentar virar"}[rb]
    return {"acoes": {"nota": A, "vento": ra, "voto": va and {"n": va["n"], "favor": va["favor"]}},
            "cripto": {"nota": B, "vento": rb, "voto": vb and {"n": vb["n"], "favor": vb["favor"], "limiar": vb["limiar"]}},
            "vix": (D.serie("^VIX") or [None])[-1], "frase": fa + (" e " if (ra == "a favor") == (rb == "a favor") else ", mas ") + fb + ".", "motores": ms}


EVENTOS = [("Federal Funds Rate", "Decisão de juros da Reserva Federal"), ("FOMC", "Reserva Federal (reunião ou atas)"), ("Fed Chair", "Discurso do presidente da Reserva Federal"),
           ("Core CPI", "Inflação dos EUA sem energia e alimentos"), ("CPI", "Inflação"), ("Core PCE", "Inflação preferida da Reserva Federal"),
           ("Non-Farm", "Emprego nos EUA"), ("Unemployment Rate", "Taxa de desemprego"), ("Unemployment Claims", "Pedidos de subsídio de desemprego nos EUA"),
           ("Prelim GDP", "Crescimento da economia (PIB)"), ("GDP", "Crescimento da economia (PIB)"), ("Retail Sales", "Vendas a retalho"), ("PMI", "Atividade das empresas (PMI)"),
           ("Main Refinancing", "Decisão de juros do Banco Central Europeu"), ("ECB Press", "Conferência do Banco Central Europeu"), ("Consumer Confidence", "Confiança dos consumidores"),
           ("Consumer Sentiment", "Confiança dos consumidores"), ("PPI", "Preços na produção"), ("Durable Goods", "Encomendas à indústria"), ("Home Sales", "Venda de casas"),
           ("Bank Holiday", "Feriado"), ("JOLTS", "Vagas de emprego nos EUA"), ("ADP", "Emprego no setor privado dos EUA"), ("Crude Oil", "Reservas de petróleo dos EUA"),
           ("Industrial Production", "Produção industrial"), ("Current Account", "Balança externa"), ("Trade Balance", "Balança comercial")]


def agenda(s, macro: list[dict]) -> list[dict]:
    """O que está marcado e pode mexer com os preços: dados económicos e resultados das empresas maiores."""
    from ..services import earnings, market

    agora_ = datetime.now(timezone.utc)
    out = []
    for x in macro or []:
        try:
            q = datetime.fromisoformat(x["date"]).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        if q < agora_ - timedelta(hours=1):
            continue
        nome = next((p for k, p in EVENTOS if k in x["title"]), None)
        if not nome or (x.get("impact") == "Holiday" and x["country"] == "USD"):
            continue
        zona = "EUA" if x["country"] == "USD" else "Zona euro"
        out.append({"quando": q.isoformat(), "o_que": f"{nome}" + ("" if zona in nome or "Reserva Federal" in nome or "Europeu" in nome else f" ({zona})"),
                    "peso": 3 if x["impact"] == "High" else 2, "tipo": "economia",
                    "esperado": (f"esperado {x['forecast']}, antes {x.get('previous') or '—'}" if x.get("forecast") else None)})
    ordem = list(D.UNIVERSO)
    for e in earnings.upcoming(s, days=10, symbols=set(ordem[:200])):
        out.append({"quando": e["date"], "o_que": f"Resultados de {D.UNIVERSO[e['symbol']]['n']}", "sym": e["symbol"], "tipo": "resultados",
                    "peso": 3 if e["symbol"] in ordem[:25] else 1, "esperado": e.get("hour")})
    for i in range(8):
        d = date.today() + timedelta(days=i)
        if d in market.NYSE_HOLIDAYS:
            out.append({"quando": d.isoformat(), "o_que": "Bolsa americana fechada (feriado)", "tipo": "feriado", "peso": 2, "esperado": None})
    vistos, fim = set(), []
    for x in sorted(out, key=lambda x: x["quando"]):
        k = (x["quando"][:10], x["o_que"])
        if k not in vistos:
            vistos.add(k)
            fim.append(x)
    return fim[:24]
