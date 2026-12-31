"""A app corrige-se sozinha: todas as semanas põe à prova várias maneiras de escolher a cripto do momento, com os dois últimos anos de
preços verdadeiros, e só troca a que está em vigor quando outra a bate com folga.

- As maneiras são fixas e simples. O que muda é qual delas manda. Todas vendem a +3%.
- Cada dia do passado conta como uma compra: se subiu 3% nos 30 dias seguintes, ganhou 3%; senão, conta o que valia ao fim de 30 dias.
- Trocar exige ganhar em média, nas duas metades do período, e com uma diferença maior do que o acaso costuma dar. Testado de 2018 a 2026:
  a partir de uma regra má, isto corrige-a; a partir de uma boa, quase não mexe no resultado. Trocar depressa, atrás das últimas perdas,
  deu sempre pior, nas ações e na cripto. Por isso uma semana má não muda nada.
- Nas ações a regra fica fixa: nos testes, nenhuma forma de a ir trocando fez melhor do que deixá-la quieta.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from math import sqrt

from . import dados as D
from . import tec as T

log = logging.getLogger(__name__)
FICHEIRO = "escola.json"
INICIAL = "media20"
COMECO = "2026-12-28"  # primeira segunda-feira em que a escolha se corrige sozinha
ALVO, PRAZO, CUSTO = 0.03, 30, 0.002
JANELA, BLOCO, FOLGA, T_MIN = 730, 30, 0.002, 1.5
REGRAS = {
    "media20": {"nome": "A que sobe com mais força agora", "porque": "está {dist20} acima do preço médio dos últimos 20 dias, {mais}", "curta": "a moeda que está a subir com mais força"},
    "forca": {"nome": "A que subiu melhor num mês", "porque": "bate {forca}% das outras nos últimos 30 dias, já a descontar a agitação", "curta": "a moeda que subiu melhor no último mês"},
    "mista": {"nome": "Forte no mês e nos últimos dias", "porque": "junta um bom mês (bate {forca}% das outras) e uma subida viva nos últimos dias", "curta": "a moeda mais forte no mês e nos últimos dias"},
    "semana": {"nome": "A que mais subiu na semana", "porque": "fez {semana} nos últimos sete dias, {mais}", "curta": "a moeda que mais subiu na última semana"},
    "calma": {"nome": "A mais calma", "porque": "num dia normal só mexe {atr}, {menos}", "curta": "a moeda que menos abana"},
    "bitcoin": {"nome": "Sempre a Bitcoin", "porque": "é a maior de todas e costuma cair menos quando o mercado desce", "curta": "a Bitcoin"},
}
_mem: dict = {}


def ler() -> dict:
    if not _mem:
        d = D.ler(FICHEIRO) or {}
        ok = isinstance(d, dict) and d.get("regra") in REGRAS
        _mem.update(d if ok else {"regra": INICIAL, "desde": None, "vista": None, "trocas": [], "tabela": [], "n": 0})
    return _mem


def regra() -> str:
    return ler()["regra"]


def frase(x: dict) -> str:
    a, b = REGRAS[x["de"]]["curta"], REGRAS[x["para"]]["curta"]
    return f"Corrigi a forma de escolher a cripto do momento: deixei de escolher {a} e passei a escolher {b}."


def vista() -> dict:
    """O que se mostra nos Resultados: a regra em vigor, a tabela da última revisão e as trocas."""
    m = ler()
    d = date.today()
    prox = d + timedelta(days=7 - d.weekday())
    return {"regra": m["regra"], "nome": REGRAS[m["regra"]]["nome"], "curta": REGRAS[m["regra"]]["curta"], "desde": m["desde"], "vista": m["vista"], "proxima": prox.isoformat(),
            "tabela": [{k: x[k] for k in ("id", "nome", "n", "ganhou", "media")} for x in m["tabela"]], "trocas": [{**x, "texto": frase(x)} for x in m["trocas"][::-1]], "alvo": ALVO}


# ------------------------------------------------------------------ ordenar as moedas
def _dist20(c: list[float]) -> float | None:
    m = T.media(c, 20) if len(c) >= 20 else None
    return c[-1] / m - 1 if m else None


def pontos(nome: str, v: dict[str, dict]) -> dict[str, float]:
    """`v`: por moeda, {d20, forca, r7, atr}. Quanto mais alto, melhor colocada."""
    p = lambda k, s=1: T.percentis({x: None if q[k] is None else s * q[k] for x, q in v.items()})  # noqa: E731
    if nome == "media20":
        return p("d20")
    if nome == "forca":
        return p("forca")
    if nome == "semana":
        return p("r7")
    if nome == "calma":
        return p("atr", -1)
    if nome == "bitcoin":
        return {x: 100.0 if x == "BTC" else 0.0 for x in v}
    a, b = p("forca"), p("d20")
    return {x: a[x] + b[x] for x in a if x in b}


def agora() -> dict[str, dict]:
    out = {}
    for s in D.CRIPTO:
        c = D.serie(s)
        if len(c) >= 60:
            out[s] = {"d20": _dist20(c), "forca": T.forca_cripto(c), "r7": T.ret(c, 7), "atr": T.atr_pct((D.VELAS.get(s) or {}).get("rows") or []) or T.atr_fechos(c)}
    return out


def ordem(syms: list[str]) -> list[str]:
    """As moedas, da melhor para a pior, pela regra em vigor."""
    v = {s: q for s, q in agora().items() if s in syms}
    p = pontos(regra(), v)
    return sorted(syms, key=lambda s: -p.get(s, -1))


def porque(sym: str, lugar: int = 0) -> str:
    q, v = agora().get(sym) or {}, None
    v = T.percentis({s: x["forca"] for s, x in agora().items()})
    pc = lambda x, s=False: T.pc(x or 0, 1, s)  # noqa: E731
    return REGRAS[regra()]["porque"].format(dist20=pc(q.get("d20")), forca=min(99, round(v.get(sym, 0))), semana=pc(q.get("r7"), True), atr=pc(q.get("atr")),
                                             mais="mais do que qualquer outra" if not lugar else "das que estão mais à frente", menos="menos do que qualquer outra" if not lugar else "das que menos abanam")


# ------------------------------------------------------------------ pôr as regras à prova
def historico(velas: dict[str, list[list]] | None = None) -> tuple[list[str], dict[str, list]]:
    """Para cada dia com preços e cada regra, o resultado de comprar nesse dia a que ela escolhia. Só com preços até esse dia."""
    velas = velas if velas is not None else {s: (D.VELAS.get(s) or {}).get("rows") or [] for s in D.CRIPTO}
    velas = {s: r for s, r in velas.items() if len(r) >= 100}
    dias = sorted({x[0] for r in velas.values() for x in r})
    pos = {d: i for i, d in enumerate(dias)}
    med: list[dict] = [{} for _ in dias]
    ret: dict[str, dict[int, float]] = {}
    for s, r in velas.items():
        c, at, ant, ret[s] = [], 0.0, None, {}
        for k, (d, _o, h, lo, f, *_x) in enumerate(r):
            c.append(f)
            tr = max(h - lo, abs(h - (ant or f)), abs(lo - (ant or f)))
            at += (tr - at) / 14 if k else tr
            ant = f
            if k < 60:
                continue
            j = c[-61:]
            med[pos[d]][s] = {"d20": _dist20(j), "forca": T.forca_cripto(j), "r7": T.ret(j, 7), "atr": at / f}
            fut = r[k + 1:k + 1 + PRAZO]
            if len(fut) == PRAZO:
                ret[s][pos[d]] = ALVO if max(x[2] for x in fut) >= f * (1 + ALVO + CUSTO) else fut[-1][4] / f - 1 - CUSTO
    out: dict[str, list] = {n: [None] * len(dias) for n in REGRAS}
    for i, v in enumerate(med):
        if len(v) < 5:
            continue
        for n in REGRAS:
            p = pontos(n, v)
            s = max(p, key=lambda x: (p[x], x))
            out[n][i] = ret[s].get(i)
    return dias, out


def compara(h: dict[str, list], atual: str, a: int, b: int) -> tuple[str, list[dict]]:
    """No período [a, b): quem ganhou, e se alguma bate a que está em vigor com folga."""
    tab = []
    base = h[atual]
    for n, r in h.items():
        v = [x for x in r[a:b] if x is not None]
        if len(v) < 0.8 * JANELA:
            continue
        bl = []
        for k in range(a, b - BLOCO + 1, BLOCO):
            q = [x - y for x, y in zip(r[k:k + BLOCO], base[k:k + BLOCO]) if x is not None and y is not None]
            if q:
                bl.append(sum(q) / len(q))
        m = sum(bl) / len(bl)
        dp = sqrt(sum((x - m) ** 2 for x in bl) / max(1, len(bl) - 1))
        t, me = (m / (dp / sqrt(len(bl))) if dp else 0.0), len(bl) // 2
        passa = n != atual and t > T_MIN and m > FOLGA and sum(bl[:me]) > 0 and sum(bl[me:]) > 0
        tab.append({"id": n, "nome": REGRAS[n]["nome"], "n": len(v), "ganhou": round(100 * sum(x > 0 for x in v) / len(v)), "media": round(100 * sum(v) / len(v), 2), "melhor": round(100 * m, 2), "passa": passa})
    ok = [x for x in tab if x["passa"]]
    return (max(ok, key=lambda x: x["melhor"])["id"] if ok else atual), sorted(tab, key=lambda x: -x["media"])


def rever(hoje: str | None = None, velas: dict | None = None) -> bool:
    """Uma revisão por semana, à segunda-feira. As que ficaram por fazer fazem-se por ordem, para o Mac e o GitHub chegarem ao mesmo."""
    m = ler()
    hoje = hoje or date.today().isoformat()
    d = date.fromisoformat(hoje)
    ultima = (d - timedelta(days=d.weekday())).isoformat()
    if m.get("vista") and m["vista"] >= ultima:
        return False
    if velas is None and (sum(len((D.VELAS.get(s) or {}).get("rows") or []) >= 300 for s in D.CRIPTO) < 0.8 * len(D.CRIPTO)):
        return False  # ainda não chegou a história toda: não se julga com metade
    dias, h = historico(velas)
    if len(dias) < JANELA + 61 + PRAZO:
        return False
    q = max(COMECO, (date.fromisoformat(m["vista"]) + timedelta(days=7)).isoformat() if m.get("vista") else COMECO)
    fez = False
    while q <= ultima:
        b = next((i for i, x in enumerate(dias) if x >= q), len(dias)) - PRAZO  # compras cujo resultado já se sabia nesse dia
        if b - JANELA >= 60:
            nova, tab = compara(h, m["regra"], b - JANELA, b)
            if tab:
                if nova != m["regra"]:
                    x, y = (next(z for z in tab if z["id"] == k) for k in (nova, m["regra"]))
                    m["trocas"] = [*m["trocas"], {"dia": q, "de": m["regra"], "para": nova, "antes": y["media"], "depois": x["media"]}][-20:]
                    m.update(regra=nova, desde=q)
                    log.info("escola: %s passa a escolher a cripto", nova)
                m.update(tabela=tab, n=m.get("n", 0) + 1, vista=q)
                fez = True
        q = (date.fromisoformat(q) + timedelta(days=7)).isoformat()
    if fez:
        D.gravar(FICHEIRO, m)
    return fez
