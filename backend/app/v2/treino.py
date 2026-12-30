"""Conta de treino: um robô com dinheiro a fingir que segue à letra as decisões da app, a preços reais e com custos.

Serve para provar (ou desmentir) a app antes de lá pores dinheiro. Nunca dá ordens a sério a corretora nenhuma.
5 000 € para ações (5 lugares) e 5 000 € para cripto (3 lugares): a mesma importância.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from . import cerebro as B
from . import dados as D
from . import tec as T

FICHEIRO = "treino.json"


def ler() -> dict:
    t = D.ler(FICHEIRO)
    if not t.get("inicio"):
        t = {"inicio": D.agora(), "contas": {k: {"livre": 5000.0, "posicoes": [], "fechadas": []} for k in ("stock", "crypto")}, "curva": []}
    return t


def _vale(p: dict) -> float:
    px = D.preco(p["sym"]) or p["entrada"]
    return p["qtd"] * px


def _vende(c: dict, p: dict, preco: float, motivo: str) -> None:
    custo = B.CUSTO[D.tipo(p["sym"])] / 200
    got = p["qtd"] * preco * (1 - custo)
    c["livre"] += got
    c["fechadas"].append({**p, "saida": preco, "quando_saida": D.agora(), "motivo": motivo, "ganho": round(got - p["posto"], 2), "ganho_pct": round((got / p["posto"] - 1) * 100, 2)})
    del c["fechadas"][:-200]


def passo(lista: list[dict], bolsa_aberta: bool) -> dict:
    t = ler()
    hoje = date.today().isoformat()
    por = {x["sym"]: x for x in lista}
    for k, c in t["contas"].items():
        cr = k == "crypto"
        if cr or bolsa_aberta:
            fica = []
            for p in c["posicoes"]:
                px = D.preco(p["sym"])
                if not px:
                    fica.append(p)
                    continue
                f = D.FECHOS.get(p["sym"]) or []
                ontem = [x[1] for x in f[:-1]]
                if px >= p["alvo"]:
                    _vende(c, p, px, "chegou ao alvo")
                elif not cr and px <= p["limite"]:
                    _vende(c, p, px, "bateu no limite de perda")
                elif cr and f[-2][0] >= p["dia"] and ontem[-1] < (T.media(ontem, 50) or 0):
                    _vende(c, p, px, "perdeu a tendência de subida")
                elif hoje >= p["ate"]:
                    _vende(c, p, px, "acabou o prazo")
                else:
                    fica.append(p)
            c["posicoes"] = fica
            total = c["livre"] + sum(_vale(p) for p in c["posicoes"])
            n = B.LUGARES[k]
            tem = {p["sym"] for p in c["posicoes"]} | {x["sym"] for x in c["fechadas"] if x["quando_saida"][:10] == hoje}
            for a in lista:
                if len(c["posicoes"]) >= n:
                    break
                if a["decisao"] != "comprar" or (a["tipo"] == "crypto") != cr or a["sym"] in tem or not a["atr_certo"]:
                    continue
                q = min(c["livre"], total / n)
                if q < total / n * 0.3:
                    break
                px = a["preco"]
                c["livre"] -= q
                c["posicoes"].append({"sym": a["sym"], "nome": a["nome"], "entrada": px, "qtd": q * (1 - B.CUSTO[a["tipo"]] / 200) / px, "posto": round(q, 2),
                                      "alvo": a["plano"]["alvo"], "limite": a["plano"]["limite"], "ate": a["plano"]["ate"], "dia": hoje, "quando": D.agora(), "nota": a["nota"]})
        for p in c["posicoes"]:
            if p["sym"] in por and cr and por[p["sym"]]["preco"] > por[p["sym"]]["plano"]["limite"]:
                p["limite"] = por[p["sym"]]["plano"]["limite"]  # na cripto o limite sobe com a média de 50 dias
    v = {k: round(c["livre"] + sum(_vale(p) for p in c["posicoes"]), 2) for k, c in t["contas"].items()}
    ponto = [hoje, v["stock"], v["crypto"]]
    if t["curva"] and t["curva"][-1][0] == hoje:
        t["curva"][-1] = ponto
    else:
        t["curva"].append(ponto)
    D.gravar(FICHEIRO, t)
    return t


def vista() -> dict:
    t = ler()
    out = {"inicio": t["inicio"], "curva": t["curva"], "contas": {}}
    for k, c in t["contas"].items():
        v = c["livre"] + sum(_vale(p) for p in c["posicoes"])
        fe = c["fechadas"]
        out["contas"][k] = {"valor": round(v, 2), "livre": round(c["livre"], 2), "ganho_pct": round((v / 5000 - 1) * 100, 2), "lugares": B.LUGARES[k],
                            "posicoes": [{**p, "preco": D.preco(p["sym"]), "ganho_pct": round((_vale(p) / p["posto"] - 1) * 100, 2), "ganho": round(_vale(p) - p["posto"], 2)} for p in c["posicoes"]],
                            "fechadas": fe[-20:][::-1], "vendas": len(fe), "com_lucro": sum(x["ganho"] > 0 for x in fe)}
    out["total"] = round(sum(c["valor"] for c in out["contas"].values()), 2)
    out["dias"] = (datetime.now(timezone.utc) - datetime.fromisoformat(t["inicio"])).days
    return out
