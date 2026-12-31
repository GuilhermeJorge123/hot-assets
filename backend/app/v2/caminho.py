"""Onde vai cada investimento e o que costuma acontecer a partir daí.

A probabilidade não é um palpite: é a percentagem de compras iguais do passado que, estando neste ponto do caminho e com este tempo gasto,
acabaram com lucro depois dos custos (33 mil compras de ações desde 2007 e 7 mil de cripto desde 2018).
- Ações: aprendida até 2017 e confirmada de 2018 em diante, o erro médio foi de 2 a 3 pontos em 100.
- Cripto: só anos desde meados de 2022, os mais difíceis. O erro médio foi de 8 a 10 pontos, por isso a app chama-lhe estimativa fraca.
"""
from __future__ import annotations

import json
from datetime import date

from . import cerebro as B
from . import dados as D
from . import tec as T

TAB = json.loads((D.HERE / "caminho.json").read_text(encoding="utf-8"))
CENTROS = [-0.9, -0.7, -0.5, -0.3, -0.1, 0.1, 0.3, 0.5, 0.7, 0.9]


def posicao(entrada: float, preco: float, alvo: float, limite: float) -> float:
    """−1 no limite de perda, 0 na compra, 1 no preço de venda."""
    x = (preco - entrada) / (alvo - entrada) if preco >= entrada else (preco - entrada) / (entrada - limite) if entrada > limite else -1.0
    return max(-1.0, min(1.0, x))


def _entre(v: list, x: float) -> float:
    if x <= CENTROS[0]:
        return v[0] * max(0.0, (x + 1) / 0.1) if v[0] is not None else 0.0
    if x >= CENTROS[-1]:
        return v[-1] + (1 - v[-1]) * min(1.0, (x - 0.9) / 0.1)
    i = min(8, int((x + 0.9) / 0.2))
    f = (x - CENTROS[i]) / 0.2
    return v[i] * (1 - f) + v[i + 1] * f


def chance(classe: str, pos: float, usado: float, modo: str | None = None) -> dict:
    """(em 100, quantos casos, sessões que costumam faltar) para esta posição e esta parte do prazo já gasta."""
    t = TAB[classe][modo or B.modo()]
    q = max(0.0, min(3.0, usado * 4 - 0.5))
    a, f = int(q), q - int(q)
    b = min(3, a + 1)
    p = _entre(t["p"][a], pos) * (1 - f) + _entre(t["p"][b], pos) * f
    i = max(0, min(9, int((pos + 1) * 5)))
    k = min(3, int(max(0.0, min(0.999, usado)) * 4))
    return {"em100": round(p * 100), "casos": t["n"][k][i], "faltam": t["falta"][k][i], "fraca": classe == "crypto"}


def so_lucro(f: dict) -> dict:
    """Sem limite nem prazo, a tabela do passado não se aplica: não se mostra uma probabilidade que não foi medida para este ponto."""
    return {**f, "chance": None, "so_lucro": True, "estado": "vender" if f["preco"] >= f["alvo"] else "novo" if f["ha_dias"] <= 1 and abs(f["pos"]) < 0.25 else "espera" if f["ganho"] < 0 else "bem"}


def _dias(de: str, ate: str) -> int:
    return max(0, (date.fromisoformat(ate) - date.fromisoformat(de)).days)


def investimento(sym: str, euros: float, entrada: float, alvo: float, limite: float | None, dia: str, ate: str | None, preco: float | None = None, acerto: int | None = None) -> dict:
    """Tudo o que é preciso para perceber um investimento de uma só vez, já com os custos de comprar e vender."""
    cr = D.tipo(sym) == "crypto"
    cl, hoje = "crypto" if cr else "stock", date.today().isoformat()
    px = preco or D.preco(sym) or entrada
    custo = B.CUSTO[D.tipo(sym)] / 100
    vale = lambda p: euros * (p / entrada - custo)  # noqa: E731
    m50 = T.media(D.serie(sym), 50) if cr else None
    sai = max(limite or 0, m50) if cr and m50 and limite and m50 < px else limite  # na cripto, a saída sobe com a média de 50 dias
    lim = limite if limite and limite < entrada else entrada * 0.8
    total = _dias(dia, ate) if ate else 56
    usado = min(1.0, _dias(dia, hoje) / total) if total else 1.0
    pos = posicao(entrada, px, alvo, lim)
    mod = "lucro" if alvo / entrada - 1 > 0.075 else "certo"  # cada compra compara-se com as que tinham um alvo parecido
    c = chance(cl, pos, usado, mod)
    base = chance(cl, 0.0, 0.0, mod)["em100"]
    prev = D.sessoes(hoje, c["faltam"], cr) if c["faltam"] and ate else None
    if prev and ate and prev > ate:
        prev = ate
    est = "vender" if px >= alvo else "sair" if sai and px <= sai else "novo" if _dias(dia, hoje) <= 1 and abs(pos) < 0.1 else "bem" if c["em100"] >= base + 9 else "mal" if c["em100"] <= base - 14 else "normal"
    if est == "novo" and acerto:  # acabada de comprar: o número é o mesmo que a app mostrou ao aconselhá-la
        c, base = {**c, "em100": acerto}, acerto
    r = [x for x in D.FECHOS.get(sym) or [] if x[0] >= dia]
    antes = [x for x in D.FECHOS.get(sym) or [] if x[0] < dia][-25:]
    return {"posto": round(euros, 2), "vale": round(vale(px), 2), "ganho": round(vale(px) - euros, 2), "ganho_pct": round((vale(px) / euros - 1) * 100, 2), "entrada": entrada, "preco": px, "alvo": alvo, "limite": sai,
            "se_alvo": round(vale(alvo) - euros, 2), "se_limite": round(vale(sai) - euros, 2) if sai else None, "falta_alvo": round(alvo / px - 1, 4), "falta_limite": round(1 - sai / px, 4) if sai else None,
            "pos": round(pos, 3), "usado": round(usado, 3), "chance": c["em100"], "casos": c["casos"], "fraca": c["fraca"], "chance_no_inicio": base, "dia": dia, "ate": ate, "previsto": prev, "ha_dias": _dias(dia, hoje),
            "faltam_dias": _dias(hoje, ate) if ate else None, "estado": est, "linha": [*antes, *r][-90:], "compra_i": len(antes)}
