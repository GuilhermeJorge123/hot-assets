"""O Plano: dizes quanto queres investir e a app diz em quê, a que preço vendes se subir e a que preço sais se descer.

O valor decide quanto vai para cada compra e quanto se ganha ou perde em euros. As percentagens não dependem do valor: os custos das duas
corretoras são em percentagem, por isso a melhor percentagem é a mesma com 100 € ou com 10 000 €. Dependem é do que o ativo costuma mexer.
"""
from __future__ import annotations

from datetime import date

from . import cerebro as B
from . import dados as D

MIN_PARTE = 50  # menos do que isto por compra não vale a pena dividir


def opcoes(a: dict) -> list[dict]:
    """Para cada percentagem de venda, o que aconteceu no passado a compras iguais em ativos que mexem parecido."""
    v = B.parecidas(a["tipo"], a["atr"], bool(a.get("contra")))
    if a.get("acerto") is None or not v:
        return v
    # o conselho já disse quanto espera desta compra: as outras percentagens acompanham, para o mesmo ativo não ter dois números
    from math import exp, log

    rec, L = min(v, key=lambda o: abs(o["alvo"] - a["plano"]["alvo_pct"])), lambda x: log(max(1, min(99, x)) / (100 - max(1, min(99, x))))
    d, m = L(a["prova"]["ganhou"]) - L(rec["ganhou"]), a["prova"]["media"] - rec["media"]
    return [{**o, "ganhou": a["prova"]["ganhou"] if o is rec else round(100 / (1 + exp(-(L(o["ganhou"]) + d)))), "media": round(o["media"] + m, 2), "dias": round(a["prova"]["dias"]) if o is rec else o["dias"]} for o in v]


def _linha(a: dict, euros: float, pct: float | None) -> dict:
    pl, custo, cr = a["plano"], a["plano"]["custo"] / 100, a["tipo"] == "crypto"
    base = a["preco"]
    if a["decisao"] != "comprar" and a["gatilho"] and a["gatilho"].get("preco") and a["gatilho"]["sym"] == a["sym"]:
        base = (a.get("ordem") or a["gatilho"])["preco"]  # ainda não é compra: as contas fazem-se com o preço a que passará a ser
    op = opcoes(a)
    alvo = pct if pct and any(abs(o["alvo"] - pct) < 1e-9 for o in op) else pl["alvo_pct"]
    perto = min(op, key=lambda o: abs(o["alvo"] - alvo)) if op else None
    limite = pl["limite_pct"]
    rec = abs(alvo - pl["alvo_pct"]) < 0.004 or not perto  # a percentagem recomendada usa os números da análise
    dias, chance = (a["prova"]["dias"], a["prova"]["ganhou"]) if rec else (perto["dias"], perto["ganhou"])
    return {"sym": a["sym"], "nome": a["nome"], "tipo": a["tipo"], "nota": a["nota"], "decisao": a["decisao"], "agora": a["preco"], "entrada": base, "euros": round(euros, 2), "quantidade": euros * (D.eurusd() or 1) / base,
            "alvo_pct": alvo, "alvo": base * (1 + alvo), "ganho": round(euros * (alvo - custo), 2), "limite_pct": limite, "limite": base * (1 + limite), "perda": round(euros * (limite - custo), 2), "movel": cr, "so_lucro": cr, "contra": bool(a.get("contra")), "escolha": a.get("escolha"), "espera": {k: abs(B.espera(bool(a.get("contra")), (a.get("escolha") or {}).get("lugar", 1) - 1)[k]) for k in ("dias30", "dias180", "presas")} if cr else None,
            "chance": chance, "dias": dias, "previsto": D.sessoes(date.today().isoformat(), max(1, round(dias)), cr), "ate": pl["ate"],
            "opcoes": [{**o, "ganho": round(euros * (o["alvo"] - custo), 2)} for o in op], "recomendado": pl["alvo_pct"], "atr": a["atr"],
            "falta": [c["nome"] for c in a["condicoes"] if not c["ok"]], "gatilho": (a["gatilho"] or {}).get("texto"), "onde": "Revolut X" if cr else "Trading 212", "custo": round(euros * custo, 2), "ordem": a.get("ordem")}


def longo() -> list[dict]:
    """Para meses ou anos não se escolhe a mais forte da semana: nos testes, isso perdeu. O que resultou foi comprar o conjunto e esperar."""
    from ..services.etfs import ucits_of

    out = []
    for cl, x in B.PROVAS["longo"].items():
        eu = ucits_of(x["sym"]) if cl == "stock" else None
        out.append({"tipo": cl, "sym": x["sym"], "nome": B.nome(x["sym"]) if cl == "crypto" else "Um fundo com as 500 maiores empresas americanas", "comprar": (eu or x["sym"]).split(".")[0], "onde": "Revolut X" if cl == "crypto" else "Trading 212", "desde": x["desde"], "preco": D.preco(x["sym"]) if cl == "crypto" else None, "prazos": x["prazos"]})
    return out


def fazer(lista: list[dict], valor: float, onde: str = "tudo", partes: int = 1, pct: float | None = None, sym: str | None = None) -> dict:
    """O melhor investimento para este valor. `lista` vem ordenada pela nota."""
    v = [x for x in lista if onde == "tudo" or (x["tipo"] == "crypto") == (onde == "cripto")]
    if sym:
        v = [x for x in lista if x["sym"] == sym]
    v = B.ordenar(v)  # a mesma ordem do ecrã Agora: a melhor é sempre a mesma
    compras = [x for x in v if x["decisao"] == "comprar"]
    cabem = max(1, min(partes, int(valor // MIN_PARTE) or 1))
    esc = compras[:cabem] if not sym else compras[:1]
    parte = valor / (cabem if not sym else 1)
    linhas = [_linha(x, parte, pct if len(esc) == 1 else None) for x in esc]
    perto = [_linha(x, valor, pct if i == 0 else None) for i, x in enumerate([x for x in v if x["decisao"] == "esperar"][:3])] if not esc else []
    if sym and not esc and not perto and v:
        perto = [_linha(v[0], valor, pct)]
    cl = "crypto" if (esc or v) and (esc or v)[0]["tipo"] == "crypto" else "stock"
    d = B.PROVAS["dividir"][cl]
    return {"valor": valor, "onde": onde, "partes": partes, "cabem": cabem, "compras": linhas, "sobra": round(valor - parte * len(linhas), 2) if linhas else valor, "ha": len(compras), "perto": perto,
            "ganho": round(sum(x["ganho"] for x in linhas), 2), "perda": round(sum(x["perda"] for x in linhas), 2), "dividir": {k: d[k]["queda"] for k in ("1", "2", "3", "5")}, "modo": B.modo(), "longo": longo()}
