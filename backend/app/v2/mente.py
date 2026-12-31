"""As análises que o Perguntar sabe fazer. Cada ferramenta recebe um pedido e devolve uma resposta em português mais os blocos para ver:
gráficos, tabelas, barras, pontos a favor e contra e notícias. Tudo é calculado aqui, com os preços e as notícias da app; nada é inventado.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from statistics import median

from ..services.news import credibility
from . import cerebro as B
from . import ciclo as K
from . import dados as D
from . import empresa as E
from . import entende as N
from . import leitura as L
from . import mundo as M
from . import noticias as Q
from . import plano as P
from . import raiox
from . import tec as T
from . import valor as V

pc, num = T.pc, T.num
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
SIMPLES = {"SPY": "Bolsa americana", "QQQ": "Tecnológicas americanas", "IWM": "Empresas pequenas americanas", "GC=F": "Ouro", "CL=F": "Petróleo", "DX-Y.NYB": "Dólar", "HG=F": "Cobre", "^VIX": "Medo na bolsa",
           "^STOXX50E": "Bolsa europeia", "^TNX": "Juros americanos a 10 anos"}
PAL = {"comprar": "Comprar", "esperar": "Esperar", "evitar": "Evitar"}


# ---------------------------------------------------------------- peças
def nome(s: str) -> str:
    return SIMPLES.get(s) or B.nome(s)


def art(s: str, prep: str = "") -> str:
    """O nome com artigo: "a NVIDIA", "da Bitcoin", "no petróleo"."""
    if s in D.ETFS and s != "SPY":
        return {"": "", "de": "de ", "em": "em ", "a": "a "}[prep] + nome(s)
    t = N.NOME_MOTOR.get(s) or "a " + nome(s)
    g, resto = t.split(" ", 1)
    k = {"a": 0, "o": 1, "os": 2}[g]
    return {"": g, "de": ("da", "do", "dos")[k], "em": ("na", "no", "nos")[k], "a": ("à", "ao", "aos")[k]}[prep] + " " + resto


def _baixa(t: str) -> str:
    """Minúscula no início, menos em nomes próprios."""
    p = t.split(" ")[0]
    return t if p in ("Bitcoin", "Reserva") or p in {nome(x["sym"]).split(" ")[0] for x in _lista()} else t[:1].lower() + t[1:]


def _cap(t: str) -> str:
    return t[:1].upper() + t[1:]


def _junta(v: list[str]) -> str:
    return v[0] if len(v) == 1 else ", ".join(v[:-1]) + " e " + v[-1] if v else ""


def _d(iso: str, ano: bool = False) -> str:
    return f"{int(iso[8:10])}/{int(iso[5:7])}" + (f"/{iso[:4]}" if ano else "")


def _usd(x: float) -> str:
    return f"{num(x, 0) if x >= 1000 else num(x)} dólares"


def linhas(t: str, series: list[tuple[str, list]], x: str = "", **k) -> dict:
    """Um gráfico de linhas. `series` = [(nome, [[data, valor], …])]; reduz os pontos para o ecrã."""
    def leve(p):
        z = max(1, len(p) // 130)
        fica = {q[0] for q in k.get("pontos") or []}  # os dias marcados ficam sempre na linha
        return [q for i, q in enumerate(p) if i % z == 0 or i == len(p) - 1 or q[0] in fica]
    return {"tipo": "linhas", "t": t, "x": x, "series": [{"nome": a, "pts": [[q[0], round(q[1], 6)] for q in leve(b)]} for a, b in series if len(b) > 1], **k}


def barras(t: str, itens: list[tuple], x: str = "", fmt: str = "pct", **k) -> dict:
    """`itens` = [(nome, valor, texto ou None, símbolo ou None)]"""
    return {"tipo": "barras", "t": t, "x": x, "fmt": fmt, "itens": [{"nome": i[0], "v": round(i[1], 6), "txt": (i[2] if len(i) > 2 else None) or (pc(i[1]) if fmt == "pct" else num(i[1], 0)), "sym": i[3] if len(i) > 3 else None} for i in itens], **k}


def tabela(t: str, cols: list[str], filas: list[dict], x: str = "") -> dict:
    """`filas` = [{"sym": …, "c": [texto ou {"v": texto, "tom": 1/-1}]}]"""
    return {"tipo": "tabela", "t": t, "x": x, "cols": cols, "filas": filas}


def numeros(itens: list[tuple], t: str = "") -> dict:
    return {"tipo": "numeros", "t": t, "itens": [{"nome": i[0], "v": i[1], "sub": i[2] if len(i) > 2 else None, "tom": i[3] if len(i) > 3 else None} for i in itens]}


def lados(favor: list[str], contra: list[str], t: str = "A favor e contra") -> dict:
    return {"tipo": "lados", "t": t, "favor": favor, "contra": contra}


def jornal(itens: list[dict], t: str = "Notícias", x: str = "") -> dict:
    return {"tipo": "noticias", "t": t, "x": x, "itens": [i for i in itens if "S&P" not in (i["titulo"] or "")][:6]}


def _tom(v: float | None) -> dict | str:
    return {"v": pc(v), "tom": 0 if v is None or abs(v) < 0.0005 else 1 if v > 0 else -1}


def resposta(titulo: str, texto: str, blocos: list, ativos: list[str] = (), seguir: list[str] = (), **k) -> dict:
    return {"titulo": titulo, "texto": texto.strip(), "blocos": [b for b in blocos if b and (b.get("itens") or b.get("series") or b.get("filas") or b.get("favor") or b.get("contra"))], "ativos": list(ativos), "seguir": list(seguir), **k}


# ---------------------------------------------------------------- contas
def _lista() -> list[dict]:
    return K.ESTADO.get("lista") or []


def _por() -> dict[str, dict]:
    return {x["sym"]: x for x in _lista()}


def _grupo(cripto: bool) -> list[dict]:
    return [x for x in _lista() if (x["tipo"] == "crypto") == cripto]


def ret(sym: str, dias: int) -> float | None:
    """Quanto mexeu em `dias` de calendário; com 1 dia, a última sessão."""
    r = D.FECHOS.get(sym) or []
    if len(r) < 3:
        return None
    if dias <= 1:
        return r[-1][1] / r[-2][1] - 1
    d = (date.fromisoformat(r[-1][0]) - timedelta(days=dias)).isoformat()
    if r[0][0] > d:
        return None
    v = next((x[1] for x in reversed(r) if x[0] <= d), None)
    return r[-1][1] / v - 1 if v else None


def _pares(a: str, b: str, nmax: int = 250, salto: int = 1) -> tuple[list[float], list[float], list[str]]:
    """Variações dos dois nos mesmos dias."""
    x, y = dict(D.FECHOS.get(a) or []), dict(D.FECHOS.get(b) or [])
    ds = sorted(set(x) & set(y))[-(nmax * salto + 1):]
    ds = ds[::-1][::salto][::-1] if salto > 1 else ds
    return [x[q] / x[p] - 1 for p, q in zip(ds, ds[1:])], [y[q] / y[p] - 1 for p, q in zip(ds, ds[1:])], ds


def correl(a: str, b: str, n: int = 250) -> float | None:
    x, y, _ = _pares(a, b, n)
    if len(x) < 60:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx, sy = sum((i - mx) ** 2 for i in x), sum((i - my) ** 2 for i in y)
    return sum((i - mx) * (j - my) for i, j in zip(x, y)) / (sx * sy) ** 0.5 if sx and sy else None


def beta(a: str, causa: str, n: int = 250, salto: int = 1) -> float | None:
    """Quanto mexe `a` por cada 1% de `causa`."""
    x, y, _ = _pares(causa, a, n, salto)
    if len(x) < 40:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    v = sum((i - mx) ** 2 for i in x)
    return sum((i - mx) * (j - my) for i, j in zip(x, y)) / v if v else None


def _anterior(sym: str, dias: int) -> str:
    r = D.FECHOS[sym]
    return r[-2][0] if dias <= 1 else (date.fromisoformat(r[-1][0]) - timedelta(days=dias)).isoformat()


def _base100(syms: list[str], dias: int) -> list[tuple[str, list]]:
    out = []
    ini = max((date.today() - timedelta(days=max(dias, 7))).isoformat(), *(D.FECHOS[s][0][0] for s in syms))
    for s in syms:
        r = [x for x in D.FECHOS[s] if x[0] >= ini]
        if len(r) > 1:
            out.append((nome(s), [[d, (v / r[0][1] - 1) * 100] for d, v in r]))
    return out


SESS = {"crypto": 1.0, "stock": 252 / 365, "etf": 252 / 365}


def _sessoes(sym: str, dias: int) -> int:
    return max(1, round(dias * SESS[D.tipo(sym)]))


async def _longa(sym: str) -> list[list]:
    """A história mais comprida que houver, até 10 anos. Fica guardada no disco: a mesma pergunta não pode ter números diferentes só porque um pedido falhou."""
    r = D.FECHOS.get(sym) or []
    cr = D.tipo(sym) == "crypto"
    if not r or cr and sym not in ("BTC", "ETH", "XRP", "BNB", "SOL", "DOGE", "ADA", "LTC", "BCH", "LINK", "AVAX", "XLM", "TRX", "DOT", "HBAR", "SHIB"):
        return r
    f = "longo_" + re.sub(r"[^A-Za-z0-9.\-]", "_", sym) + ".json"
    m = dict(r)

    def junta(v: list | None) -> list | None:  # a parte antiga mais os preços da app; se a escala não bater (uma divisão de ações, outra moeda), não serve
        com = [d for d, x in (v or []) if d in m][-12:-2]
        if not v or not com or sorted(abs(x / m[d] - 1) for d, x in v if d in com)[len(com) // 2] > 0.03:
            return None
        return [x for x in v if x[0] < r[0][0]] + r if v[0][0] < r[0][0] else None
    g = D.ler(f) or {}
    t = junta(g.get("rows"))
    if t and (date.today() - date.fromisoformat(g["em"])).days < 30:
        return t
    try:
        v = junta(await D.longo(f"{sym}-USD" if cr else sym))
    except Exception:  # noqa: BLE001 — sem internet fica a história que já cá está
        v = None
    if v:
        D.gravar(f, {"em": date.today().isoformat(), "rows": v})
    return v or t or r


def _curta(sym: str, k: list) -> str:
    """Aviso quando só há a história curta de uma ação que tem mais."""
    return " Só consegui dois anos de preços agora: com os dez anos a resposta vale mais, por isso volta a perguntar daqui a pouco." if sym in D.UNIVERSO and len(k) < 600 and D.travado() else ""


def _anos(k: list) -> str:
    a = (date.fromisoformat(k[-1][0]) - date.fromisoformat(k[0][0])).days / 365
    return f"{num(a, 0)} anos de preços" if a >= 2.5 else f"só {num(a, 1)} anos de preços"


def _grafico(sym: str, dias: int = 365, t: str | None = None, marcas: list | None = None) -> dict:
    """O preço com a média que decide a tendência."""
    r = D.FECHOS[sym]
    c = [x[1] for x in r]
    m = 50 if D.tipo(sym) == "crypto" else 200
    ini = (date.today() - timedelta(days=dias)).isoformat()
    s, med = 0.0, []
    for i, x in enumerate(c):
        s += x - (c[i - m] if i >= m else 0)
        if i >= m - 1 and r[i][0] >= ini:
            med.append([r[i][0], s / m])
    return linhas(t or f"Preço de {nome(sym)}, em dólares", [("Preço", [x for x in r if x[0] >= ini]), (f"Média de {m} dias", med)], "Acima da média, a tendência é de subida; abaixo, é de queda.", fmt="usd", marcas=marcas or [])


def _nots(sym: str) -> dict:
    return L.ler(sym, (B.CONTEXTO.get("noticias") or {}).get(sym) or [])


def _fonte(t: str | None) -> str:
    return re.split(r" - | \| ", t or "")[0]


def _ev(e: dict) -> dict:
    return {"titulo": _cap(e["frase"]) + "." if e.get("frase") else e["titulo"], "original": e["titulo"], "fonte": _fonte(e["fonte"]), "url": e["url"], "quando": e["quando"], "bom": e.get("bom"), "fontes": e.get("fontes")}


def _an(sym: str) -> dict | None:
    return B.analise(sym, None, _grupo(D.tipo(sym) == "crypto"))


def _dias_(n: float) -> str:
    n = round(n)
    return "1 dia" if n == 1 else f"{n} dias"


def _sim(x: dict) -> str:
    return "Sim, mas é arriscada" if x.get("contra") else {"comprar": "Sim", "esperar": "Ainda não", "evitar": "Não"}[x["decisao"]]


def _estado(x: dict) -> str:
    return "é compra, mas arriscada" if x.get("contra") else {"comprar": "é compra", "esperar": "é para esperar", "evitar": "é para evitar"}[x["decisao"]]


def _porque(a: dict) -> dict:
    r = a.get("razao") or []
    return lados([f"{x['t'].replace('O que falta: ', 'Falta ')}: {x['x']}" for x in r if x["bom"] is True and x["id"] != "conclusao"], [f"{x['t'].replace('O que falta: ', 'Falta ')}: {x['x']}" for x in r if x["bom"] is False and x["id"] != "conclusao"], "O que pesa a favor e contra")


def _condicoes(a: dict) -> dict:
    return {"tipo": "condicoes", "t": "As condições para comprar", "x": "É das melhores do momento, mas não passa em todas: por isso é uma compra arriscada." if a.get("contra") else "Só digo Comprar quando passam todas. Na cripto, se nenhuma passar, escolho as três melhores do momento e aviso que são arriscadas.", "itens": [{"nome": c["nome"], "ok": c["ok"], "txt": _cap(c["texto"]) + "."} for c in a["condicoes"]]}


def _plano(a: dict) -> dict:
    p = a["plano"]
    if p.get("so_lucro"):
        base = [("Vender a", num(p["alvo"]) + " $", pc(p["alvo_pct"]), "pos"), ("Se cair", "Esperas", "só vendes com lucro", None), ("Chegaram à venda", f"{a['prova']['ganhou']} em 100", "no primeiro mês, em compras parecidas"),
                ("Presas mais de 6 meses", f"{100 - B.espera(bool(a.get('contra')), (a.get('escolha') or {}).get('lugar', 1) - 1)['dias180']} em 100", "é o risco de não vender a perder", "neg")]
    else:
        base = [("Vender a", num(p["alvo"]) + " $", pc(p["alvo_pct"]), "pos"), ("Sair se cair até", num(p["limite"]) + " $", pc(p["limite_pct"]), "neg"), ("Acabaram com lucro", f"{a['prova']['ganhou']} em 100", "compras parecidas do passado"),
                ("Demora típica", _dias_(a['prova']['dias']), "quando corre bem")]
    return numeros(base, "O plano de venda" if a["decisao"] == "comprar" else "O plano, para quando passar a ser compra")


def _empresa(sym: str) -> dict | None:
    """P/E, dívida e analistas, em números grandes."""
    v = V.ler_empresa(sym)
    return numeros([(i["t"], i["v"], None, "pos" if i["bom"] is True else "neg" if i["bom"] is False else None) for i in v["itens"]], "A empresa vale o preço?") if v else None


def _contas(sym: str) -> dict | None:
    q = (E.ler().get("contas") or {}).get(sym) or {}
    ts = sorted(q)[-8:]
    v = [(f"{t[5]}.º tri. {t[2:4]}", q[t][0], f"{num(q[t][0] / 1e9, 1)} mil M$") for t in ts if q[t][0]]
    return barras("Vendas por trimestre", v, "Em milhares de milhões de dólares, das contas que a empresa entregou.", fmt="usd") if len(v) >= 3 else None


# ---------------------------------------------------------------- um ativo
async def ativo(p: dict, c: dict) -> dict:
    sym, foco = p["syms"][0], p.get("foco") or "geral"
    a = _an(sym)
    nm = nome(sym)
    if not a:
        return resposta(nm, f"{nm} tem pouca história para uma opinião honesta: preciso de 210 dias de preços.", [_grafico(sym)] if len(D.FECHOS.get(sym) or []) > 2 else [], [sym])
    tp, k = a["tipo"], D.FECHOS[sym]
    ano = [x[1] for x in k if x[0] >= (date.today() - timedelta(days=365)).isoformat()]
    topo = a["preco"] / max(ano) - 1
    ficha = numeros([("Nota", f"{a['nota']} em 100", PAL[a["decisao"]]), ("Preço", num(a["preco"]) + " $", f"{pc(a['dia'])} no último dia"), ("Num mês", pc(a["mes"]), None, "pos" if (a["mes"] or 0) > 0 else "neg"), ("Num ano", pc(a["ano"]), None, "pos" if (a["ano"] or 0) > 0 else "neg"),
                     ("Face ao máximo do ano", pc(topo), None), ("Mexe num dia normal", pc(a["atr"], sinal=False), None)])
    nt = a["noticias"]
    evs = jornal([_ev(e) for e in nt["eventos"]] or [{**x, "original": None, "bom": None} for x in nt["recentes"][:5]], f"O que se diz {art(sym, 'de')}")
    meu = next((i for i in (c.get("guarda") or {}).get("itens") or [] if i["sym"] == sym), None)
    seg = {"geral": [f"O que pode correr mal com {art(sym)}?", f"O que costuma acontecer {art(sym, 'a')} depois de cair 10%?", f"Quanto pode subir {art(sym)} num mês?"], "vender": [f"Quanto pode cair {art(sym)} num mês?", "Como estão as minhas compras?"]}.get(foco, [f"Vale a pena comprar {nm}?", f"Quanto pode subir {art(sym)} num mês?"])
    if foco == "vender":
        m = T.media(D.serie(sym), 50 if tp == "crypto" else 200)
        sobe = a["preco"] > m
        if meu:
            tx = f"{meu['acao']}. A tua compra {art(sym, 'de')} está com {pc((meu['ganho_pct'] or 0) / 100)}. {meu['texto']}"
            b0 = numeros([("O teu ganho", pc((meu["ganho_pct"] or 0) / 100), None, "pos" if (meu["ganho_pct"] or 0) > 0 else "neg"), ("Compraste a", num(meu["entrada"])), ("Está a", num(meu["preco"])), *([("Vender a", num(meu["alvo"]), pc(meu["alvo"] / meu["preco"] - 1) + " daqui")] if meu.get("alvo") else [])], "A tua compra")
        else:
            b0 = None
            tx = f"Não tenho {art(sym)} registada nas tuas compras, por isso não sei a que preço entraste. " + (
                f"A tendência de fundo é de subida e só se perde abaixo de {_usd(m)}. Enquanto estiver acima, não vejo razão para vender." if sobe else
                f"{_cap(art(sym))} está em queda, abaixo da média de {_usd(m)}. " + ("Na cripto a tua regra é só vender com lucro: se estiveres a perder, não compres mais desta e espera. Se estiveres a ganhar, eu vendia." if tp == "crypto" else "Não compres mais. Se a mantiveres, volta a ter tendência de subida só acima desse preço."))
        return resposta(f"Vender {nm}?", tx, [b0, _grafico(sym), _porque(a), evs], [sym], seg)
    if foco == "noticias":
        tx = f"{nt['texto']} O preço fez {pc(a['dia'])} no último dia e {pc(a['semana'])} numa semana."
        j = L.ja_no_preco(sym, nt)
        return resposta(f"Notícias de {nm}", tx + (f" {j}" if j and j not in tx else ""), [evs, _grafico(sym, 120, f"{nm} nos últimos quatro meses")], [sym], seg)
    if foco == "risco":
        h = _quedas(k)
        pior = max(h, key=lambda x: x[2]) if h else None
        b, cau = beta(sym, "BTC" if tp == "crypto" and sym != "BTC" else "SPY"), "Bitcoin" if tp == "crypto" and sym != "BTC" else "bolsa americana"
        tx = f"O maior risco: {_baixa(a['riscos'][0]) if a['riscos'] else 'o mercado virar.'} Num dia normal mexe {pc(a['atr'], sinal=False)}"
        tx += f", e a pior queda desde {_d(k[0][0], True)} foi de {pc(pior[2], 0, False)}." if pior else "."
        if b and abs(b) > 0.2:
            tx += f" Quando a {cau} cai 10%, {art(sym)} costuma cair perto de {pc(max(0, b) * 0.1, 0, False)}."
        return resposta(f"Riscos de {nm}", tx, [{"tipo": "lista", "t": "O que pode correr mal", "itens": a["riscos"]}, linhas("Distância ao máximo anterior", [(nm, _abaixo(k))], "Zero é um novo máximo. Quanto mais fundo, maior a perda de quem comprou no topo.", fmt="pontos", area=True),
                        tabela("As maiores quedas", ["De", "Até ao fundo", "Queda", "Recuperou"], [{"c": [_d(x[0], True), _d(x[1], True), {"v": pc(-x[2], 0), "tom": -1}, f"em {x[3]} dias" if x[3] else "ainda não"]} for x in sorted(h, key=lambda x: -x[2])[:5]]) if h else None, evs], [sym], seg)
    if foco == "contas":
        q = E.de(sym) if tp == "stock" else None
        neg = next((x for x in a.get("razao") or [] if x["id"] == "negocio"), None)
        if tp == "crypto":
            m = (E.ler().get("moedas") or {}).get(sym) or {}
            tx = (neg or {}).get("x") or f"{nm} é uma criptomoeda: não tem vendas nem lucros. O preço depende da procura."
            return resposta(f"{nm} por dentro", tx, [numeros([("Lugar no mundo", f"{m['lugar']}.ª"), ("Valor total", f"{num(m['valor'] / 1e9, 0)} mil M$"), ("Face ao recorde", pc(m["recorde"]))]) if m.get("lugar") and m.get("recorde") is not None else None, _grafico(sym)], [sym], seg)
        if not q:
            return resposta(f"Contas de {nm}", f"Ainda não tenho as contas {art(sym, 'de')}. Quanto ao preço, hoje {_estado(a)}, com nota {a['nota']}.", [ficha, _grafico(sym)], [sym], seg)
        res = next((x for x in a["condicoes"] if x["nome"] == "Sem resultados à porta"), None)
        tx = (neg or {}).get("x") or f"No {q['trimestre']} vendeu {num(q['vendas'] / 1e9, 1)} mil milhões de dólares."
        await V.buscar(sym)
        vl = {i["id"]: i for i in (V.ler_empresa(sym) or {"itens": []})["itens"]}
        ped = N.n(p.get("texto", ""))
        if "divid" in ped and re.search(r"divida|endivid", ped):
            tx = vl["divida"]["x"] if "divida" in vl else "Ainda não consegui a dívida desta empresa: volta a perguntar mais tarde."
        elif "analist" in ped and "analistas" in vl:
            tx = vl["analistas"]["x"] + (" " + vl["futuro"]["x"] if "futuro" in vl else "")
        elif re.search(r"\bp/?e\b|face ao lucro", ped):
            tx = vl["preco"]["x"] if "preco" in vl else "Ainda não consegui o P/E desta empresa: volta a perguntar mais tarde."
        return resposta(f"Contas de {nm}", tx + (f" Sobre os próximos resultados: {res['texto']}." if res else ""), [numeros([("Vendas", f"{num(q['vendas'] / 1e9, 1)} mil M$" if q["vendas"] else "—", q["trimestre"]), ("Cresceram", pc(q["cresce"]), "num ano", "pos" if (q["cresce"] or 0) > 0 else "neg"), ("Lucro", f"{num(q['lucro'] / 1e9, 1)} mil M$", None, "pos" if q["lucro"] > 0 else "neg"),
                         ("Margem", pc(q["margem"], sinal=False), f"era {pc(q['margem_antes'], sinal=False)}" if q["margem_antes"] is not None else None)]), _empresa(sym), _contas(sym), _grafico(sym)], [sym], seg)
    if foco == "entrada":
        g = a.get("gatilho") or {}
        falta = [_baixa(x["nome"]) for x in a["condicoes"] if not x["ok"]]
        if a["decisao"] == "comprar":
            tx = f"Agora. {nm} passa todas as condições a {_usd(a['preco'])}. {a['veredicto']}"
        else:
            tx = f"Ainda não a este preço ({_usd(a['preco'])}). " + (f"Interessa se {g['texto'][0].lower() + g['texto'][1:]}." if g.get("texto") else "") + f" Falta: {_junta(falta)}."
        return resposta(f"A que preço comprar {nm}", tx, [_condicoes(a), _grafico(sym, marcas=[{"v": g["preco"], "nome": "Passa a interessar"}] if g.get("preco") and g.get("sym") == sym else None), _plano(a)], [sym], seg)
    if foco == "dias":
        d0 = (date.today() - timedelta(days=p.get("dias") or 365)).isoformat()
        z = sorted(((y[1] / x[1] - 1, y[0]) for x, y in zip(k, k[1:]) if y[0] >= d0))
        if len(z) < 5:
            return resposta(nm, "Não tenho dias suficientes para responder.", [_grafico(sym)], [sym])
        total = ret(sym, p.get("dias") or 365)
        tx = f"O melhor dia {art(sym, 'de')} foi {_d(z[-1][1], True)}, com {pc(z[-1][0])}, e o pior foi {_d(z[0][1], True)}, com {pc(z[0][0])}. "
        sem = 1.0
        for g, _ in z[:-5]:
            sem *= 1 + g
        if total is not None:
            tx += f"No período todo fez {pc(total)}. Sem os cinco melhores dias teria feito {pc(sem - 1)}: por isso é tão difícil acertar entrando e saindo."
        return resposta(f"Os melhores e piores dias {art(sym, 'de')}", tx, [barras("Os cinco melhores e os cinco piores", [(_d(d, True), g) for g, d in [*z[-5:][::-1], *z[:5][::-1]]]), _grafico(sym, p.get("dias") or 365)], [sym], seg)
    if foco == "quedas":
        lg = await _longa(sym)
        ab, q = _abaixo(lg), abs(p.get("pct") or 0.2)
        mx = max(lg, key=lambda x: x[1])
        h = _quedas(lg, q)
        rec = sorted(x[3] for x in h if x[3])
        tx = f"{_cap(art(sym))} está {pc(-ab[-1][1] / 100, sinal=False)} abaixo do máximo de {_usd(mx[1])}, feito em {_d(mx[0], True)}. " if ab[-1][1] < -0.5 else f"{_cap(art(sym))} está no máximo ou muito perto dele. "
        tx += (f"Em {_anos(lg)} caiu {pc(q, 0, False)} ou mais {len(h)} {'vez' if len(h) == 1 else 'vezes'}." + (f" Do fundo até voltar ao máximo demorou entre {rec[0]} e {rec[-1]} dias, {round(median(rec))} no caso do meio." if len(rec) > 1 else f" Na que recuperou, demorou {rec[0]} dias." if rec else "") + (" A última ainda não recuperou, e ninguém garante que recupere." if h[-1][3] is None else "") if h else f"Em {_anos(lg)} nunca caiu {pc(q, 0, False)}.")
        if ab[-1][1] < -5:
            tx += f" Para lá voltar tem de subir {pc(mx[1] / lg[-1][1] - 1, 0, False)}: depois de uma queda, a subida precisa de ser sempre maior."
        return resposta(f"As quedas {art(sym, 'de')}", tx, [linhas("Distância ao máximo anterior", [(nm, ab)], "Zero é um novo máximo. Quanto mais fundo, maior a perda de quem comprou no topo.", fmt="pontos", area=True), tabela("As quedas desse tamanho", ["De", "Até ao fundo", "Queda", "Recuperou"], [{"c": [_d(x[0], True), _d(x[1], True), {"v": pc(-x[2], 0), "tom": -1}, f"em {x[3]} dias" if x[3] else "ainda não"]} for x in h[-10:][::-1]])], [sym], seg)
    if foco == "caro":
        lg = await _longa(sym)
        c = [x[1] for x in lg]
        m, soma, est = 50 if tp == "crypto" else 200, 0.0, []
        for i, x in enumerate(c):
            soma += x - (c[i - m] if i >= m else 0)
            if i >= m - 1:
                est.append(x / (soma / m) - 1)
        ag = est[-1]
        pcl = round(100 * sum(z < ag for z in est) / len(est))
        q = E.de(sym) if tp == "stock" else None
        diz = "Está cara para o que costuma ser" if pcl >= 80 else "Está barata para o que costuma ser" if pcl <= 20 else "Nem cara nem barata para o que costuma ser"
        tx = f"{diz}. O preço está {pc(abs(ag), sinal=False)} {'acima' if ag > 0 else 'abaixo'} da média de {m} dias, mais alto do que em {pcl} de cada 100 dias, com {_anos(lg)}. Está {pc(topo)} face ao máximo do ano. "
        if q and q["cresce"] is not None:
            tx += f"O negócio {'ajuda a justificar o preço' if q['cresce'] > 0.08 and q['lucro'] > 0 else 'não ajuda muito a justificar o preço'}: as vendas {'cresceram' if q['cresce'] >= 0 else 'caíram'} {pc(abs(q['cresce']), sinal=False)} num ano" + (f" e ficam {num((q['margem'] or 0) * 100, 0)} de lucro em cada 100 vendidos. " if q["margem"] and q["lucro"] > 0 else ". ")
        if tp == "stock":
            await V.buscar(sym)
            pe = next((i for i in (V.ler_empresa(sym) or {"itens": []})["itens"] if i["id"] == "preco"), None)
            tx += pe["x"] + " " if pe else "Isto compara a ação com ela própria. Ainda não tenho o P/E desta, por isso não te digo se é cara face às outras. "
        elif pcl <= 20:
            tx += "Mas barata não quer dizer que vá subir: em queda, pode sempre ficar mais barata. "
        return resposta(f"{_cap(art(sym))} está cara?", tx + f"A minha leitura de hoje: {_estado(a)}, com nota {a['nota']}.", [ficha, linhas("Distância à média", [(nm, [[lg[i + m - 1][0], z * 100] for i, z in enumerate(est)])], f"Em percentagem, face à média de {m} dias. Quanto mais alto, mais esticado está o preço.", fmt="pontos"), _empresa(sym) if tp == "stock" else None, _contas(sym) if tp == "stock" else None], [sym], seg)
    if foco == "caiu":
        q = abs(p.get("pct") or 0.1)
        lg = await _longa(sym)
        h = [x for x in _quedas(lg, q)]
        rec = [x[3] for x in h if x[3]]
        lim = a["plano"]["limite_pct"]
        if tp == "crypto":
            tx = f"Pela tua regra, não vendias: esperavas até voltar a dar lucro, e não punhas mais dinheiro {art(sym, 'em')} enquanto estivesse a cair. "
        else:
            tx = f"Já não a tinhas: a app manda sair quando cai {pc(abs(lim), 0, False)}, a {_usd(a['plano']['limite'])}. " if q >= abs(lim) else f"Mantinhas: o limite de perda desta está em {pc(lim, 0)}, a {_usd(a['plano']['limite'])}, e {pc(q, 0, False)} ainda fica dentro do que ela costuma mexer. "
        tx += (f"Com {_anos(lg)}, {art(sym)} caiu {pc(q, 0, False)} ou mais desde um máximo {len(h)} {'vez' if len(h) == 1 else 'vezes'}" + (f", e quando recuperou demorou {round(median(rec))} dias no caso do meio" if rec else "") + (", e ainda não recuperou da última. " if h[-1][3] is None else ". ") if h else f"Nos dados que tenho, {art(sym)} nunca caiu tanto. ")
        tx += f"Hoje {_estado(a)}, com nota {a['nota']}" + (", por isso eu nem entrava agora." if a["decisao"] != "comprar" else ".")
        return resposta(f"Se {art(sym)} cair {pc(q, 0, False)}", tx, [tabela("As quedas desse tamanho", ["De", "Até ao fundo", "Queda", "Recuperou"], [{"c": [_d(x[0], True), _d(x[1], True), {"v": pc(-x[2], 0), "tom": -1}, f"em {x[3]} dias" if x[3] else "ainda não"]} for x in h[-10:][::-1]]), linhas("Distância ao máximo anterior", [(nm, _abaixo(lg))], "Zero é um novo máximo.", fmt="pontos", area=True), _plano(a)], [sym], seg)
    antes = f"Não tenho uma resposta exata para isso, mas digo-te o que sei {art(sym, 'de')}. " if p.get("duvida") else ""
    raz = {x["id"]: x for x in a.get("razao") or []}
    k = "ideia" if "ideia" in raz else None
    pts = [raz[z]["x"] for z in (k, "falta0" if a["decisao"] != "comprar" else "forca") if z and z in raz]
    tx = antes + f"{'Comprar agora? ' if antes else ''}{_sim(a)}. {a['veredicto'].split('ainda não. ')[-1]} Tem nota {a['nota']} em 100." + "".join("\n\n" + z for z in pts) + (f"\n\n{raz['noticias']['x']}" if nt["eventos"] and "noticias" in raz else "") + (f"\n\nO que me preocupa: {_baixa(a['riscos'][0])}" if a["riscos"] and a["decisao"] == "comprar" else "")
    lg = await _longa(sym)
    h = raiox.historia(sym, lg if tp != "crypto" else None)
    hb = barras(f"As outras vezes em que {art(sym)} deu este sinal", [(_d(v["de"], True), v["ret"]) for v in h["vezes"][-14:]], f"Resultado de cada compra com este mesmo plano, já com custos. {h['lucro']} de {h['n']} deram lucro." + (" São poucas vezes para tirar conclusões." if h["poucas"] else "")) if h and h["n"] >= 3 else None
    return resposta(f"{nm}: {PAL[a['decisao']].lower()}", tx, [ficha, _grafico(sym), _porque(a), _condicoes(a), hb, _contas(sym) if tp == "stock" else None, _plano(a) if a["decisao"] != "evitar" else None, evs], [sym], seg)


def _abaixo(k: list[list]) -> list[list]:
    m, out = 0.0, []
    for d, v in k:
        m = max(m, v)
        out.append([d, (v / m - 1) * 100])
    return out


def _quedas(k: list[list], minimo: float = 0.1) -> list[tuple]:
    """(do máximo, ao fundo, tamanho, dias até recuperar ou None)"""
    out, topo, fundo = [], k[0], None
    for d, v in k:
        if v >= topo[1]:
            if fundo and 1 - fundo[1] / topo[1] >= minimo:
                out.append((topo[0], fundo[0], 1 - fundo[1] / topo[1], (date.fromisoformat(d) - date.fromisoformat(fundo[0])).days))
            topo, fundo = [d, v], None
        elif not fundo or v < fundo[1]:
            fundo = [d, v]
    if fundo and 1 - fundo[1] / topo[1] >= minimo:
        out.append((topo[0], fundo[0], 1 - fundo[1] / topo[1], None))
    return out


# ---------------------------------------------------------------- comparar e relacionar
async def comparar(p: dict, c: dict) -> dict:
    por = _por()
    xs = [y for y in (por.get(s) or B.avaliar(s) for s in p["syms"][:6]) if y]
    if len(xs) < 2:
        return await ativo({**p, "syms": p["syms"][:1], "foco": "geral"}, c)
    dias, qd = p.get("dias") or 365, p.get("quando") or "num ano"
    xs.sort(key=lambda x: (-x["nota"], -x["bruto"]))
    r = {x["sym"]: ret(x["sym"], dias) for x in xs}
    com = [x for x in xs if r[x["sym"]] is not None]
    m1, m2 = xs[0], xs[1]
    tx = f"{'A menos má' if m1['decisao'] == 'evitar' else 'A melhor'} agora é {art(m1['sym'])}, com nota {m1['nota']}" + (f", e {_estado(m1)}. " if m1["decisao"] == "comprar" else f", mas nenhuma é compra hoje. " if all(x["decisao"] != "comprar" for x in xs) else ". ")
    pt = {q["nome"]: q["valor"] for q in m2["partes"]}
    ganha = sorted(((q["valor"] - pt.get(q["nome"], 0)) * q["peso"], q["nome"].lower()) for q in m1["partes"])[::-1]
    if ganha[0][0] > 150:
        tx += f"Bate {art(m2['sym'])} sobretudo em: {_junta([z for v, z in ganha if v > 150][:2])}. "
    if len(com) > 1:
        com.sort(key=lambda x: -r[x["sym"]])
        tx += f"{_cap(qd)}, {'a melhor foi' if r[com[0]['sym']] > 0 else 'a que menos caiu foi'} {art(com[0]['sym'])} ({pc(r[com[0]['sym']])}) e {'a pior foi' if r[com[-1]['sym']] > 0 or r[com[0]['sym']] > 0 else 'a que mais caiu foi'} {art(com[-1]['sym'])} ({pc(r[com[-1]['sym']])}). "
    calma = min(xs, key=lambda x: x["atr"])
    tx += f"A mais calma é {art(calma['sym'])}: mexe {pc(calma['atr'], sinal=False)} num dia normal."
    if len(xs) == 2:
        k = correl(xs[0]["sym"], xs[1]["sym"])
        if k is not None:
            tx += " As duas costumam subir e descer juntas, por isso ter ambas protege pouco." if k > 0.65 else " Mexem de forma bastante diferente: ter as duas espalha o risco." if k < 0.3 else ""
    cr = {x["sym"]: (E.de(x["sym"]) or {}).get("cresce") for x in xs}
    cols = ["", *[x["nome"] for x in xs]]

    def fila(t, f, melhor=None):
        v = [f(x) for x in xs]
        b = melhor([z for z in v if z[0] is not None], key=lambda z: z[0])[0] if melhor and len({z[1] for z in v if z[0] is not None}) > 1 else None
        return {"c": [t, *[{"v": z[1], "tom": 1 if b is not None and z[0] == b else 0} for z in v]]}
    filas = [fila("Nota", lambda x: (x["nota"], str(x["nota"])), max), fila("Decisão", lambda x: (None, PAL[x["decisao"]])), fila(_cap(qd), lambda x: (r[x["sym"]], pc(r[x["sym"]])), max), fila("Num mês", lambda x: (x["mes"], pc(x["mes"])), max),
             fila("Num dia normal mexe", lambda x: (x["atr"], pc(x["atr"], sinal=False)), min), fila("Força face às outras", lambda x: (x["forca"], f"{num(x['forca'], 0)} em 100"), max),
             *([fila("Vendas num ano", lambda x: (cr[x["sym"]], pc(cr[x["sym"]])), max)] if sum(v is not None for v in cr.values()) > 1 else []), fila("Tom das notícias", lambda x: (x["tom"], "bom" if x["tom"] > 0.05 else "mau" if x["tom"] < -0.05 else "neutro"), max)]
    s = [x["sym"] for x in xs]
    return resposta(" ou ".join(x["nome"] for x in xs) + "?", tx, [linhas(f"Quanto ganhou cada uma, {qd}", _base100(s, dias), "Todas a começar no mesmo ponto, em percentagem.", fmt="pontos"), tabela("Lado a lado", cols, filas, "O melhor de cada linha está a cor."),
                    barras("Nota de cada uma", [(x["nome"], x["nota"], str(x["nota"]), x["sym"]) for x in xs], fmt="nota")], s, [f"Compro {m1['nome']} agora?", f"Se a {'Bitcoin' if m1['tipo'] == 'crypto' else 'bolsa americana'} cair 10%, o que acontece {art(m1['sym'], 'a')} e {art(m2['sym'], 'a')}?"])


async def relacao(p: dict, c: dict) -> dict:
    s = p["syms"]
    if len(s) == 1:  # o que junta bem com isto
        x0, por = s[0], _por()
        v = sorted(((k, x) for x in _lista() if x["sym"] != x0 and x["nota"] >= 45 and x["tipo"] != "etf" and (k := correl(x0, x["sym"])) is not None), key=lambda z: z[0])[:60]
        if not v:
            return resposta(f"Diversificar {art(x0, 'de')}", "Hoje não encontro nada com nota decente que mexa de forma diferente.", [], [x0])
        v = sorted([z for z in v if z[0] < 0.25] or v[:10], key=lambda z: -z[1]["nota"])[:8]
        tx = f"Para equilibrar {art(x0)}, o que tem melhor nota e mexe de forma diferente é {art(v[0][1]['sym'])} (nota {v[0][1]['nota']}). " + ("Já é compra." if v[0][1]["decisao"] == "comprar" else "Ainda não é compra hoje, por isso fica de olho.") + f" Quando {art(x0)} cai, estas não costumam cair com ela."
        return resposta(f"O que combina com {art(x0)}", tx, [tabela("Mexem de forma diferente", ["", "Nota", "Decisão", "Parecença", "Num mês"], [{"sym": x["sym"], "c": [x["nome"], str(x["nota"]), PAL[x["decisao"]], _parecenca(k), _tom(x["mes"])]} for k, x in v], "Parecença: 0 quer dizer que não têm nada a ver uma com a outra, 100 que andam sempre juntas."),
                        linhas("No último ano", _base100([x0, *[x["sym"] for _, x in v[:3]]], 365), "Todas a começar no mesmo ponto, em percentagem.", fmt="pontos")], [x0, *[x["sym"] for _, x in v[:3]]], [f"Compro {v[0][1]['nome']} agora?"])
    pr = sorted(((k, a, b) for i, a in enumerate(s) for b in s[i + 1:] if (k := correl(a, b)) is not None), key=lambda z: -z[0])
    if not pr:
        return resposta("Andam juntas?", "Não têm dias suficientes em comum para comparar.", [], s)
    k, a, b = pr[0]
    diz = "Sim, andam quase sempre juntas" if k > 0.65 else "Mais ou menos: têm dias em comum, mas cada uma tem vida própria" if k > 0.35 else "Pouco: cada uma mexe por si"
    tx = f"{diz}. A parecença entre {art(a)} e {art(b)} no último ano é de {_parecenca(k)}. " + ("Ter as duas é quase como ter o dobro de uma: se uma cair, a outra deve cair também." if k > 0.65 else "Ter as duas já espalha alguma coisa do risco." if k > 0.35 else "Ter as duas espalha bem o risco.")
    return resposta("Andam juntas?", tx, [linhas("No último ano", _base100(s[:5], 365), "Todas a começar no mesmo ponto, em percentagem.", fmt="pontos"), barras("Parecença entre cada par", [(f"{nome(a)} e {nome(b)}", k * 100, _parecenca(k)) for k, a, b in pr[:10]], "Mede se sobem e descem nos mesmos dias.", fmt="nota")], s, [f"{nome(a)} ou {nome(b)}?"])


def _parecenca(k: float) -> str:
    return f"{num(max(0, k) * 100, 0)} em 100"


# ---------------------------------------------------------------- listas com filtros
EUROPA: dict = {}  # quem sabe se uma ação está numa bolsa europeia disponível na Trading 212
MEDIDA = {"nota": "Nota", "ret": "Mexeu", "atr": "Mexe num dia normal", "forca": "Força", "cresce": "Vendas num ano", "margem": "Margem de lucro", "maximo": "Face ao máximo", "tom": "Notícias", "preco": "Preço", "lucro": "Lucro", "pe": "P/E", "divida": "Dívida", "previsao": "Previsão dos analistas"}


def _medir(x: dict, m: str, dias: int) -> float | None:
    s = x["sym"]
    if m in ("nota", "atr", "forca", "tom", "preco"):
        return x[m]
    if m == "ret":
        return ret(s, dias)
    if m in ("cresce", "margem", "lucro"):
        return (E.de(s) or {}).get(m)
    if m in ("pe", "divida", "previsao"):
        q = V.de(s) or {}
        if m == "previsao":
            return q["alvo"] / x["preco"] - 1 if q.get("alvo") and (q.get("analistas") or 0) >= 3 else None
        return q[m] if (q.get(m) or 0) > 0 or m == "divida" and q.get(m) == 0 else None
    if m == "maximo":
        v = D.serie(s)[-(365 if x["tipo"] == "crypto" else 252):]
        return v[-1] / max(v) - 1
    if m == "europa":
        return 1.0 if EUROPA.get("f") and EUROPA["f"](s) else 0.0
    if m == "tend":
        v = D.serie(s)
        k = T.media(v, 50 if x["tipo"] == "crypto" else 200)
        return v[-1] / k - 1 if k else None
    ok = {q["nome"]: q["ok"] for q in x["condicoes"]}
    return float(x["decisao"] == "comprar") if m == "compra" else float(ok.get("Preço em saldo", False)) if m == "saldo" else float(ok.get("Sem resultados à porta", True)) if m == "sem_res" else None


def _mostra(m: str, v: float | None) -> str:
    return "—" if v is None else str(round(v)) if m == "nota" else num(v, 0) if m == "pe" else f"{num(v * 100, 0)} por 100" if m == "divida" else f"{num(v, 0)} em 100" if m == "forca" else ("boas" if v > 0.05 else "más" if v < -0.05 else "neutras") if m == "tom" else num(v) + " $" if m == "preco" else (f"{num(v / 1e9, 1)} mil M$" if abs(v) >= 1e9 else f"{num(v / 1e6, 0)} M$") if m == "lucro" else pc(v, sinal=m not in ("atr", "margem"))


def _diz_filtro(f: list, qd: str) -> str:
    m, s, v = f[:3]
    qd = f[4] if len(f) > 4 else qd
    mais = s == ">"
    return {"nota": f"têm nota {'acima' if mais else 'abaixo'} de {num(v, 0)}", "ret": (f"{'subiram' if mais else 'caíram'} {qd}" if not v else f"{'subiram' if v > 0 else 'caíram'} mais de {pc(abs(v), 0, False)} {qd}"), "atr": f"mexem {'mais' if mais else 'menos'} de {pc(v, 1, False)} por dia",
            "cresce": "têm vendas a crescer" + (f" mais de {pc(v, 0, False)}" if v else ""), "margem": f"têm margem acima de {pc(v, 0, False)}", "lucro": "dão lucro", "europa": "estão à venda em euros numa bolsa europeia", "tend": "estão em tendência de " + ("subida" if mais else "queda"), "maximo": "estão perto do máximo do ano", "tom": "têm boas notícias" if mais else "têm más notícias",
            "saldo": "estão em saldo", "compra": "são compra hoje", "sem_res": "não têm resultados nos próximos dias", "preco": f"custam {'mais' if mais else 'menos'} de {num(v, 0)}", "forca": "das mais fortes", "pe": f"têm P/E abaixo de {num(v, 0)}" if not mais else "dão lucro, por isso têm P/E", "divida": f"devem {'mais' if mais else 'menos'} de {num(v * 100, 0)} por cada 100 dos donos", "previsao": "têm previsões dos analistas acima do preço de hoje" + (f" em mais de {pc(v, 0, False)}" if v else "")}[m]


async def lista(p: dict, c: dict) -> dict:
    dias, qd = p.get("dias") or 30, p.get("quando") or "num mês"
    fs, ordem = [list(f) for f in p.get("filtros") or []], p.get("ordem") or "nota"
    desc, quer = p.get("desc", True), p.get("n") or 8
    st, me = p.get("setores"), p.get("menos")
    cripto = p.get("classe") == "crypto" and not st
    base = [x for x in _lista() if x["tipo"] != "etf"]
    DAS_CONTAS = ("cresce", "margem", "lucro", "sem_res", "pe", "divida", "previsao")
    soc = any(f[0] in DAS_CONTAS for f in fs) or ordem in DAS_CONTAS
    if cripto:
        base = [x for x in base if x["tipo"] == "crypto"]
        fs = [f for f in fs if f[0] not in DAS_CONTAS]
        ordem = "nota" if ordem in DAS_CONTAS else ordem
    elif st or me or soc or p.get("classe") == "stock":
        base = [x for x in base if x["tipo"] == "stock"]
    if p.get("minhas"):
        meus = {i["sym"] for i in (c.get("guarda") or {}).get("itens") or []}
        base = [x for x in base if x["sym"] in meus]
    if st:
        base = [x for x in base if x["setor"] in st]
    if me:
        base = [x for x in base if x["setor"] not in me]
    if cripto:
        for f in fs:
            if f[0] == "atr" and f[2] == 0.022:
                f[2] = 0.045  # na cripto, "calma" é outra escala
    EUROPA["f"] = c.get("europa")
    if p.get("ref"):  # "que mexem menos do que a Solana"
        rx = _por().get(p["ref"])
        base = [x for x in base if x["sym"] != p["ref"]]
        for f in fs:
            f[2] = (_medir(rx, f[0], dias) if rx else None) or 0.0
    passa = lambda x, f: (v := _medir(x, f[0], f[3] if len(f) > 3 else dias)) is not None and (v > f[2] if f[1] == ">" else v < f[2])  # noqa: E731
    if falta := next((m for m in (ordem, *[f[0] for f in fs]) if m in ("pe", "divida", "previsao") and not any(_medir(x, m, dias) is not None for x in base)), None):
        return resposta("Procurar empresas", f"Ainda não tenho {'o P/E' if falta == 'pe' else 'a dívida' if falta == 'divida' else 'as previsões dos analistas'} destas empresas. Vou buscando umas quantas de cada vez, por isso volta a perguntar daqui a umas horas.", [], [], ["Quais são as ações com melhor nota?", "Que empresas têm as vendas a crescer mais?"])
    v = [x for x in base if all(passa(x, f) for f in fs)]
    quem = ("criptomoedas" if cripto else "ações") if cripto or p.get("classe") == "stock" or st or me or soc else "ativos"
    onde = (" de " + _junta(st[:3]) if st else "") + (" fora de " + _junta(me[:3]) if me else "")
    pedido = [_diz_filtro(f, qd) for f in fs]
    if p.get("ref"):
        pedido = [f"{'mais' if fs[0][1] == '>' else 'menos'} do que {art(p['ref'])} em “{MEDIDA[fs[0][0]].lower()}”: {_mostra(fs[0][0], fs[0][2])}"]
    aviso = ""
    if not v and fs:
        conta = [(sum(all(passa(x, g) for g in fs if g is not f) for x in base), f) for f in fs]
        k, fora = max(conta, key=lambda z: z[0])
        if k:
            aviso = f"Nenhuma das {len(base)} {quem}{onde} cumpre tudo. A condição que corta é “{_diz_filtro(fora, qd)}”. Sem ela ficam {k}."
            fs = [f for f in fs if f is not fora]
            v = [x for x in base if all(passa(x, f) for f in fs)]
        else:
            return resposta(_cap(f"{quem}{onde}"), f"Nenhuma das {len(base)} {quem}{onde} cumpre o que pediste: {_junta(pedido)}.", [], [], ["Quais são as ações com melhor nota?"])
    if not v:
        return resposta(_cap(f"{quem}{onde}"), f"Não acompanho nenhuma empresa{onde}.", [], [], ["O que compro hoje?"])
    fr = next((f for f in fs if f[0] == "ret" and len(f) > 3), None) if ordem == "ret" else None
    if fr:
        dias, qd = fr[3], fr[4]
    val = {x["sym"]: _medir(x, ordem, dias) for x in v}
    v.sort(key=lambda x: (val[x["sym"]] is None, -(val[x["sym"]] or 0) if desc else (val[x["sym"]] or 0), -x["nota"]))
    top = v[:quer]
    melhor = max(v, key=lambda x: (x["nota"], x["bruto"]))
    comp = [x for x in v if x["decisao"] == "comprar"]
    fem = quem != "ativos"
    if fs and not aviso:
        aviso = f"{len(v)} {'das' if fem else 'dos'} {len(base)} {quem}{onde} {'cumprem' if len(v) != 1 else 'cumpre'} o que pediste ({_junta(pedido)})."
    tx = (aviso + " ") if aviso else ""
    if p.get("longo"):
        tx = "Para anos, a nota da app não serve de guia: foi testada para compras de dias a semanas. O que te posso mostrar são negócios sólidos: com lucro, vendas a crescer, em subida e sem saltos grandes. " + tx + "Para o longo prazo, dividir por várias ou ter um fundo de muitas empresas costuma ser mais seguro do que escolher uma. "
    if ordem == "nota":
        tx += f"{'A melhor' if desc else 'A pior'}{'' if aviso else (' das ' + str(len(base)) + ' ' + quem + onde) if fem else ''} é {art(top[0]['sym'])}, com nota {top[0]['nota']}. "
    else:
        frase = {"ret": f"A que mais {'subiu' if desc else 'caiu'} {qd}", "atr": "A mais agitada" if desc else "A mais calma", "forca": "A mais forte", "cresce": "A que mais cresce em vendas", "lucro": "A que mais lucro teve no último trimestre", "preco": "A primeira", "margem": "A que fica com mais lucro por cada venda", "maximo": "A que está mais perto do máximo" if desc else "A que está mais longe do máximo", "pe": "A mais cara face ao lucro" if desc else "A mais barata face ao lucro", "divida": "A que tem mais dívida" if desc else "A que tem menos dívida", "previsao": "Aquela de que os analistas esperam mais", "tom": f"A que tem {'melhores' if desc else 'piores'} notícias"}[ordem]
        tx += f"{frase} é {art(top[0]['sym'])} ({_mostra(ordem, val[top[0]['sym']])}). " + (f"A que tem melhor nota é {art(melhor['sym'])}, com {melhor['nota']}. " if melhor is not top[0] else f"É também a que tem melhor nota: {melhor['nota']}. ")
    tx += (f"{'É' if len(comp) == 1 else 'São'} compra hoje: {_junta([x['nome'] for x in comp[:4]])}." if comp else "Nenhuma é compra hoje: falta sempre alguma condição." + (f" A mais perto é {art(melhor['sym'])}, e entra se {_baixa(melhor['gatilho']['texto'])}." if melhor["gatilho"] and melhor["decisao"] == "esperar" else ""))
    if any(q in ("pe", "divida", "previsao") for q in (ordem, *[f[0] for f in fs])):
        nv = sum(1 for x in base if V.de(x["sym"]))
        tx += f" Para isto só conto com as {nv} empresas de que já tenho estes dados, em {len(base)}." if nv < len(base) * 0.9 else ""
        tx += " Um P/E baixo pode ser barato ou pode ser sinal de problemas: vê sempre o porquê." if ordem == "pe" and not desc else " As previsões dos analistas costumam ser otimistas." if ordem == "previsao" else ""
    if ordem == "maximo" and not desc:
        tx += " Atenção: estar longe do máximo não quer dizer barata. Muitas caíram por boas razões."
    extra = [m for m in dict.fromkeys([ordem, *[f[0] for f in fs]]) if m in MEDIDA and m != "nota"][:4]
    if not extra:
        extra = ["ret", "atr"]
    cols = ["", "Nota", "Decisão", *[_cap(qd) if m == "ret" else MEDIDA[m] for m in extra]]
    pz = [f for f in fs if f[0] == "ret" and len(f) > 3 and f is not fr]
    cols += [_cap(f[4]) for f in pz] + (["Na Europa"] if any(f[0] == "europa" for f in fs) else [])
    filas = [{"sym": x["sym"], "c": [x["nome"], str(x["nota"]), PAL[x["decisao"]], *[_tom(_medir(x, m, dias)) if m in ("ret", "cresce", "maximo") else _mostra(m, _medir(x, m, dias)) for m in extra], *[_tom(ret(x["sym"], f[3])) for f in pz], *([c["europa"](x["sym"]) if c.get("europa") else "—"] if any(f[0] == "europa" for f in fs) else [])]} for x in top]
    gb = barras({"nota": "Nota", "ret": f"Quanto mexeram {qd}"}.get(ordem, MEDIDA[ordem]), [(x["nome"], val[x["sym"]] or 0, _mostra(ordem, val[x["sym"]]), x["sym"]) for x in top[:10]], fmt="nota" if ordem in ("nota", "forca", "pe") else "usd" if ordem in ("lucro", "preco") else "pct") if ordem != "tom" else None
    tit = _cap(f"{quem}{onde}") + (": " + _junta(pedido[:3]) if pedido else " com melhor nota" if ordem == "nota" and desc else "")
    return resposta(tit, tx, [gb, tabela(("A que passou" if len(v) == 1 else f"As {len(top)} primeiras" if len(v) > len(top) else f"As {len(top)} que passaram") if fem else f"Os {len(top)} primeiros", cols, filas, f"De {len(v)} que passaram." if len(v) > len(top) else "")], [x["sym"] for x in top[:4]], [f"Vale a pena comprar {melhor['nome']}?"] + ([f"{top[0]['nome']} ou {top[1]['nome']}?"] if len(top) > 1 else []))


# ---------------------------------------------------------------- porque mexeu
async def porque(p: dict, c: dict) -> dict:
    sym = p["syms"][0]
    x, nm, cr = _por().get(sym) or B.avaliar(sym), nome(sym), sym in D.CRIPTO
    dias = p.get("dias")
    if not dias:
        dias = 1 if x and abs(x["dia"] or 0) >= x["atr"] else 7
        p["quando"] = "no último dia" if dias == 1 else "numa semana"
    qd = p.get("quando") or "numa semana"
    r = ret(sym, dias)
    if r is None or not x:
        return resposta(nm, f"Não tenho história suficiente de {nm} para esse período.", [], [sym])
    ref = "BTC" if cr and sym != "BTC" else "SPY"
    rm, b = ret(ref, dias) or 0, beta(sym, ref) or 0
    par = [("A Bitcoin" if ref == "BTC" else "O mercado", max(-1.0, b * rm))]
    rs = None
    if not cr and x.get("setor"):
        g = [y["sym"] for y in _lista() if y.get("setor") == x["setor"] and y["sym"] != sym]
        if len(g) >= 4:
            v = [z for s in g if (z := ret(s, dias)) is not None]
            bs = [z for s in g[:25] if (z := beta(s, ref)) is not None]
            if v and bs:
                rs = median(v)
                par.append((f"O setor ({x['setor']})", rs - sum(bs) / len(bs) * rm))
    elif cr:
        v = [z for s in D.CRIPTO if s not in (sym, "BTC") and (z := ret(s, dias)) is not None]
        if v:
            rs = median(v)
    so = r - sum(k for _, k in par)
    par.append((f"Só {art(sym)}", so))
    nt = _nots(sym)
    lado = [e for e in nt["eventos"] if e["bom"] == (r > 0) and e["ha_horas"] <= max(dias, 2) * 24 + 48]
    outro = [e for e in nt["eventos"] if e["bom"] != (r > 0)]
    normal = abs(r) < x["atr"] * max(1, _sessoes(sym, dias)) ** 0.5
    pedido = N.n(p.get("texto", ""))
    baixo, alto = bool(re.search(N.DESCE, pedido)), bool(re.search(N.SOBE, pedido))
    tx = ""
    if baixo and not alto and r > 0.002 or alto and not baixo and r < -0.002:
        tx = f"Na verdade, {art(sym)} {'subiu' if r > 0 else 'caiu'} {pc(abs(r), sinal=False)} {qd}. "
    else:
        tx = f"{_cap(art(sym))} {'subiu' if r > 0 else 'caiu'} {pc(abs(r), sinal=False)} {qd}. "
    fora = sum(k for _, k in par[:-1])
    if normal:
        tx += "É um movimento normal para ela, dentro do que costuma mexer nesse tempo. "
    if fora * r > 0 and abs(fora) > abs(r) * 1.25:
        tx += f"{'A Bitcoin' if ref == 'BTC' else 'O mercado e o setor' if len(par) > 2 else 'O mercado'}{' sozinha' if ref == 'BTC' else ''} dava{'m' if len(par) > 2 else ''} para {'subir' if r > 0 else 'cair'} {pc(abs(fora), sinal=False)}: {art(sym)} {'subiu menos do que era de esperar' if r > 0 else 'até se aguentou melhor do que era de esperar'}. "
    elif abs(fora) > abs(so) and fora * r > 0:
        tx += f"A maior parte veio de fora: {'a Bitcoin' if ref == 'BTC' else 'o mercado e o setor' if len(par) > 2 else 'o mercado'} explica{'m' if len(par) > 2 else ''} {pc(fora)} disso. "
    elif so * r > 0:
        tx += f"Foi sobretudo por causa própria: descontando {'a Bitcoin' if ref == 'BTC' else 'o mercado e o setor' if len(par) > 2 else 'o mercado'}, {art(sym)} fez {pc(so)} sozinha. "
    if lado:
        tx += f"A notícia que mais bate certo: {art(sym)} {lado[0]['frase']}" + (f", dito por {lado[0]['fontes']} fontes." if lado[0]["fontes"] > 1 else f", segundo {_fonte(lado[0]['fonte'])}.") + " "
        j = L.ja_no_preco(sym, nt)
        tx += j if j and dias <= 7 else ""
    else:
        tx += "Não encontrei nenhuma notícia que explique o movimento, e prefiro dizer isso a inventar uma razão."
    if x["decisao"] != "comprar" and baixo and r < 0:
        tx += f" A queda não a torna uma boa compra: {_estado(x)}, com nota {x['nota']}."
    ini = _anterior(sym, dias)
    linhas_ = [(nm, sym), (nome(ref), ref)]
    return resposta(f"Porque {'subiu' if r > 0 else 'caiu'} {art(sym)}", tx, [barras("De onde veio o movimento", [*par, ("Total", r)], "Calculado com o que costuma mexer quando o mercado mexe. As partes somam o total.", total=True),
                    linhas(f"{nm} e {'Bitcoin' if ref == 'BTC' else 'o mercado'}", _base100([s for _, s in linhas_], max(dias, 45)), "Em percentagem, a começar no mesmo ponto.", fmt="pontos", desde=ini), jornal([_ev(e) for e in [*lado, *outro]], "O que se disse", "" if lado else "Nenhuma explica com clareza o movimento.")],
                    [sym], [f"O que costuma acontecer {art(sym, 'a')} depois de {'cair' if r < 0 else 'subir'} {max(3, round(abs(r) * 100))}% {'num dia' if dias <= 1 else qd}?", f"Vale a pena comprar {nm}?"])


# ---------------------------------------------------------------- e se…
def _episodios(causa: str, alvo: str, pct: float) -> tuple[int, list[tuple[str, float, float]]]:
    """As vezes em que a causa mexeu pelo menos `pct`, sem contar duas vezes a mesma, e o que o alvo fez nesses mesmos dias."""
    x, y = dict(D.FECHOS.get(causa) or []), dict(D.FECHOS.get(alvo) or [])
    ds = sorted(set(x) & set(y))
    for h in (5, 10, 21):
        out, i = [], h
        while i < len(ds):
            m = x[ds[i]] / x[ds[i - h]] - 1
            if m <= pct if pct < 0 else m >= pct:
                out.append((ds[i], m, y[ds[i]] / y[ds[i - h]] - 1))
                i += h
            else:
                i += 1
        if len(out) >= 4 or h == 21:
            return h, out
    return 21, []


async def cenario(p: dict, c: dict) -> dict:
    causa, pct = p["causa"], p.get("pct") or -0.1
    nc = art(causa)
    itens = (c.get("guarda") or {}).get("itens") or []
    meus = {i["sym"]: i for i in itens if i["sym"] in D.FECHOS}
    alvos = [s for s in p.get("alvos") or [] if s != causa]
    so_minhas = p.get("minhas") and not alvos
    if p.get("minhas"):
        alvos = list(dict.fromkeys([*alvos, *meus]))
    aviso = ""
    if p.get("todas"):
        alvos = [y["sym"] for y in (_grupo(True) if causa in D.CRIPTO and p.get("classe") != "stock" or p.get("classe") == "crypto" else [y for y in _lista() if y["tipo"] == "stock"][:120]) if y["sym"] != causa]
    if not alvos:
        if so_minhas:
            aviso = "Ainda não tens compras registadas, por isso mostro as que têm melhor nota. "
        alvos = [x["sym"] for x in ([y for y in _grupo(True) if y["sym"] != causa][:6] if causa in D.CRIPTO else [*[y for y in _lista() if y["tipo"] == "stock"][:5], *[y for y in _grupo(True)][:2]])]
    res = []
    for s in alvos[:120 if p.get("todas") else 12]:
        b = 1.0 if s == causa else beta(s, causa, 250, 5) or beta(s, causa)
        h, ep = _episodios(causa, s, pct)
        k = correl(s, causa) if s != causa else 1.0
        if b is None:
            continue
        est = max(-0.95, b * pct)
        med = median([e[2] for e in ep]) if len(ep) >= 4 else None
        res.append({"sym": s, "est": est if med is None else (est + med) / 2, "med": med, "n": len(ep), "h": h, "mesmo": sum((e[2] < 0) == (pct < 0) for e in ep), "pior": (min if pct < 0 else max)((e[2] for e in ep), default=None), "k": k or 0, "ep": ep})
    if causa in meus and p.get("minhas") and causa not in [r["sym"] for r in res]:
        res.append({"sym": causa, "est": pct, "med": pct, "n": 0, "h": 5, "mesmo": 0, "pior": None, "k": 1.0, "ep": []})
    if not res:
        return resposta("E se…", f"Não tenho dias suficientes em comum para calcular o efeito de {nc}.", [], [])
    res.sort(key=lambda r: r["est"], reverse=(pct > 0) if not p.get("todas") or p.get("desc") else pct < 0)
    n_todas, res = len(res), res[:10]
    v = "cair" if pct < 0 else "subir"
    r0 = res[0]
    nome0 = art(r0["sym"])
    if p.get("todas"):
        aviso = f"De {n_todas}, as que {'mais' if p.get('desc') else 'menos'} costumam {v} quando {nc} {'cai' if pct < 0 else 'sobe'} são {_junta([nome(r['sym']) for r in res[:3]])}. "
    tx = aviso + f"Se {nc} {v} {pc(abs(pct), 0, False)}, " + (f"{nome0} deve {'cair' if r0['est'] < 0 else 'subir'} perto de {pc(abs(r0['est']), 0, False)}. " if abs(r0["est"]) > 0.01 else f"{nome0} quase não deve mexer. ")
    if r0["n"] >= 3:
        tx += f"Nos dados que tenho, {nc} fez isso {r0['n']} vezes, e {'em todas' if r0['mesmo'] == r0['n'] else 'em ' + str(r0['mesmo']) + ' delas'} {nome0} foi atrás. "
    elif r0["n"]:
        tx += f"Isso só aconteceu {r0['n']} {'vez' if r0['n'] == 1 else 'vezes'} nos dados que tenho, por isso é uma estimativa fraca. "
    else:
        tx += "Um movimento desses não aconteceu nos dados que tenho: é uma conta feita a partir de movimentos mais pequenos, por isso vale menos. "
    if len(res) > 1 and not p.get("todas"):
        seg = max(res, key=lambda r: r["est"]) if pct < 0 else min(res, key=lambda r: r["est"])
        tx += f"A que menos sofre é {art(seg['sym'])} ({pc(seg['est'], 0)}). " if pct < 0 else f"A que menos aproveita é {art(seg['sym'])} ({pc(seg['est'], 0)}). "
    blocos = [barras(f"Efeito esperado se {nc} {v} {pc(abs(pct), 0, False)}", [(nome(r["sym"]), r["est"], None, r["sym"]) for r in res], "Mistura do que costuma mexer com o que aconteceu das outras vezes.")]
    if p.get("minhas") and meus:
        val = {s: (i["posto"] or 0) * (1 + (i["ganho_pct"] or 0) / 100) for s, i in meus.items()}
        tot, ef = sum(val.values()), sum(val[r["sym"]] * r["est"] for r in res if r["sym"] in val)
        if tot:
            tx += f"\n\nNo conjunto das tuas compras, a conta dá {pc(ef / tot)}, perto de {num(ef, 0)} €. " + ("A tua regra na cripto é não vender com prejuízo: conta que podes ter de esperar meses." if any(s in D.CRIPTO for s in val) and pct < 0 else "")
    if r0["n"] >= 3:
        blocos.append(tabela(f"As outras vezes: {nc} e {nome0}", ["Até", _cap(nc), _cap(nome0)], [{"c": [_d(e[0], True), _tom(e[1]), _tom(e[2])]} for e in r0["ep"][-10:][::-1]], f"Em cada {r0['h']} dias de mercado."))
    if len(res) > 1:
        blocos.append(tabela("Com que confiança", ["", "Efeito", "Das outras vezes foi atrás", "Parecença"], [{"sym": r["sym"], "c": [nome(r["sym"]), _tom(r["est"]), f"{r['mesmo']} de {r['n']}" if r["n"] else "sem casos", _parecenca(r["k"])]} for r in res]))
    blocos.append(linhas("No último ano", _base100([causa, *[r["sym"] for r in res[:3] if r["sym"] != causa]], 365), "Em percentagem, a começar no mesmo ponto.", fmt="pontos"))
    return resposta(_cap(f"se {nc} {v} {pc(abs(pct), 0, False)}"), tx, blocos, [r["sym"] for r in res[:4]], ["O que costuma acontecer à Bitcoin depois de cair 10% numa semana?", "Como estão as minhas compras?"] if causa == "BTC" else [f"Vale a pena comprar {nome(r0['sym'])}?"])


TEMA_PT = {("fed", "cut"): "a Reserva Federal cortar os juros", ("fed", "hike"): "a Reserva Federal subir os juros", ("inflation", "+"): "a inflação subir", ("inflation", "-"): "a inflação descer", ("geo", "-"): "a guerra piorar", ("geo", "peace"): "houver um cessar-fogo", ("trade", "deal"): "houver um acordo comercial",
           ("trade", "+"): "vierem novas tarifas", ("recessao", "-"): "houver uma recessão", ("ai", "-"): "o investimento em inteligência artificial desiludir", ("oil", "+"): "o petróleo subir", ("oil", "-"): "o petróleo cair", ("dollar", "+"): "o dólar ganhar força", ("dollar", "-"): "o dólar perder força"}
RECESSAO = (-1, -1, ("Utilities", "Beverages", "Food Products", "Health Care", "Pharmaceuticals", "Retail"), ("Automobiles", "Hotels, Restaurants & Leisure", "Banking", "Airlines", "Semiconductors", "Textiles, Apparel & Luxury Goods"),
            "Numa recessão as pessoas cortam primeiro nas viagens, nos carros e no luxo, e continuam a pagar luz, comida e medicamentos. As bolsas costumam cair antes de a recessão ser anunciada e recuperar antes de ela acabar.")


async def tema(p: dict, c: dict) -> dict:
    ch = (p["tema"], p.get("variante") or "=")
    ef = RECESSAO if ch[0] == "recessao" else M.EFEITOS.get(ch[0], {}).get(ch[1])
    if not ef:
        return await mercado(p, c)
    diz = TEMA_PT.get(ch, "isso acontecer")
    ac, cr, ganha, perde, depois = ef
    sp = lambda v: list(dict.fromkeys(B.setor_pt(x) for x in v))  # noqa: E731
    tx = f"Se {diz}, " + ("o mais provável é ser mau para as ações" if ac < 0 else "costuma ajudar as ações" if ac > 0 else "o efeito nas ações em geral é pequeno") + (" e para a cripto. " if ac < 0 and cr < 0 else " e a cripto. " if ac > 0 and cr > 0 else ", e a cripto costuma sofrer. " if cr < 0 else ", e a cripto costuma ganhar. " if cr > 0 else ". ") + depois
    agora = next((t for t in K.ESTADO.get("temas") or [] if t["id"] == ch[0]), None)
    if agora:
        tx += f" Neste momento, {agora['texto']}."
    G = [x for x in _lista() if x["setor_id"] in ganha and x["tipo"] == "stock"]
    R = [x for x in _lista() if x["setor_id"] in perde and x["tipo"] == "stock"]
    if p.get("setores"):
        s = p["setores"]
        lado = "ganhar" if any(x["setor"] in s for x in G) else "perder" if any(x["setor"] in s for x in R) else None
        g = [x for x in _lista() if x["setor"] in s][:6]
        tx = (f"O setor de {s[0]} costuma {lado} se {diz}. " if lado else f"O setor de {s[0]} não é dos mais tocados se {diz}. ") + depois + (f" A mais bem colocada é {g[0]['nome']}, com nota {g[0]['nota']}." if g else "")
        G = g if lado == "ganhar" else G
        R = g if lado == "perder" else R
    elif G:
        tx += f" Das que costumam ganhar, a melhor agora é {art(G[0]['sym'])}, com nota {G[0]['nota']}."
    blocos = [lados([_cap(x) for x in sp(ganha)] + (["Criptomoedas"] if cr > 0 else []), [_cap(x) for x in sp(perde)] + (["Criptomoedas"] if cr < 0 else []), "Quem costuma ganhar e perder")]
    tab = lambda t, v: tabela(t, ["", "Setor", "Nota", "Decisão", "Num mês"], [{"sym": x["sym"], "c": [x["nome"], x["setor"], str(x["nota"]), PAL[x["decisao"]], _tom(x["mes"])]} for x in v[:6]])  # noqa: E731
    itens = [i for i in (c.get("guarda") or {}).get("itens") or [] if i["sym"] in _por()]
    if p.get("minhas"):
        por = _por()
        fil = []
        for i in itens:
            x = por[i["sym"]]
            e = cr if x["tipo"] == "crypto" else 1 if x["setor_id"] in ganha else -1 if x["setor_id"] in perde else ac
            fil.append({"sym": i["sym"], "c": [i["nome"], {"v": "deve ajudar" if e > 0 else "deve pesar" if e < 0 else "pouco efeito", "tom": e}, _tom((i["ganho_pct"] or 0) / 100)]})
        tx += "\n\n" + (f"Nas tuas compras, {sum(f['c'][1]['tom'] < 0 for f in fil)} de {len(fil)} deviam sofrer com isso." if fil else "Ainda não tens compras registadas, por isso não consigo dizer o efeito nas tuas.")
        blocos.append(tabela("As tuas compras", ["", "Efeito", "Ganho até agora"], fil))
    blocos += [tab("Podem ganhar", G), tab("Podem perder", R)]
    if agora:
        blocos.append(jornal([{**x, "bom": None} for x in agora["noticias"]], f"O que se diz sobre {agora['tema'].lower()}"))
    return resposta(_cap(f"se {diz}"), tx + " Isto é o que costuma acontecer, não uma certeza.", blocos, [x["sym"] for x in G[:3]], [f"Vale a pena comprar {G[0]['nome']}?"] if G else ["Como está o mercado?"])


# ---------------------------------------------------------------- o que costuma acontecer
async def padrao(p: dict, c: dict) -> dict:
    sym = p["syms"][0]
    nm, k = nome(sym), await _longa(sym)
    v, cr = [x[1] for x in k], sym in D.CRIPTO
    dias = p.get("dias") or 7
    if dias > 95:  # "nos últimos 2 anos" fala da história, não do tamanho do movimento
        ini = (date.today() - timedelta(days=dias)).isoformat()
        k = [x for x in k if x[0] >= ini]
        v, dias = [x[1] for x in k], 7
    j = _sessoes(sym, dias)
    pct = p.get("pct")
    if pct is None and p.get("agora") and (z := ret(sym, dias)):  # "e o que costuma acontecer a seguir?": um movimento como o de agora
        z = max(0.03, round(abs(z), 2)) * (1 if z > 0 else -1)
        pct = z
    if pct is None:
        s = sorted(v[i] / v[i - j] - 1 for i in range(j, len(v)))
        q = s[len(s) // 20 if p.get("baixo", True) else -len(s) // 20] if s else -0.1
        pct = round(q * 100) / 100 or (-0.05 if p.get("baixo", True) else 0.05)
    qd = {1: "num dia", 7: "numa semana", 30: "num mês"}.get(dias) or f"em {dias} dias"
    if len(v) < 120:
        return resposta(nm, f"Não tenho história suficiente de {nm} para procurar padrões.", [], [sym])
    ev, i = [], j
    while i < len(v):
        m = v[i] / v[i - j] - 1
        if m <= pct if pct < 0 else m >= pct:
            ev.append(i)
            i += max(j, 5)
        else:
            i += 1
    H = [("Uma semana depois", _sessoes(sym, 7)), ("Um mês depois", _sessoes(sym, 30)), ("Três meses depois", _sessoes(sym, 91))]
    verbo = "cair" if pct < 0 else "subir"
    anos = (date.fromisoformat(k[-1][0]) - date.fromisoformat(k[0][0])).days / 365
    if len(ev) < 1:
        return resposta(f"{nm} e quedas de {pc(abs(pct), 0, False)}" if pct < 0 else f"{nm} e subidas de {pc(pct, 0, False)}", f"Nunca aconteceu nos {num(anos, 1)} anos de preços que tenho: {nm} não voltou a {verbo} {pc(abs(pct), 0, False)} {qd}. Experimenta com uma percentagem mais pequena.", [_grafico(sym, 720)], [sym])
    fil, dados = [], {}
    for t, h in H:
        d = [v[i + h] / v[i] - 1 for i in ev if i + h < len(v)]
        b = [v[i + h] / v[i] - 1 for i in range(0, len(v) - h)]
        if d and b:
            dados[t] = (sum(x > 0 for x in d) / len(d), median(d), sum(x > 0 for x in b) / len(b), len(d), median(b))
            fil.append({"c": [t, f"{round(dados[t][0] * 100)} em 100", _tom(median(d)), {"v": pc(min(d)), "tom": -1 if min(d) < 0 else 1}, f"{round(dados[t][2] * 100)} em 100"]})
    m = dados.get("Um mês depois") or next(iter(dados.values()), None)
    vz = f"{len(ev)} {'vez' if len(ev) == 1 else 'vezes'}"
    tx = f"Em {num(anos, 0 if anos >= 2.5 or abs(anos - round(anos)) < 0.05 else 1)} anos, {art(sym)} {'caiu' if pct < 0 else 'subiu'} {pc(abs(pct), 0, False)} ou mais {qd} {vz}. "
    if m:
        dif = m[0] - m[2]
        tx += f"Um mês depois estava mais alta em {round(m[0] * m[3])} de {m[3]}, com {pc(m[1])} no caso do meio. "
        tx += ("Num mês qualquer isso acontece " + f"{round(m[2] * 100)} vezes em 100, " + (("por isso a queda deu uma pequena vantagem a quem comprou. " if pct < 0 else "por isso a subida costumou continuar. ") if dif > 0.08 else ("por isso comprar a queda não ajudou. " if pct < 0 else "por isso a força costumou acabar. ") if dif < -0.08 else "por isso o sinal não diz quase nada. "))
    if len(ev) < 10:
        tx += "São poucas vezes: serve de indicação, não de prova."
    tx += _curta(sym, k)
    k2 = k if len(ev) <= 40 else k[max(0, ev[-40] - 40):]
    prox = [(_d(k[i][0], True), v[min(len(v) - 1, i + H[1][1])] / v[i] - 1) for i in ev if i + H[1][1] < len(v)][-14:]
    return resposta(f"{nm} depois de {verbo} {pc(abs(pct), 0, False)} {qd}", tx, [barras("O mês a seguir a cada vez", prox, "Cada barra é uma dessas vezes."), tabela("O que aconteceu depois", ["", "Subiu", "Caso do meio", "Pior caso", "Num dia qualquer"], fil, "“Num dia qualquer” é a comparação: com que frequência sobe sem sinal nenhum."), linhas("Onde aconteceu" if len(ev) <= 40 else "As últimas 40 vezes", [("Preço", k2)], fmt="usd", pontos=[[k[i][0], v[i]] for i in ev[-40:]], log=max(x[1] for x in k2) / min(x[1] for x in k2) > 6)],
                    [sym], [f"Vale a pena comprar {nm}?", f"Quanto pode {verbo} {art(sym)} num mês?"])


async def chega(p: dict, c: dict) -> dict:
    sym = p["syms"][0]
    nm, k = nome(sym), await _longa(sym)
    v, agora = [x[1] for x in k], D.preco(sym)
    dias = p.get("dias") or (90 if p.get("preco") or p.get("maximo") else 30)
    if len(v) < 260 or not agora:
        return resposta(nm, f"Não tenho história suficiente de {nm} para isto.", [], [sym])
    topo = max(v)
    if sym in D.CRIPTO and len(k) > 2000:  # nos primeiros anos a cripto era minúscula e saltava muito mais: contam os últimos cinco
        k = k[-1826:]
        v = [x[1] for x in k]
    meu = next((i for i in (c.get("guarda") or {}).get("itens") or [] if i["sym"] == sym), None) if p.get("meu") else None
    if p.get("meu") and not meu:
        return resposta(nm, f"Não tenho {art(sym)} registada nas tuas compras, por isso não sei a que preço entraste. Regista-a na Carteira, ou diz-me o preço.", [_grafico(sym)], [sym], ["Como estão as minhas compras?"])
    alvo = meu["entrada"] * (1 + B.CUSTO[D.tipo(sym)] / 100) if meu else topo if p.get("maximo") else p.get("preco") or (agora * (1 + p["pct"]) if p.get("pct") else None)
    h = min(_sessoes(sym, dias), len(v) // 4)
    m = 50 if sym in D.CRIPTO else 200
    med, s = [None] * len(v), 0.0
    for i, x in enumerate(v):
        s += x - (v[i - m] if i >= m else 0)
        if i >= m - 1:
            med[i] = s / m
    acima = agora > (med[-1] or agora)
    todos = [i for i in range(m, len(v) - h)]
    igual = [i for i in todos if (v[i] > med[i]) == acima]
    usa = igual if len(igual) > 120 else todos
    fim = sorted(v[i + h] / v[i] - 1 for i in usa)
    q = lambda f: fim[min(len(fim) - 1, int(f * len(fim)))]  # noqa: E731
    estado = "acima" if acima else "abaixo"
    quando = {1: "num dia", 7: "numa semana", 30: "num mês", 90: "em três meses", 365: "num ano"}.get(dias) or (f"em {round(dias / 30)} meses" if dias >= 45 else f"em {dias} dias")
    passo = max(1, h // 24)
    banda, meio = [], []
    hoje = date.fromisoformat(D.FECHOS[sym][-1][0])
    for t in [*range(0, h, passo), h]:
        r = sorted(v[i + t] / v[i] for i in usa)
        d = (hoje + timedelta(days=round(t / SESS[D.tipo(sym)]))).isoformat()
        banda.append([d, agora * r[int(0.1 * len(r))], agora * r[min(len(r) - 1, int(0.9 * len(r)))]])
        meio.append([d, agora * r[len(r) // 2]])
    pas = [x for x in D.FECHOS[sym] if x[0] >= (hoje - timedelta(days=max(60, dias))).isoformat()]
    x = _por().get(sym) or (B.avaliar(sym) if sym not in N.NOME_MOTOR else None)
    lq = linhas(f"Onde {nm} pode andar", [("Preço", pas), ("Caso do meio", meio)], f"A faixa mostra onde acabou em 8 de cada 10 períodos parecidos. {_cap(art(sym))} está {estado} da média de {m} dias, e só contei períodos em que também estava, em {_anos(k)}.", fmt="usd", banda=banda, marcas=[{"v": alvo, "nome": "O preço que perguntas"}] if alvo and 0.2 < alvo / agora < 4 else [])
    if alvo:
        f = alvo / agora - 1
        if abs(f) < 0.002:
            tx = f"{nm} já está nesse preço: {_usd(agora)}."
            return resposta(f"{nm} e os {num(alvo, 0)}", tx, [lq], [sym])
        if meu and f < 0:
            return resposta(f"Recuperar {art(sym)}", f"Já estás a ganhar: entraste a {num(meu['entrada'])} e está a {_usd(agora)}.", [lq], [sym], [f"Devo vender {nm}?"])
        toca = [next((t for t in range(1, h + 1) if (v[i + t] >= v[i] * (1 + f) if f > 0 else v[i + t] <= v[i] * (1 + f))), None) for i in usa]
        ok = [t for t in toca if t]
        fr = len(ok) / len(toca)
        tx = f"{_cap(art(sym))} tem de {'subir' if f > 0 else 'cair'} {pc(abs(f), 0 if abs(f) >= 0.1 else 1, False)} para chegar a {_usd(alvo)}. " + ("É o fecho mais alto que tenho registado. " if p.get("maximo") and not meu else "É o preço a que entraste, com os custos. " if meu else "")
        tx += (f"{_cap(quando)}, um movimento desse tamanho aconteceu em {round(fr * 100)} de cada 100 períodos parecidos do passado" + (f", em geral ao fim de {round(median(ok) / SESS[D.tipo(sym)])} dias. " if ok and fr > 0.05 else ". ") if fr >= 0.005 else f"{_cap(quando)}, isso nunca aconteceu nos períodos parecidos que tenho. ")
        tx += "Isto conta o que já aconteceu, não adivinha o que vem." + (f" Hoje {_estado(x)}, com nota {x['nota']}." if x else "")
        fat = []
        for d2 in (30, 90, 180, 365):
            h2 = _sessoes(sym, d2)
            z = [i for i in usa if i + h2 < len(v)]
            if len(z) > 150:
                g = sum((max(v[i + 1:i + h2 + 1]) >= v[i] * (1 + f)) if f > 0 else (min(v[i + 1:i + h2 + 1]) <= v[i] * (1 + f)) for i in z[::3]) / len(z[::3])
                fat.append(({30: "Num mês", 90: "Em 3 meses", 180: "Em 6 meses", 365: "Num ano"}[d2], g * 100, f"{round(g * 100)} em 100"))
        return resposta(f"{nm} chega a {num(alvo, 0 if alvo >= 1000 else None)}?", tx, [barras("Quantas vezes chegou lá, em cada 100", fat, "Nos períodos do passado com a mesma tendência.", fmt="nota") if fat else None, lq], [sym], [f"Vale a pena comprar {nm}?", f"O que pode correr mal com {art(sym)}?"])
    sobe = sum(z > 0 for z in fim) / len(fim)
    ped = N.n(p.get("texto", ""))
    mau = bool(re.search(N.DESCE, ped)) and not re.search(N.SOBE, ped)
    tx = f"Ninguém sabe, e quem disser que sabe está a adivinhar. O que consigo medir: {quando}, quando {art(sym)} estava {estado} da média como agora, subiu em {round(sobe * 100)} de cada 100 vezes. O caso do meio foi {pc(q(0.5))}. Em 8 de cada 10 vezes acabou entre {pc(q(0.1), 0)} e {pc(q(0.9), 0)}, ou seja, entre {num(agora * (1 + q(0.1)))} e {_usd(agora * (1 + q(0.9)))}."
    if mau:
        tx = f"Num caso mau, {pc(abs(q(0.1)), 0, False)} ou mais: foi o que aconteceu em 1 de cada 10 vezes, {quando}, quando {art(sym)} estava {estado} da média como agora. Daria {_usd(agora * (1 + q(0.1)))}. O pior de todos foi {pc(fim[0], 0)}. No caso do meio fez {pc(q(0.5))}, e subiu em {round(sobe * 100)} de cada 100. Ninguém sabe qual vai ser desta vez."
    tx += _curta(sym, k)
    if x:
        tx += f" A minha leitura de hoje: {_estado(x)}, com nota {x['nota']}." + (f" Muda se {x['gatilho']['texto']}." if x["decisao"] != "comprar" and x["gatilho"] else "")
    return resposta(f"Onde pode ir {art(sym)}", tx, [lq, numeros([("Num caso mau", pc(q(0.1), 0), "1 em cada 10 foi pior", "neg"), ("No caso do meio", pc(q(0.5))), ("Num caso bom", pc(q(0.9), 0), "1 em cada 10 foi melhor", "pos"), ("Subiu", f"{round(sobe * 100)} em 100", quando)], "O que aconteceu em períodos parecidos")], [sym], [f"Porque é que {art(sym)} mexeu esta semana?", f"O que pode correr mal com {art(sym)}?"])


async def hipotese(p: dict, c: dict) -> dict:
    sym, eur, dias = p["syms"][0], p.get("euros"), p.get("dias") or 365
    nm = nome(sym)
    k = D.FECHOS[sym] if dias <= 400 else await _longa(sym)
    ini = (date.today() - timedelta(days=dias)).isoformat()
    r = [x for x in k if x[0] >= ini]
    if len(r) < 3:
        return resposta(nm, f"Não tenho preços de {nm} desse período.", [], [sym])
    fx = dict(D.FECHOS.get("EURUSD=X") or [])
    if dias > 700:
        try:
            fx = {**dict(await D.longo("EURUSD=X") or []), **fx}
        except Exception:  # noqa: BLE001
            pass
    dfx = sorted(fx)

    def cambio(d: str) -> float:
        import bisect
        i = bisect.bisect_right(dfx, d) - 1
        return fx[dfx[max(0, i)]] if dfx else 1.0
    curto = r[0][0] > (date.fromisoformat(ini) + timedelta(days=12)).isoformat()
    cu = B.CUSTO[D.tipo(sym)] / 200
    V, quando = eur or 100.0, f"em {_d(r[0][0], True)}"
    if p.get("mensal") or p.get("semanal"):
        cada = "semana" if p.get("semanal") else "mês"
        q, posto, vale, inv, mes = 0.0, 0.0, [], [], None
        for d, x in r:
            z = date.fromisoformat(d).isocalendar()[:2] if p.get("semanal") else d[:7]
            if z != mes:
                mes = z
                q += V * (1 - cu) * cambio(d) / x
                posto += V
            vale.append([d, q * x / cambio(d)])
            inv.append([d, posto])
        f = vale[-1][1] * (1 - cu)
        de_uma = posto * (1 - cu) * cambio(r[0][0]) / r[0][1] * r[-1][1] / cambio(r[-1][0]) * (1 - cu)
        g = f / posto - 1
        tx = (f"Com {num(V, 0)} € por {cada} desde {_d(r[0][0], True)} tinhas posto {num(posto, 0)} € e tinhas agora {num(f, 0)} € ({pc(g)}). " if eur else f"Comprar um pouco por {cada} desde {_d(r[0][0], True)} dava {pc(g)} sobre o que puseste. ")
        tx += f"Se tivesses posto tudo de uma vez no início, " + (f"tinhas {num(de_uma, 0)} €" if eur else f"o resultado era {pc(de_uma / posto - 1)}") + (". Neste período compensou ir aos poucos." if f > de_uma else ". Neste período compensava ter entrado logo.")
        bl = [linhas("O que tinhas ao longo do tempo" + (", em euros" if eur else ""), [("Valor", vale), ("Dinheiro posto", inv)], "Já com os custos e o câmbio do dólar.", fmt="eur")]
    else:
        q = V * (1 - cu) * cambio(r[0][0]) / r[0][1]
        vale = [[d, q * x / cambio(d)] for d, x in r]
        f = vale[-1][1] * (1 - cu)
        g = f / V - 1
        mi = min(vale, key=lambda z: z[1])
        spy = [x for x in (D.FECHOS["SPY"] if dias <= 700 else await _longa("SPY")) if x[0] >= r[0][0]] if D.FECHOS.get("SPY") and sym != "SPY" else []
        ms = [[d, V * (1 - cu) * cambio(r[0][0]) / spy[0][1] * x / cambio(d)] for d, x in spy] if len(spy) > 2 else []
        tx = (f"{num(V, 0)} € postos {art(sym, 'em')} {quando} valiam agora {num(f, 0)} €: {pc(g)}, já com custos e câmbio. " if eur else f"Quem comprou {art(sym)} {quando} tem agora {pc(g)}, já com custos e câmbio. ")
        if ms:
            gm = ms[-1][1] * (1 - cu) / V - 1
            tx += f"A bolsa americana no mesmo tempo fez {pc(gm)}, " + ("por isso valeu a pena escolher. " if g > gm + 0.02 else "por isso não compensou o risco extra. " if g < gm - 0.02 else "quase o mesmo. ")
        if mi[1] < V * 0.95:
            tx += f"Pelo caminho chegaste a estar com {pc(mi[1] / V - 1)}, em {_d(mi[0], True)}: tinhas aguentado?"
        bl = [linhas("O que tinhas ao longo do tempo" + (", em euros" if eur else ""), [(nm, vale), *([("Bolsa americana", ms)] if ms else [])], "Já com os custos e o câmbio do dólar." + ("" if eur else " Cada 100 no início."), fmt="eur" if eur else "num")]
    if curto:
        tx = f"Só tenho preços de {nm} desde {_d(r[0][0], True)}. " + tx
    return resposta(f"E se tivesses comprado {nm}", tx + " O passado não diz o que vem a seguir.", bl, [sym], [f"Vale a pena comprar {nm} agora?", f"O que pode correr mal com {art(sym)}?"])


async def epoca(p: dict, c: dict) -> dict:
    sym = p["syms"][0]
    nm, k = nome(sym), await _longa(sym)
    t = N.n(p.get("texto", ""))
    if "dia da semana" in t:
        g: dict[int, list] = {}
        for (a, x), (b, y) in zip(k, k[1:]):
            g.setdefault(date.fromisoformat(b).weekday(), []).append(y / x - 1)
        nd = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
        it = [(nd[d], sum(v) / len(v), pc(sum(v) / len(v), 2)) for d, v in sorted(g.items()) if len(v) > 30]
        if len(it) < 3:
            return resposta(nm, f"Não tenho história suficiente de {nm} para isto.", [], [sym])
        b = max(it, key=lambda z: z[1])
        return resposta(f"{nm} por dia da semana", f"Em média, o dia que correu melhor {art(sym, 'a')} foi {b[0].lower()} ({b[2]}). Mas a diferença entre os dias é tão pequena que os custos de comprar e vender a comem. Não escolhas por aqui.", [barras("Média de cada dia da semana", it, f"Desde {_d(k[0][0], True)}.")], [sym], [f"Vale a pena comprar {nm}?"])
    fim: dict[str, float] = {}
    for d, x in k:
        fim[d[:7]] = x
    ch = sorted(fim)
    g = {}
    for a, b in zip(ch, ch[1:]):
        if b != date.today().isoformat()[:7]:
            g.setdefault(int(b[5:]), []).append(fim[b] / fim[a] - 1)
    if len(ch) < 25:
        return resposta(nm, f"Só tenho {len(ch)} meses de preços de {nm}: não chega para falar de meses bons e maus.", [], [sym])
    it = [(MESES[m - 1][:3].capitalize(), median(g[m]), pc(median(g[m]))) for m in range(1, 13) if g.get(m)]
    me, pi = max(g, key=lambda m: median(g[m])), min(g, key=lambda m: median(g[m]))
    hj = date.today().month % 12 + 1
    na = max(len(v) for v in g.values())
    tx = f"O mês que costumou correr melhor {art(sym, 'a')} foi {MESES[me - 1]} ({pc(median(g[me]))} no ano do meio, positivo em {sum(x > 0 for x in g[me])} de {len(g[me])}), e o pior foi {MESES[pi - 1]} ({pc(median(g[pi]))}). "
    ped = 12 if re.search(r"natal|fim do ano", t) else next((i + 1 for i, x in enumerate(N.MESES) if re.search(rf"\b{x}\b", t)), None)
    if ped and g.get(ped):
        tx = f"{_cap(MESES[ped - 1])} foi positivo em {sum(x > 0 for x in g[ped])} de {len(g[ped])} anos {art(sym, 'em')}, com {pc(median(g[ped]))} no ano do meio. " + tx
    if g.get(hj) and hj != ped:
        tx += f"O próximo, {MESES[hj - 1]}, foi positivo em {sum(x > 0 for x in g[hj])} de {len(g[hj])}. "
    return resposta(f"Meses bons e maus de {nm}", tx + f"São só {na} anos: com tão poucos casos, a maior parte disto é acaso. Eu não comprava nem deixava de comprar por causa do mês.",
                    [barras("O ano do meio, mês a mês", it, f"Desde {k[0][0][:4]}."), tabela("Quantas vezes foi positivo", ["Mês", "Positivo", "Melhor", "Pior"], [{"c": [_cap(MESES[m - 1]), f"{sum(x > 0 for x in g[m])} de {len(g[m])}", _tom(max(g[m])), _tom(min(g[m]))]} for m in range(1, 13) if g.get(m)])], [sym], [f"Vale a pena comprar {nm}?"])


# ---------------------------------------------------------------- as tuas compras
async def carteira(p: dict, c: dict) -> dict:
    it = (c.get("guarda") or {}).get("itens") or []
    if not it:
        return resposta("As tuas compras", "Ainda não registaste compras. Quando comprares, carrega em “Já comprei” na análise e eu passo a vigiar por ti.", [], [], ["O que compro hoje?"])
    if re.search(r"risc|perigo|protegid|segur", N.n(p.get("texto", ""))):
        cr = any(i["sym"] in D.CRIPTO for i in it)
        a = await carteira({**p, "texto": ""}, c)
        b = await cenario({"causa": "BTC" if cr else "SPY", "pct": -0.1, "minhas": True, "alvos": []}, c)
        return {**a, "titulo": "Os riscos das tuas compras", "texto": a["texto"] + "\n\n" + b["texto"].replace("\n\n", " "), "blocos": [b["blocos"][0], *a["blocos"], *b["blocos"][1:]]}
    por = _por()
    val = {i["id"]: (i["posto"] or 0) * (1 + (i["ganho_pct"] or 0) / 100) for i in it}
    tot, posto = sum(val.values()), sum(i["posto"] or 0 for i in it)
    agir = [i for i in it if i["tom"] in ("neg", "pos")]
    olho = [i for i in it if i["tom"] == "watch"]
    g = tot / posto - 1 if posto else 0
    tx = f"Tens {len(it)} {'compra' if len(it) == 1 else 'compras'}, no conjunto com {pc(g)}. "
    tx += " ".join(f"{i['nome']}: {i['acao'].lower()}. {i['texto']}" for i in agir[:3]) + " " if agir else "Não há nada para vender agora. "
    if olho:
        tx += f"A precisar de atenção: {_junta([i['nome'] for i in olho[:3]])}. "
        tx += olho[0]["texto"] + " " if not agir else ""
    if len(it) > 1:
        o = sorted(it, key=lambda i: i["ganho_pct"] or 0)
        tx += f"A que está melhor é {o[-1]['nome']} ({pc((o[-1]['ganho_pct'] or 0) / 100)}) e a pior é {o[0]['nome']} ({pc((o[0]['ganho_pct'] or 0) / 100)}). "
    mx = max(it, key=lambda i: val[i["id"]])
    peso = val[mx["id"]] / tot if tot else 0
    if len(it) > 1 and peso > 0.4:
        tx += f"\n\nRepara: {pc(peso, 0, False)} está só em {mx['nome']}. Se essa correr mal, leva o resto atrás."
    syms = [s for s in dict.fromkeys(i["sym"] for i in it) if s in D.FECHOS]
    ks = [z for a, s in enumerate(syms) for q in syms[a + 1:] if (z := correl(s, q)) is not None]
    if len(syms) > 2 and ks and sum(ks) / len(ks) > 0.6:
        tx += " E as tuas compras mexem quase todas ao mesmo tempo, por isso estás menos protegido do que parece."
    fil = [{"sym": i["sym"], "c": [i["nome"], _tom((i["ganho_pct"] or 0) / 100), i["acao"], str(i["nota"]) if i.get("nota") is not None else "—", num(i["alvo"]) if i.get("alvo") else "—"]} for i in it]
    ini = min((i["desde"][:10] for i in it if i.get("desde")), default=None)
    return resposta("As tuas compras", tx, [tabela("O que fazer com cada uma", ["", "Ganho", "O que fazer", "Nota agora", "Vender a"], fil), barras("Quanto pesa cada uma", [(i["nome"], val[i["id"]] / tot * 100 if tot else 0, pc(val[i["id"]] / tot, 0, False) if tot else "—", i["sym"]) for i in sorted(it, key=lambda i: -val[i["id"]])], fmt="nota") if len(it) > 1 else None,
                    linhas("No último ano" if not ini else "Como têm andado", _base100(syms[:5], 365 if not ini else max(45, (date.today() - date.fromisoformat(ini)).days + 10)), "Em percentagem, a começar no mesmo ponto.", fmt="pontos") if syms else None], syms[:4],
                    ["Se a Bitcoin cair 10%, o que acontece às minhas compras?" if any(s in D.CRIPTO for s in syms) else "Se a bolsa americana cair 10%, o que acontece às minhas compras?", f"Devo vender {(agir or olho or [mx])[0]['nome']}?"] if por else [])


# ---------------------------------------------------------------- o mercado
async def mercado(p: dict, c: dict) -> dict:
    e, cl = K.ESTADO, K.ESTADO["clima"]
    causa = p.get("causa")
    if causa in M_TEMA and D.FECHOS.get(causa):
        nm = N.NOME_MOTOR[causa]
        r7, r30 = ret(causa, 7), ret(causa, 30)
        id_ = M_TEMA[causa]
        va = "+" if (r30 or 0) > 0 else "-"
        t = next((x for x in e["temas"] if x["id"] == id_), None)
        ef = M.EFEITOS.get(id_, {}).get(va)
        tx = f"{_cap(nm)} fez {pc(r7)} numa semana e {pc(r30)} num mês. " + (f"O que se diz: {t['texto']}. " if t else "Não encontrei nas notícias uma razão clara. ") + (ef[4] if ef else "")
        G = [x for x in _lista() if ef and x["setor_id"] in ef[2] and x["tipo"] == "stock"][:6]
        R = [x for x in _lista() if ef and x["setor_id"] in ef[3] and x["tipo"] == "stock"][:6]
        if G:
            tx += f" Das empresas que costumam ganhar com isto, a melhor agora é {art(G[0]['sym'])}, com nota {G[0]['nota']}."
        tb = lambda n_, v: tabela(n_, ["", "Setor", "Nota", "Decisão", "Num mês"], [{"sym": x["sym"], "c": [x["nome"], x["setor"], str(x["nota"]), PAL[x["decisao"]], _tom(x["mes"])]} for x in v])  # noqa: E731
        return resposta(_cap(nm), tx, [linhas(f"{_cap(nm)} no último ano", [(_cap(nm.split(' ', 1)[1]), [x for x in D.FECHOS[causa] if x[0] >= (date.today() - timedelta(days=365)).isoformat()])], fmt="num"), tb("Costumam ganhar", G), tb("Costumam perder", R), jornal([{**x, "bom": None} for x in t["noticias"]], "Notícias") if t else None], [x["sym"] for x in G[:3]],
                        [f"Vale a pena comprar {G[0]['nome']}?"] if G else [])
    so = p.get("classe")
    dias, qd = p.get("dias") or 7, p.get("quando") or "numa semana"
    ms = [m for m in cl["motores"] if not so or m["cripto" if so == "crypto" else "acoes"]] or cl["motores"]
    tx = ""
    if p.get("porque"):
        ref = "BTC" if so == "crypto" else "SPY"
        r = ret(ref, dias)
        ped = N.n(p.get("texto", ""))
        quer = -1 if re.search(N.DESCE, ped) and not re.search(N.SOBE, ped) else 1 if re.search(N.SOBE, ped) else 0
        antes = ""
        if r is not None and quer and not p.get("dias") and r * quer < 0:  # nesta semana foi ao contrário: procura o prazo a que ele se refere
            z = next(((d, t) for d, t in ((1, "no último dia"), (30, "num mês"), (91, "em três meses"), (365, "num ano")) if (ret(ref, d) or 0) * quer > 0.003), None)
            if z:
                antes = f" Mas numa semana fez {pc(r)}."
                dias, qd = z
                r = ret(ref, dias)
            else:
                antes = " É o contrário do que perguntaste."
        if r is not None:
            tx = f"{'A Bitcoin' if ref == 'BTC' else 'A bolsa americana'} {'subiu' if r > 0 else 'caiu'} {pc(abs(r), sinal=False)} {qd}.{antes} "
        ch = "cripto" if so == "crypto" else "acoes"
        lado = [m for m in ms if m[ch] and (m[ch] > 0) == ((r or 0) > 0)][:3]
        tx += ("O que está a empurrar nesse sentido: " + " ".join(m["texto"] for m in lado) if lado else "Não vejo um motor claro a explicar o movimento.") + " "
        tm = [t for t in e["temas"] if t[ch] and (t[ch] > 0) == ((r or 0) > 0)][:2]
        if tm:
            tx += "Nas notícias: " + "; ".join(t["texto"] for t in tm) + "."
    else:
        tx = cl["frase"] + " " + " ".join(m["texto"] for m in ms[:4])
        if e["temas"]:
            tx += "\n\nDo que mais se fala: " + "; ".join(t["texto"] for t in e["temas"][:3]) + "."
    ag = [x for x in e["agenda"] if x["peso"] >= 2][:4]
    if ag:
        tx += "\n\nA seguir na agenda: " + "; ".join(f"{x['o_que']} ({_d(x['quando'])})" for x in ag[:3]) + "."
    st: dict[str, list] = {}
    for x in _lista():
        if x["tipo"] == "stock" and x["setor"] and (v := ret(x["sym"], dias)) is not None:
            st.setdefault(x["setor"], []).append(v)
    sv = sorted(((_cap(k), sum(v) / len(v)) for k, v in st.items() if len(v) >= 4), key=lambda z: -z[1])
    sv = sv if len(sv) <= 12 else [*sv[:6], *sv[-6:]]
    cv = sorted(((x["nome"], v, None, x["sym"]) for x in _grupo(True) if (v := ret(x["sym"], dias)) is not None), key=lambda z: -z[1])
    refs = [s for s in (["BTC", "ETH"] if so == "crypto" else ["SPY", "^STOXX50E"] if so else ["SPY", "^STOXX50E", "BTC"]) if D.FECHOS.get(s)]
    return resposta("A cripto agora" if so == "crypto" else "O mercado agora", tx, [numeros([("Ações", f"{cl['acoes']['nota']} em 100", f"vento {cl['acoes']['vento']}"), ("Cripto", f"{cl['cripto']['nota']} em 100", f"vento {cl['cripto']['vento']}"), *([("Medo na bolsa", num(cl["vix"], 0), "calmo até 20")] if cl.get("vix") else [])]),
                    linhas("No último ano", _base100(refs, 365), "Em percentagem, a começar no mesmo ponto.", fmt="pontos") if refs else None, barras(f"As moedas, {qd}", cv[:12]) if so == "crypto" else barras(f"Os setores, {qd}", sv, "Os melhores e os piores."),
                    {"tipo": "condicoes", "t": "O que está a mexer com o mercado", "itens": [{"nome": m["nome"], "ok": None if not (m["acoes"] or m["cripto"]) else (m["cripto"] if so == "crypto" else m["acoes"] or m["cripto"]) > 0, "txt": f"{_cap(m['valor'])}, {m['mov']}. {m['texto']}"} for m in ms]},
                    jornal(sb[1], f"O que se diz sobre {sb[0]}") if (sb := _sobre(p)) else jornal([{**n, "bom": None} for t in e["temas"][:3] for n in t["noticias"][:2]], "Do que se fala")], [], ["O que compro hoje?", "O que está marcado para os próximos dias?"])


M_TEMA = {"CL=F": "oil", "DX-Y.NYB": "dollar", "GC=F": "geo", "HG=F": "china", "^STOXX50E": "ecb"}


def _sobre(p: dict) -> tuple[str, list[dict]] | None:
    """As notícias dos últimos três dias sobre o assunto de que ele fala, as mais recentes de fontes diferentes."""
    a = N.assunto(p.get("texto", ""))
    if not a:
        return None
    vistos, v = set(), []
    for x in sorted(Q.recentes(72), key=lambda x: -credibility(x.publisher)):
        if re.search(a[1], x.title, re.I) and (x.publisher or "") not in vistos:
            vistos.add(x.publisher or "")
            v.append({"titulo": x.title, "fonte": _fonte(x.publisher), "url": x.url, "quando": x.published_at.isoformat() + "Z", "bom": None})
        if len(v) == 6:
            break
    return (a[0], v) if v else None


async def noticias(p: dict, c: dict) -> dict:
    so = p.get("classe")
    if (sb := _sobre(p)) and not so:
        tm = [t for t in K.ESTADO.get("temas") or [] if re.search(N.assunto(p["texto"])[1], " ".join(x["titulo"] for x in t["noticias"]), re.I)][:2]
        tx = (f"Sobre {sb[0]}: " + "; ".join(t["texto"] for t in tm) + ". " + " ".join(t["depois"] for t in tm[:1]) if tm else f"Encontrei notícias sobre {sb[0]} dos últimos três dias, mas nenhuma que a app consiga ligar com segurança a uma subida ou descida.") + " Os títulos estão em baixo, como foram publicados."
        return resposta(_cap(sb[0]), tx, [jornal(sb[1], "O que se publicou")], [], ["Como está o mercado?", "O que compro hoje?"])
    v = [x for x in L.ao_vivo(B.nome, 48, 80) if not so or x["cripto"] == (so == "crypto")]
    v.sort(key=lambda x: -(x["peso"] * min(4, x["fontes"])))
    tm = (K.ESTADO.get("temas") or [])[:4]
    if not v and not tm:
        return resposta("Notícias", "Não tenho notícias com peso nas últimas 48 horas.", [], [], ["Como está o mercado?"])
    tx = ("O mais importante das últimas 48 horas: " + " ".join(x["texto"] for x in v[:4]) if v else "Sobre empresas não há nada com peso nas últimas 48 horas.") + ("\n\nNo mundo: " + "; ".join(t["texto"] for t in tm[:3]) + "." if tm else "")
    return resposta("As notícias que contam", tx, [jornal([{"titulo": x["texto"], "original": x["titulo"], "fonte": x["fonte"], "url": x["url"], "quando": x["quando"], "bom": x["bom"], "fontes": x["fontes"]} for x in v], "Empresas e moedas"), jornal([{**n, "bom": None} for t in tm for n in t["noticias"][:2]], "O mundo")], list(dict.fromkeys(x["sym"] for x in v))[:4], [f"O que dizem as notícias de {v[0]['nome']}?"] if v else [])


async def agenda(p: dict, c: dict) -> dict:
    s = (p.get("syms") or [None])[0]
    res = B.CONTEXTO.get("resultados") or {}
    if s:
        d, nm = res.get(s), nome(s)
        tx = f"{_cap(art(s))} apresenta resultados a {_d(d, True)}. Nesse dia o preço pode dar um salto para qualquer lado, por isso a app não compra nos 7 dias antes." if d else (f"{nm} é uma criptomoeda: não apresenta resultados." if s in D.CRIPTO else f"Não tenho nenhuma data de resultados {art(s, 'de')} marcada para os próximos 45 dias.")
        return resposta(f"Agenda de {nm}", tx, [_contas(s), _grafico(s)], [s], [f"Vale a pena comprar {nm}?"])
    ag = K.ESTADO.get("agenda") or []
    por = _por()
    lim = (date.today() + timedelta(days=21)).isoformat()
    rs = sorted(((d, por[x]) for x, d in res.items() if x in por and date.today().isoformat() <= d <= lim), key=lambda z: (z[0], -z[1]["nota"]))[:10]
    if not ag and not rs:
        return resposta("Agenda", "Não há nada de importante marcado para os próximos dias.", [], [], ["Como está o mercado?"])
    tx = "O que está marcado e pode mexer com os preços:\n" + "\n".join(f"{_d(x['quando'])}: {x['o_que']}" for x in ag[:6]) if ag else "Não há decisões nem dados marcados, mas há empresas a apresentar resultados."
    return resposta("O que vem aí", tx, [tabela("Decisões e dados", ["Dia", "O quê"], [{"c": [_d(x["quando"]), x["o_que"]]} for x in ag[:12]]), tabela("Resultados de empresas", ["Dia", "", "Nota"], [{"sym": x["sym"], "c": [_d(d), x["nome"], str(x["nota"])]} for d, x in rs])], [], ["Como está o mercado?", "O que compro hoje?"])


# ---------------------------------------------------------------- comprar
async def melhor(p: dict, c: dict) -> dict:
    so = p.get("classe")
    if p.get("euros"):
        return await plano(p, c)
    E_ = K.ESTADO
    xs = [x for x in ((E_["acao"] if so != "crypto" else None), (E_["cripto"] if so != "stock" else None)) if x]
    xs.sort(key=lambda x: (x["decisao"] != "comprar", -x["nota"]))
    a = xs[0]
    compra = [x for x in xs if x["decisao"] == "comprar"]
    if compra:
        tx = f"{a['nome']}. É a melhor {'criptomoeda' if a['tipo'] == 'crypto' else 'ação'} para comprar agora, com nota {a['nota']}. {a['resumo']}" + (f"\n\nEm {'cripto' if xs[1]['tipo'] == 'crypto' else 'ações'}: {xs[1]['veredicto']}" if len(xs) > 1 else "")
    else:
        od = [x for x in xs if x.get("ordem")]
        tx = (f"Ao preço de agora, eu não comprava nada. Mas podes deixar uma ordem de compra {art(od[0]['sym'], 'em')} a {_usd(od[0]['ordem']['preco'])} ({pc(od[0]['ordem']['pct'])}): em 100 dias parecidos, o preço chegou lá em {od[0]['ordem']['chance']}. Se comprar, vende tudo a {_usd(od[0]['ordem']['alvo'])}. " if od else "Hoje eu não comprava nada. ") + " ".join(f"{'Nas ações' if x['tipo'] != 'crypto' else 'Na cripto'}, a que está mais perto é {art(x['sym'])} (nota {x['nota']}). {x['veredicto'].split('ainda não. ')[-1]}" for x in xs if x not in od)
    blocos = []
    for x in xs:
        blocos += [_grafico(x["sym"]), _porque(x) if x is a else None, _condicoes(x)]
    if a["decisao"] == "comprar":
        blocos.insert(1, _plano(a))
    for k in ([False, True] if not so else [so == "crypto"]):
        g = [x for x in _grupo(k) if x["tipo"] != "etf"][:6]
        blocos.append(barras("As criptomoedas com melhor nota" if k else "As ações com melhor nota", [(x["nome"], x["nota"], f"{x['nota']} · {PAL[x['decisao']]}", x["sym"]) for x in g], "É compra quando passa todas as condições.", fmt="nota"))
    return resposta("O que comprar agora", tx, blocos, [x["sym"] for x in xs], [f"O que pode correr mal com {art(a['sym'])}?", "Se a Bitcoin cair 10%, o que acontece à cripto?" if a["tipo"] == "crypto" else f"O que costuma acontecer {art(a['sym'], 'a')} depois de cair 10%?"])


async def plano(p: dict, c: dict) -> dict:
    v, onde = p.get("euros") or 100.0, {"crypto": "cripto", "stock": "acoes"}.get(p.get("classe"), "tudo")
    s = p.get("syms") or []
    if s:
        fs = [P.fazer(_lista(), v / len(s), sym=x) for x in s[:4]]
        ls = [(f["compras"] or f["perto"])[0] for f in fs if f["compras"] or f["perto"]]
        compra = any(f["compras"] for f in fs)
    elif p.get("ambas"):
        fs = [P.fazer(_lista(), v / 2, o) for o in ("acoes", "cripto")]
        ls = [(f["compras"] or f["perto"])[0] for f in fs if f["compras"] or f["perto"]]
        compra, s = any(f["compras"] for f in fs), ls
    else:
        f = P.fazer(_lista(), v, onde, p.get("n") or 1)
        ls, compra = f["compras"] or f["perto"], bool(f["compras"])
    if s and p.get("pct") and ls:
        q, cu = p["pct"], [B.CUSTO[x["tipo"]] / 100 for x in ls]
        g = [x["euros"] * (q - z) for x, z in zip(ls, cu)]
        tx = " ".join(f"{num(x['euros'], 0)} € {art(x['sym'], 'em')}: se {'subir' if q > 0 else 'cair'} {pc(abs(q), 1 if abs(q) * 100 % 1 else 0, False)}, {'ganhas' if y > 0 else 'perdes'} {num(abs(y), 2)} €, já com os custos de comprar e vender ({num(x['euros'] * z, 2)} €)." for x, y, z in zip(ls, g, cu))
        op = ls[0].get("opcoes") or []
        o = min(op, key=lambda o: abs(o["alvo"] - q)) if op and q > 0 else None
        if o and abs(o["alvo"] - q) < 0.006:
            tx += f" No passado, {o['ganhou']} em 100 compras parecidas chegaram a essa subida, em cerca de {_dias_(o['dias'])}."
        tx += " ".join(f" Hoje {art(x['sym'])} {_estado(x)}, com nota {x['nota']}." for x in ls)
        return resposta("As contas", tx, [barras(f"{ls[0]['nome']}: quanto ganhas conforme a venda", [(pc(z["alvo"], 0), z["ganho"], f"{num(z['ganho'], 0)} €") for z in op], "E quantas compras parecidas lá chegaram: " + ", ".join(f"{pc(z['alvo'], 0)} em {z['ganhou']} de 100" for z in op) + ".", fmt="eur") if op else None, _grafico(ls[0]["sym"])], [x["sym"] for x in ls], [f"O que pode correr mal com {art(ls[0]['sym'])}?"], plano=v)
    if not ls:
        return resposta("O teu plano", "Não tenho dados suficientes para fazer este plano.", [], s, ["O que compro hoje?"])
    if compra and not s:
        tx = (f"Põe {num(v, 0)} € {art(ls[0]['sym'], 'em')}. " if len(ls) == 1 else f"Divide {num(v, 0)} € assim: " + _junta([f"{num(x['euros'], 0)} € {art(x['sym'], 'em')}" for x in ls]) + ". ") + " ".join(
            f"{'Vende tudo' if len(ls) == 1 else x['nome'] + ': vende'} a {_usd(x['alvo'])} ({pc(x['alvo_pct'])}, mais {num(x['ganho'], 0)} €){'. Se cair, esperas: só vendes com lucro' if x['so_lucro'] else f" e sai se cair até {num(x['limite'])} ({pc(x['limite_pct'])}, menos {num(abs(x['perda']), 0)} €)"}." for x in ls)
        if (p.get("n") or 1) > len(ls):
            tx += f" Pediste {p['n']}, mas só {len(ls)} passa{'m' if len(ls) > 1 else ''} todas as condições hoje. O resto fica à espera."
    elif s:
        tx = " ".join((f"{num(x['euros'], 0)} € {art(x['sym'], 'em')}: se chegar ao preço de venda ({pc(x['alvo_pct'])}) ganhas {num(x['ganho'], 0)} €; {'se cair, o dinheiro fica preso até recuperar, porque só vendes com lucro' if x['so_lucro'] else f"se correr mal ({pc(x['limite_pct'])}) perdes perto de {num(abs(x['perda']), 0)} €"}. " + ("É compra hoje." if x["decisao"] == "comprar" else f"Mas hoje {_estado(x)}: falta {_junta([_baixa(z) for z in x['falta'][:3]])}.")) for x in ls)
        if p.get("ambas"):
            tx = f"Metade em cada: {art(ls[0]['sym'])} nas ações e {art(ls[-1]['sym'])} na cripto são as melhores agora. " + tx + ("" if compra else " Se fosse eu, hoje esperava.")
    else:
        x = ls[0]
        o = x.get("ordem")
        tx = (f"Ao preço de agora não punha os {num(v, 0)} € em lado nenhum. O que podes fazer é deixar uma ordem de compra {art(x['sym'], 'em')} a {_usd(o['preco'])} ({pc(o['pct'])}). Em 100 dias parecidos, o preço chegou lá em {o['chance']}. Se comprar, c" if o else f"Hoje não punha os {num(v, 0)} € em lado nenhum: nada passa todas as condições. A mais perto é {art(x['sym'])} (nota {x['nota']}). Entra se {_baixa(x['gatilho'] or 'as condições mudarem')}. C") + f"om {num(v, 0)} €, a venda a {pc(x['alvo_pct'])} dava mais {num(x['ganho'], 0)} €" + (". Se caísse, esperavas: só vendes com lucro." if x["so_lucro"] else f" e a saída a {pc(x['limite_pct'])} custava {num(abs(x['perda']), 0)} €.")
    if v > 50 and len(ls) == 1 and not s:
        d = B.PROVAS["dividir"]["crypto" if ls[0]["tipo"] == "crypto" else "stock"]
        tx += f" Tudo numa só é arriscado: no passado a pior queda foi de {-d['1']['queda']}%, contra {-d['5']['queda']}% dividido em cinco."
    x = ls[0]
    return resposta("O teu plano", tx, [tabela("As contas", ["", "Pões", "Vende a", "Ganhas", "Sai a", "Perdes", "Deram lucro"], [{"sym": x["sym"], "c": [x["nome"], f"{num(x['euros'], 0)} €", num(x["alvo"]), {"v": f"+{num(x['ganho'], 0)} €", "tom": 1}, "esperas" if x["so_lucro"] else num(x["limite"]), "—" if x["so_lucro"] else {"v": f"−{num(abs(x['perda']), 0)} €", "tom": -1}, f"{x['chance']} em 100"]} for x in ls], "“Deram lucro” conta compras parecidas do passado, não é uma promessa."),
                    barras(f"{x['nome']}: vender mais cedo ou mais tarde", [(pc(o["alvo"], 0), o["ganhou"], f"{o['ganhou']} em 100") for o in x["opcoes"]], "Quantas compras parecidas chegaram a cada percentagem.", fmt="nota") if x.get("opcoes") else None, _grafico(x["sym"], marcas=[{"v": x["alvo"], "nome": "Vender"}] + ([] if x["so_lucro"] else [{"v": x["limite"], "nome": "Sair"}]))], [x["sym"] for x in ls], [("Se a Bitcoin cair 5%, o que acontece " if x["tipo"] == "crypto" and x["sym"] != "BTC" else "Se a bolsa americana cair 5%, o que acontece ") + art(x["sym"], "a") + "?", f"O que pode correr mal com {art(x['sym'])}?"], plano=v)


async def dividir(p: dict, c: dict) -> dict:
    lg = c.get("lugares") or {}
    d = B.PROVAS["dividir"]["crypto" if p.get("classe") == "crypto" else "stock"]
    l_ = [f"{n}: {x['livres']} de {x['total']} lugares livres" + (f", {num(x['valor'], 0)} € em cada" if x["valor"] else "") for n, x in (("ações", lg.get("stock")), ("cripto", lg.get("crypto"))) if x]
    tx = f"Divide sempre. Com tudo numa só, a pior queda no passado foi de {-d['1']['queda']}%. Dividido em 5, foi de {-d['5']['queda']}%, e rendeu {'mais' if d['5']['ano'] > d['1']['ano'] else 'menos'} por ano." + (f"\n\nOs teus lugares: {'; '.join(l_)}. Podes mudá-los na Carteira." if l_ else "")
    return resposta("Quanto pôr em cada compra", tx, [barras("Pior queda, conforme o número de partes", [("Tudo numa" if k == "1" else f"Em {k} partes", d[k]["queda"] / 100, f"{num(d[k]['queda'], 0)}%") for k in ("1", "2", "3", "5") if k in d], "Testado com as regras da app.")], [], ["O que compro hoje?", "Como estão as minhas compras?"])


async def nunca(p: dict, c: dict) -> dict:
    t = B.PROVAS["nunca"]["crypto"]
    x = t["rec"]
    tx = (f"Testei a tua regra de nunca vender cripto com prejuízo, com a venda a +5% e só nas compras que a app aconselharia. Desde meados de 2022, os anos mais difíceis, {x['dias30']} em 100 chegaram ao preço de venda em 30 dias, "
          f"{x['dias180']} em seis meses e {x['chegaram']} acabaram por lá chegar. O problema são as outras, em que o dinheiro fica preso: as que nunca chegaram estão hoje a perder {abs(x['presas'])}% em média, e uma só dessas apaga o lucro de 13 que correram bem. Com o dinheiro em {t['sair']['partes']} partes, desde 2018, a tua regra teve uma pior queda de {abs(B.PROVAS['dividir']['crypto'][str(t['sair']['partes'])]['queda'])}% e rendeu muito menos; sair quando a subida acaba teve {abs(t['sair']['queda'])}%. Se quiseres mudar numa compra, abre a Carteira, carrega em Mudar e desliga “Só vender com lucro”. O teste também só conhece moedas que ainda existem. Se mantiveres a regra, divide por vários lugares e compra só quando a app diz que a Bitcoin está em subida.")
    return resposta("Nunca vender com prejuízo", tx, [barras("Em cada 100 compras de cripto", [("Chegaram à venda", x["chegaram"], f"{num(x['chegaram'], 0)}"), ("Não chegaram", 100 - x["chegaram"], f"{num(100 - x['chegaram'], 0)}")], f"Desde meados de 2022, sem nunca vender a perder. Desde 2018, chegaram {t['chegaram']}.", fmt="nota")], [], ["O que são os lugares?", "Que cripto compro hoje?"])


async def custos(p: dict, c: dict) -> dict:
    v = p.get("euros") or 1000
    a, k = v * 0.0015, v * 0.0009
    tx = (f"Na Trading 212 não há comissão, mas as ações americanas pagam 0,15% de câmbio a comprar e 0,15% a vender: em {num(v, 0)} € são {num(a, 2)} € para cada lado, {num(2 * a, 2)} € no total. "
          f"Na Revolut X, uma ordem que executa logo paga 0,09% ({num(k, 2)} €); uma ordem limite que fica à espera não paga nada. Há ainda a diferença entre o preço de compra e o de venda, que não aparece como comissão. Nas contas da app conto {num(B.CUSTO['stock'], 2)}% por ida e volta nas ações e {num(B.CUSTO['crypto'], 2)}% na cripto, para não te enganar.")
    return resposta("Quanto pagas", tx, [tabela("Comprar e vender " + num(v, 0) + " €", ["", "Comprar", "Vender", "Total"], [{"c": ["Ação em dólares, Trading 212", f"{num(a, 2)} €", f"{num(a, 2)} €", f"{num(2 * a, 2)} €"]}, {"c": ["Ação em euros, Trading 212", "0 €", "0 €", "0 €"]}, {"c": ["Cripto, Revolut X, ordem imediata", f"{num(k, 2)} €", f"{num(k, 2)} €", f"{num(2 * k, 2)} €"]}, {"c": ["Cripto, Revolut X, ordem limite", "0 €", "0 €", "0 €"]}], "As corretoras podem mudar os preços: confirma na tua antes da ordem.")], [], ["O que compro hoje?"])


async def impostos(p: dict, c: dict) -> dict:
    return resposta("Impostos", "Não sou consultor fiscal e as regras mudam: confirma no Portal das Finanças ou com um contabilista. As regras gerais em Portugal para pessoas: o lucro da venda de ações paga em regra 28%, mesmo que o dinheiro fique na corretora, e a taxa baixa a partir dos dois anos com a ação. Na cripto, o lucro paga em regra 28% se tiveste a moeda menos de 365 dias; com 365 dias ou mais não paga, mas declara-se. Trocar uma moeda por outra não paga nessa altura: a moeda nova fica com o custo da antiga, e a conta faz-se quando passares a euros. Numa resposta oficial de 2025 (n.º 28969), as Finanças trataram a passagem para uma moeda estável como uma troca entre criptoativos, mas era um caso concreto, por isso confirma o teu. Guarda sempre a data e o preço de cada compra e venda.",
                    [tabela("Em resumo", ["", "Quando", "Imposto em regra"], [{"c": ["Ações com menos de 2 anos", "ao vender", "28%"]}, {"c": ["Ações com 2 anos ou mais", "ao vender", "menos de 28%"]}, {"c": ["Cripto com menos de 365 dias", "ao passar a euros", "28%"]}, {"c": ["Cripto com 365 dias ou mais", "ao passar a euros", "0%"]}, {"c": ["Trocar cripto por cripto", "fica para depois", "—"]}], "Informação geral, não é aconselhamento fiscal. Rendimentos altos podem ter regras diferentes.")], [], ["Quanto pago de comissões?"])


async def funciona(p: dict, c: dict) -> dict:
    q = {k: B.prova(k) for k in ("stock", "crypto")}
    tx = (f"Faço as mesmas perguntas a mais de 400 ações e a {len(D.CRIPTO)} moedas: a tendência, a força, o momento de entrada, o mercado global e as notícias. Só digo Comprar quando passam todas. "
          f"Nas ações, {round(q['stock']['sig']['pos'])} em 100 compras assim deram lucro no passado; na cripto, {round(q['crypto']['sig']['pos'])} em 100. Ou seja: vou falhar muitas vezes. É por isso que cada compra de ações traz um limite de perda, que a cripto só se vende com lucro e que não deves pôr tudo numa só.")
    return resposta("Como decido", tx, [barras("O que pesa na nota", [("Força face às outras", 35, "35%"), ("Tendência", 20, "20%"), ("Momento de entrada", 20, "20%"), ("Mercado global", 15, "15%"), ("Notícias", 10, "10%")], fmt="nota"), barras("Compras que deram lucro, em cada 100", [("Ações com sinal", q["stock"]["sig"]["pos"], f"{round(q['stock']['sig']['pos'])}"), ("Cripto com sinal", q["crypto"]["sig"]["pos"], f"{round(q['crypto']['sig']['pos'])}")], "Testado no passado, com custos.", fmt="nota")], [], ["O que compro hoje?", "O que falhou até agora?"])


async def corrida(p: dict, c: dict) -> dict:
    """Comparar com o ouro, o petróleo ou uma bolsa inteira: só preços, porque a nota não se aplica."""
    s = [x for x in dict.fromkeys(p["syms"]) if len(D.FECHOS.get(x) or []) > 60][:5]
    dias, qd = p.get("dias") or 365, p.get("quando") or "num ano"
    v = sorted(((ret(x, dias) or 0, x) for x in s), reverse=True)
    if len(v) < 2:
        return await mercado(p, c)
    osc = {x: T.atr_fechos(D.serie(x)) or 0 for x in s}
    ini = (date.today() - timedelta(days=dias)).isoformat()
    pq = {x: max((q[2] for q in _quedas([z for z in D.FECHOS[x] if z[0] >= ini] or D.FECHOS[x], 0.0)), default=0.0) for x in s}
    ca = min(s, key=lambda x: osc[x])
    k = correl(s[0], s[-1])
    tx = f"{_cap(qd)}, {'quem ganhou' if v[0][0] > 0 else 'quem perdeu menos'} foi {art(v[0][1])}, com {pc(v[0][0])}, contra {pc(v[-1][0])} {art(v[-1][1], 'de')}. Quem abanou menos foi {art(ca)}: a pior queda pelo caminho foi de {pc(pq[ca], 0, False)}" + (f", e {art(max(s, key=lambda x: pq[x]))} chegou a cair {pc(max(pq.values()), 0, False)}. " if len(set(pq.values())) > 1 else ". ")
    if k is not None:
        tx += "Mexem quase sem ligação uma com a outra, por isso juntas espalham o risco." if k < 0.3 else "Costumam mexer no mesmo sentido." if k > 0.6 else "Têm alguma ligação, mas não andam sempre juntas."
    return resposta(" ou ".join(nome(x) for x in s) + "?", tx, [linhas(_cap(qd), _base100(s, dias), "Todas a começar no mesmo ponto, em percentagem.", fmt="pontos"), tabela("Lado a lado", ["", *[nome(x) for x in s]], [{"c": [_cap(qd), *[_tom(ret(x, dias)) for x in s]]}, {"c": ["Num mês", *[_tom(ret(x, 30)) for x in s]]}, {"c": ["Pior queda", *[{"v": pc(-pq[x], 0), "tom": -1} for x in s]]}, {"c": ["Num dia normal mexe", *[pc(osc[x], sinal=False) for x in s]]}])], [x for x in s if x in _por()], [f"Vale a pena comprar {nome(s[0])}?"])


async def alvos(p: dict, c: dict) -> dict:
    """Vender cedo ou esperar por mais? O que aconteceu no passado a cada percentagem."""
    s = (p.get("syms") or [None])[0]
    x = _por().get(s) if s else None
    tipos = [x["tipo"]] if x else [p["classe"]] if p.get("classe") else ["stock", "crypto"]
    bl, fr = [], []
    for tp in tipos:
        a = x["atr"] if x else median([y["atr"] for y in _lista() if y["tipo"] == tp and y["nota"] >= 40] or [0.02 if tp != "crypto" else 0.05])
        op = B.parecidas(tp, a)
        if not op:
            continue
        me = B.plano(tp)
        q = "Nas ações" if tp != "crypto" else "Na cripto"
        o1, o2 = op[0], op[-1]
        fr.append(f"{q}, vender a {pc(o1['alvo'], 0)} acabou em lucro {o1['ganhou']} vezes em 100, em cerca de {_dias_(o1['dias'])}. Esperar por {pc(o2['alvo'], 0)} acabou em lucro só {o2['ganhou']} em 100, em {_dias_(o2['dias'])}, mas cada compra rendeu em média {pc(o2['media'] / 100, 2)} em vez de {pc(o1['media'] / 100, 2)}.")
        bl += [barras(f"{q}: quantas acabaram com lucro, em cada 100", [(f"Vender a {pc(o['alvo'], 0)}", o["ganhou"], str(o["ganhou"])) for o in op], f"A app usa {pc(me.get('pct') or B.lucro_alvo(me, a), 0)} por norma.", fmt="nota"), tabela(f"{q}: a conta toda", ["Vender a", "Com lucro", "Demora", "Ganho médio"], [{"c": [pc(o["alvo"], 0), f"{o['ganhou']} em 100", _dias_(o["dias"]), _tom(o["media"] / 100)]} for o in op], "O ganho médio já conta com as que correram mal e com os custos.")]
    return resposta("Vender cedo ou esperar?" + (f" {x['nome']}" if x else ""), "Vender mais cedo acerta mais vezes; esperar rende mais por compra. " + " ".join(fr) + " Para ti, que queres lucros pequenos e muitas vezes, a percentagem baixa faz sentido, desde que aceites o limite de perda quando corre mal.", bl, [s] if s else [], ["O que compro hoje?", "E se eu nunca vender com prejuízo?"])


async def rapida(p: dict, c: dict) -> dict:
    """Que ativos costumam subir x% mais depressa, e com que frequência caem o mesmo antes disso."""
    q, so = p.get("pct") or 0.03, p.get("classe")
    xs = [x for x in _lista() if x["tipo"] != "etf" and x["decisao"] != "evitar" and (not so or (x["tipo"] == "crypto") == (so == "crypto"))][:60]
    v = []
    for x in xs:
        s = D.serie(x["sym"])[-500:]
        ok = mau = tot = 0
        ds = []
        for i in range(20, len(s) - 10, 2):
            tot += 1
            for t in range(1, 11):
                g = s[i + t] / s[i] - 1
                if g >= q:
                    ok += 1
                    ds.append(t)
                    break
                if g <= -q:
                    mau += 1
                    break
        if tot > 60:
            v.append((ok / tot, mau / tot, median(ds) if ds else 10, x))
    if not v:
        return resposta("Mais depressa", "Hoje não há nada que valha a pena arriscar para um lucro rápido: tudo está em queda.", [], [], ["Como está o mercado?"])
    v.sort(key=lambda z: -(z[0] - z[1]))
    a = v[0]
    tx = (f"A que melhor equilibra é {art(a[3]['sym'])}: em duas semanas de bolsa, subiu {pc(q, 0, False)} antes de cair outro tanto em {round(a[0] * 100)} de cada 100 vezes, em {_dias_(a[2])}, e caiu primeiro em {round(a[1] * 100)}. " +
          ("É compra hoje. " if a[3]["decisao"] == "comprar" else "Mas hoje ainda não passa todas as condições. ") + "Atenção: as mais rápidas a subir são também as mais rápidas a cair. Uma percentagem pequena não é uma percentagem segura.")
    return resposta(f"Ganhar {pc(q, 0, False)} mais depressa", tx, [barras(f"Subiram {pc(q, 0, False)} primeiro, em cada 100 vezes", [(z[3]["nome"], z[0] * 100, f"{round(z[0] * 100)}", z[3]["sym"]) for z in v[:8]], "Nos últimos dois anos, em até 10 dias de mercado, entre as que não estão em queda.", fmt="nota"),
                    tabela("As duas faces", ["", "Subiu primeiro", "Caiu primeiro", "Dias", "Nota", "Decisão"], [{"sym": z[3]["sym"], "c": [z[3]["nome"], {"v": f"{round(z[0] * 100)} em 100", "tom": 1}, {"v": f"{round(z[1] * 100)} em 100", "tom": -1}, num(z[2], 0), str(z[3]["nota"]), PAL[z[3]["decisao"]]]} for z in v[:8]])], [z[3]["sym"] for z in v[:3]], [f"Vale a pena comprar {a[3]['nome']}?", "O que é melhor, vender já com 4% ou esperar por 10%?"])


async def mudou(p: dict, c: dict) -> dict:
    lim = (date.today() - timedelta(days=max(1, p.get("dias") or 1))).isoformat()
    v = [x for x in K.ESTADO.get("registo") or [] if x["em"][:10] >= lim][::-1]
    at = [x for x in v if x["sym"]]
    mx = sorted(((x["dia"], x) for x in _lista() if x["dia"] is not None and x["tipo"] != "etf"), key=lambda z: -abs(z[0]))[:8]
    tx = (" ".join(x["texto"] for x in at[:4]) if at else "Nenhum ativo passou a compra nem deixou de o ser.") + (" No mundo: " + " ".join(x["texto"] for x in v if not x["sym"])[:400] if any(not x["sym"] for x in v) else "")
    if mx:
        tx += f" O que mais mexeu foi {art(mx[0][1]['sym'])}, com {pc(mx[0][0])}."
    return resposta("O que mudou", tx, [{"tipo": "condicoes", "t": "Mudanças que a app registou", "itens": [{"nome": f"{_d(x['em'])}, {x['em'][11:16]}", "ok": None if not x["tom"] else x["tom"] > 0, "txt": x["texto"]} for x in v[:14]]}, barras("Os que mais mexeram na última sessão", [(x["nome"], d, None, x["sym"]) for d, x in mx])], [x["sym"] for x in at[:3]], ["O que compro hoje?", "Como estão as minhas compras?"])


GLOSSARIO = [
    (r"\bnota\b|pontua", "nota", "A nota vai de 0 a 100. Junta cinco coisas: a força face às outras (35%), a tendência (20%), o momento de entrada (20%), o mercado global (15%) e as notícias (10%). Quem é compra fica sempre entre 70 e 92, quem é para esperar entre 40 e 69 (55 ou mais quando só lhe falta o preço e já podes deixar uma ordem de compra), e o resto abaixo de 40."),
    (r"saldo", "em saldo", "Uma ação está “em saldo” quando continua em subida de fundo mas caiu uns dias seguidos. Foi nestas pausas que comprar compensou mais no passado."),
    (r"\blimite\b|stop", "limite de perda", "O limite, ou stop loss, é o preço a que se vende com prejuízo para a perda não crescer. Nas ações fica a 5 vezes a oscilação normal de um dia. Na cripto não há: a tua regra é só vender com lucro."),
    (r"\blugar", "lugares", "Os lugares são partes iguais do teu dinheiro. Cada compra ocupa um. Assim, uma compra que corra mal estraga pouco. Vês e mudas os teus na Carteira."),
    (r"media de (50|200)|media dos|medias? movel|media movel|\bmedia\b", "média", "É o preço médio dos últimos 50 ou 200 dias. Se o preço está acima, a tendência é de subida; se está abaixo, é de descida."),
    (r"\betf\b|\bfundo", "ETF", "Um ETF é um fundo que se compra na bolsa como uma ação e que tem muitas empresas lá dentro. Mexe menos do que uma ação sozinha."),
    (r"\bvix\b|medo na bolsa", "VIX", "O VIX mede o medo na bolsa americana: até 20 está calmo, acima de 30 há pânico."),
    (r"\busdc\b|stable|estave", "USDC", "A USDC é uma moeda digital que vale sempre perto de 1 dólar. Serve para guardar o dinheiro entre duas compras de cripto sem voltares a euros."),
    (r"p/e\b|\bper\b|preco.?lucro|multiplo", "P/E", "O P/E diz quantos anos de lucro estás a pagar: uma ação a 100 com lucro de 5 por ano tem P/E de 20. Quanto mais alto, mais crescimento o mercado já está a contar. Só faz sentido comparar empresas do mesmo setor. A app não o usa na nota."),
    (r"\brsi\b", "RSI", "O RSI mede se o preço subiu ou desceu depressa demais, de 0 a 100. Nas ações, a app usa uma versão rápida para saber se a ação está em saldo: abaixo de 10 quer dizer que caiu vários dias seguidos."),
    (r"\bshort\b|vender a descoberto|curto na", "vender a descoberto", "Vender a descoberto, ou short, é apostar que o preço vai cair: vende-se uma ação emprestada para a comprar mais barata depois. A perda pode ser maior do que o dinheiro posto, por isso a app não o faz."),
    (r"alavanc|futuros|margem de garantia", "alavancagem", "Alavancagem é investir com dinheiro emprestado. Com 10 vezes, uma queda de 10% apaga tudo. A app não usa nem recomenda."),
    (r"dividendo", "dividendo", "O dividendo é a parte do lucro que a empresa paga a quem tem ações. No dia em que é pago, o preço costuma descer o mesmo valor. Para lucros pequenos em poucos dias, pesa pouco."),
    (r"inflacao", "inflação", "A inflação é a subida geral dos preços. Quando está alta, os bancos centrais sobem os juros, e isso costuma travar ações e cripto."),
    (r"juros|\bfed\b|reserva federal", "juros", "Os juros dizem quanto rende ter o dinheiro parado em segurança. Quando sobem, há menos razões para arriscar em ações e cripto; quando descem, o dinheiro costuma voltar. Nos EUA quem decide é a Reserva Federal."),
    (r"bear|bull|mercado em (alta|baixa)", "mercado em alta ou em baixa", "Chama-se “bull” a um mercado em subida prolongada e “bear” a um em queda de mais de 20% desde o máximo."),
    (r"halving", "halving", "O halving é o corte para metade das bitcoins novas criadas, de quatro em quatro anos. O último foi em abril de 2024. No passado a Bitcoin subiu nos meses seguintes, mas são só quatro casos."),
    (r"valor de mercado|market cap|capitaliza", "valor de mercado", "O valor de mercado é o preço vezes o número de ações ou moedas. É a forma certa de comparar tamanhos: uma moeda a 0,10 dólares pode valer mais do que uma a 100."),
    (r"volatil|oscila", "oscilação", "A oscilação é quanto o preço mexe num dia normal. Mais oscilação quer dizer lucros mais rápidos, mas também perdas maiores."),
    (r"\bspread\b", "spread", "O spread é a diferença entre o preço a que compras e o preço a que podes vender no mesmo instante. Em moedas pequenas pode custar mais do que a comissão."),
    (r"ordem limite|ordem a mercado|tipos? de ordem", "ordem limite", "Uma ordem limite só compra ou vende ao preço que marcaste. Uma ordem a mercado executa logo, ao preço que houver. Para vender com lucro, deixa uma ordem limite no preço de venda."),
    (r"correla|parecenca", "parecença", "A parecença, ou correlação, diz se dois ativos sobem e descem nos mesmos dias. Perto de 100, ter os dois é quase como ter o dobro de um."),
    (r"diversific", "diversificar", "Diversificar é dividir o dinheiro por coisas que não caem ao mesmo tempo. Cinco ações de chips não é diversificar."),
    (r"\bmargem\b", "margem de lucro", "A margem é quanto sobra de lucro em cada 100 de vendas. Uma margem que cresce costuma ser bom sinal."),
    (r"resultados|earnings|trimestr", "resultados", "De três em três meses as empresas mostram as vendas e o lucro. Nesse dia o preço pode dar um salto grande para qualquer lado, por isso a app não compra na semana antes."),
    (r"recessao", "recessão", "Uma recessão é quando a economia encolhe durante meses. As bolsas costumam cair antes de ela ser anunciada e recuperar antes de acabar."),
    (r"\bipo\b|entrada em bolsa", "entrada em bolsa", "Uma IPO é a entrada de uma empresa na bolsa. Nos primeiros meses o preço salta muito e não há história para analisar: a app só opina com 210 dias de preços."),
    (r"blockchain", "blockchain", "Uma blockchain é um registo público de transações guardado por milhares de computadores, que ninguém consegue alterar sozinho. É a base das criptomoedas."),
    (r"\bstaking\b", "staking", "Staking é deixar moedas bloqueadas na rede em troca de um rendimento. O risco é o preço cair mais do que esse rendimento enquanto estão presas."),
]


async def termo(p: dict, c: dict) -> dict | None:
    t = p.get("termo") or ""
    g = next((x for x in GLOSSARIO if re.search(x[0], t)), None)
    return resposta(_cap(g[1]), g[2], [], [], ["O que compro hoje?", "Como está o mercado?"]) if g else None


async def conversa(p: dict, c: dict) -> dict:
    t = N.n(p.get("texto", ""))
    if re.search(r"obrigad|valeu|fixe|adeus|ate (logo|amanha)|^(ok|certo)", t):
        return resposta("", "De nada. Quando quiseres, pergunta.", [], [], ["O que compro hoje?", "Como está o mercado?"])
    return resposta("O que sei fazer", "Olá. Podes perguntar de forma livre, e até várias coisas na mesma pergunta. Sei analisar uma ação ou moeda, comparar, procurar com condições, explicar porque subiu ou caiu, fazer contas a cenários, ver o que costuma acontecer depois de um movimento, rever as tuas compras e fazer um plano com o valor que disseres. A resposta traz sempre a análise, que podes guardar.", [], [],
                    ["Quais são as 5 ações calmas, com lucro e em subida?", "Se a Bitcoin cair 10%, o que acontece à Solana?", "Porque é que a Nvidia mexeu esta semana e o que costuma acontecer a seguir?"])


async def resumo(p: dict, c: dict) -> dict | None:
    from . import resumo as R

    if not c.get("resumo"):
        return await mercado(p, c)
    m = c["resumo"]()
    a, k = K.ESTADO["acao"], K.ESTADO["cripto"]
    s = [x["sym"] for x in (a, k) if x and x["decisao"] == "comprar"]
    m2 = await mercado({}, c)
    return resposta("O teu dia", R.texto(m) if m else "Ainda estou a preparar o resumo.", m2["blocos"][:3], s, ["O que falhou até agora?", "O que está marcado para os próximos dias?"])


async def erros(p: dict, c: dict) -> dict:
    q = c["erros"]() if c.get("erros") else {"padrao": "Ainda não há vendas para rever.", "perdas": []}
    tx = q["padrao"] + "".join(f"\n\n{x['nome']}: {x['titulo'].lower()}. {x['texto']}" + (f" {x['depois']['texto']}" if x["depois"] else "") for x in q["perdas"][:3])
    from . import escola

    e = escola.vista()
    tx += f"\n\nTodas as semanas ponho à prova {len(escola.REGRAS)} maneiras de escolher a cripto do momento, com os últimos dois anos de preços. A que manda agora escolhe {e['curta']}." + (f" {e['trocas'][0]['texto']}" if e["trocas"] else "")
    return resposta("O que falhou", tx, [], [], ["Como está a correr a app?", "O que compro hoje?"])


async def resultados(p: dict, c: dict) -> dict:
    from . import diario

    r = diario.resumo()
    tx = (f"Desde 24 de dezembro fiz {r['compras']} {'compra' if r['compras'] == 1 else 'compras'} a fingir, de mil euros cada. O total está em {'+' if r['total'] > 0 else ''}{num(r['total'], 0)} €. {r['saude']['texto']}" if r["compras"] else
          "Desde 24 de dezembro ainda não fiz nenhuma compra a fingir: nenhuma cumpriu todas as condições.")
    return resposta("Como está a correr", tx, [], [], ["O que falhou até agora?", "O que compro hoje?"])


FERRAMENTA = {f.__name__: f for f in (ativo, comparar, relacao, lista, porque, cenario, tema, padrao, chega, hipotese, epoca, carteira, mercado, noticias, agenda, melhor, plano, dividir, nunca, custos, impostos, funciona, termo, conversa, resumo, erros, resultados, corrida, alvos, rapida, mudou)}


async def fazer(p: dict, c: dict) -> dict | None:
    return await FERRAMENTA[p["f"]](p, c)
