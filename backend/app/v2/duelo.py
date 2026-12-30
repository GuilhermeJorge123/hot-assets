"""Tu contra a app: para cada compra tua, o que a app dizia nesse dia e o que teria acontecido se a seguisses.

As decisões de dias passados são refeitas com a mesma regra e só com os preços conhecidos até esse dia (sem notícias, que já não existem).
Com poucas compras a diferença pode ser sorte, e a app di-lo.
"""
from __future__ import annotations

import asyncio
from bisect import bisect_right
from datetime import date

from . import cerebro as B
from . import dados as D
from . import diario
from . import tec as T

FICHEIRO = "duelo.json"
POUCAS = 10


def _sessao(sym: str, dia: str) -> str | None:
    """O último dia com preços até à data da compra: num sábado, conta a sexta."""
    r = D.FECHOS.get(sym) or []
    k = bisect_right(r, dia, key=lambda x: x[0])
    return r[k - 1][0] if k else None


async def _app(dia: str, classe: str) -> dict | None:
    """O que a app teria comprado nesse dia, e como corre ou acabou."""
    g = D.ler(FICHEIRO) or {}
    ch = f"{dia}:{classe}:{B.modo()}"
    if ch in g and (g[ch] is None or not g[ch]["aberta"]):
        return g[ch]
    a = next((x for x in sorted(diario.ler()["apostas"], key=lambda x: x["decisao"] != "comprar") if x["dia"] == dia and x["classe"] == classe), None)
    if not a:
        e = await asyncio.to_thread(diario.escolher, dia, classe)
        if not e:
            return None
        if classe == "stock" and not D.travado():
            await D.velas_acao(e["sym"], max_age=6 * 3600)
        atr = T.atr_pct([r for r in (D.VELAS.get(e["sym"]) or {}).get("rows") or [] if r[0] <= dia])
        if not atr:
            return None
        a = diario._aposta(classe, e["sym"], dia, "recalculado", e["decisao"], e["nota"], e["preco"], atr, e["m50"])
        diario.conferir(a)
    r = {"sym": a["sym"], "nome": a["nome"], "decisao": a["decisao"], "ret": round(diario.ganho(a) / diario.VALOR, 4) if a["decisao"] == "comprar" else 0.0, "aberta": a["aberta"] and a["decisao"] == "comprar"}
    if not r["aberta"] and dia < date.today().isoformat():
        g[ch] = r
        D.gravar(FICHEIRO, g)
    return r


async def ver(compras: list[dict]) -> dict:
    """`compras`: {sym, dia, ret (já com custos), aberta}. Tudo em percentagem, porque os valores não dizem quem escolhe melhor."""
    linhas = []
    for c in sorted(compras, key=lambda x: x["dia"], reverse=True)[:40]:
        cl = "crypto" if c["sym"] in D.CRIPTO else "stock"
        ref = _sessao("BTC" if cl == "crypto" else "SPY", c["dia"])
        if not ref or c["sym"] not in D.FECHOS:
            continue
        try:
            passa = (await asyncio.to_thread(diario.escolher, ref, cl, True)) or []
            a = await _app(ref, cl)
        except Exception:  # noqa: BLE001
            continue
        if not a:
            continue
        seguiu = c["sym"] in passa or c["sym"] == a["sym"] and a["decisao"] == "comprar"
        linhas.append({"sym": c["sym"], "nome": B.nome(c["sym"]), "classe": cl, "dia": c["dia"], "tu": c["ret"], "aberta": c["aberta"], "seguiu": seguiu, "app": a,
                       "texto": "Era compra para a app nesse dia." if seguiu else f"Nesse dia a app comprava {a['nome']}." if a["decisao"] == "comprar" else "Nesse dia a app dizia para esperar."})
    m = lambda v: round(sum(v) / len(v), 4) if v else None  # noqa: E731
    seg, nao = [x["tu"] for x in linhas if x["seguiu"]], [x["tu"] for x in linhas if not x["seguiu"]]
    tu, app = m([x["tu"] for x in linhas]), m([x["app"]["ret"] for x in linhas])
    n = len(linhas)
    if not n:
        tx = "Quando registares compras tuas, comparo-as aqui com o que a app dizia no mesmo dia."
    else:
        d = tu - app
        tx = ("Tu e a app estão empatados" if abs(d) < 0.002 else f"{'Tu estás' if d > 0 else 'A app está'} à frente") + f": em média, as tuas compras {'dão' if n > 1 else 'dá'} {T.pc(tu)} e seguir a app nos mesmos dias {'dava' if n else ''} {T.pc(app)}."
        if n == 1:
            tx = f"Só há uma compra para comparar: a tua dá {T.pc(tu)} e seguir a app nesse dia dava {T.pc(app)}."
        if n < POUCAS:
            tx += f" {'É' if n == 1 else 'São'} {'uma' if n == 1 else n} em {POUCAS} para se poder tirar uma conclusão: até lá, pode ser sorte."
    return {"linhas": linhas, "n": n, "tu": tu, "app": app, "seguiste": {"n": len(seg), "ret": m(seg)}, "por_ti": {"n": len(nao), "ret": m(nao)}, "texto": tx, "faltam": max(0, POUCAS - n)}


# ------------------------------------------------------------------ as datas do IRS
def um_ano(dia) -> dict | None:
    """O dia em que uma moeda faz 365 dias contigo."""
    if not dia:
        return None
    from datetime import timedelta

    q = date.fromisoformat(str(dia)[:10]) + timedelta(days=365)
    f = (q - date.today()).days
    return {"dia": q.isoformat(), "faltam": max(0, f), "feito": f <= 0}
