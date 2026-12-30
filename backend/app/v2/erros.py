"""Cada venda com perda, explicada: o que falhou, se já se repetiu e se sair foi certo.

Nada disto muda as regras sozinho. Com poucas perdas, qualquer padrão pode ser azar, e a app di-lo.
"""
from __future__ import annotations

import time
from bisect import bisect_right
from collections import Counter
from datetime import date

from . import cerebro as B
from . import dados as D
from . import diario
from . import tec as T

CAUSAS = {
    "mercado": ("O mercado caiu todo", "Quando o mercado inteiro cai, nem as boas escapam. É por isso que convém ter o dinheiro dividido e não ocupar todos os lugares no mesmo dia."),
    "noticia": ("Saiu uma má notícia", "Uma má notícia não se adivinha. O que protege é o limite de perda e não ter tudo numa só."),
    "logo": ("Caiu logo a seguir à compra", "O momento de entrada foi mau: a pausa no preço era o início de uma queda. É a falha mais normal desta regra."),
    "parou": ("Não andou", "O prazo acabou sem a subida aparecer. Sair liberta o dinheiro para uma oportunidade nova."),
    "tendencia": ("A subida acabou", "Fechou abaixo da média de 50 dias, que é o sinal de saída na cripto. A perda ficou mais pequena do que se esperasses pelo limite."),
    "custos": ("Quase empatou", "O preço mal mexeu: a perda veio dos custos de comprar e vender."),
    "propria": ("Só esta caiu", "O mercado aguentou-se e esta não. Acontece mesmo com as mais bem colocadas, e é a razão para nunca pôr tudo numa só."),
}


def _em(sym: str, dia: str) -> float | None:
    r = D.FECHOS.get(sym) or []
    k = bisect_right(r, dia, key=lambda x: x[0])
    return r[k - 1][1] if k else None


def _ma_noticia(sym: str, de: str, ate: str) -> dict | None:
    """Só se procura enquanto as notícias desses dias ainda estão guardadas."""
    from . import leitura as L
    from . import noticias as Q

    idade = (date.today() - date.fromisoformat(de)).days + 1
    try:
        nt = L.ler(sym, Q.indice(min(idade, Q.DIAS)).get(sym) or [])
    except Exception:  # noqa: BLE001
        return None
    e = next((e for e in nt["eventos"] if not e["bom"] and e["confirmada"] and de <= e["quando"][:10] <= ate), None)
    return e and {k: e[k] for k in ("frase", "fonte", "fontes", "url", "quando")}


def explicar(sym: str, entrada: float, saida: float, de: str, ate: str, motivo: str | None = None, noticia: dict | None = None) -> dict:
    cr = D.tipo(sym) == "crypto"
    ref = "BTC" if cr else "SPY"
    ret = saida / entrada - 1
    custo = B.CUSTO[D.tipo(sym)] / 100
    a, b = _em(ref, de), _em(ref, ate)
    m = b / a - 1 if a and b and sym != ref else None
    dias = max(0, (date.fromisoformat(ate) - date.fromisoformat(de)).days)
    if ret > -custo:
        k = "custos"
    elif noticia:
        k = "noticia"
    elif m is not None and m < -0.01 and m <= 0.4 * ret:
        k = "mercado"
    elif motivo == "prazo":
        k = "parou"
    elif motivo == "tendencia":
        k = "tendencia"
    elif dias <= 5:
        k = "logo"
    else:
        k = "propria"
    n, mer = B.nome(sym), "a Bitcoin" if cr else "o mercado americano"
    durou = "no próprio dia" if dias == 0 else "num dia" if dias == 1 else f"em {dias} dias"
    tx = f"{n} fez {T.pc(ret)} {durou}."
    if m is not None:
        tx += f" No mesmo tempo, {mer} fez {T.pc(m)}" + (": a queda foi de todos." if k == "mercado" else ": o problema foi só desta." if k in ("propria", "logo", "noticia") and m > 0.4 * ret else ".")
    if noticia:
        tx += f" {n} {noticia['frase']} ({noticia['fontes']} fontes)."
    px, dep = D.preco(sym), None
    if px and ate < date.today().isoformat():
        x = px / saida - 1
        dep = {"ret": round(x, 4), "certo": x <= 0.02,
               "texto": f"Sair foi certo: desde então caiu mais {T.pc(abs(x), sinal=False)}." if x < -0.02 else f"Desta vez sair custou: desde então subiu {T.pc(x, sinal=False)}." if x > 0.02 else "Desde então o preço quase não mexeu."}
    return {"sym": sym, "nome": n, "classe": "crypto" if cr else "stock", "de": de, "ate": ate, "dias": dias, "ret": round(ret, 4), "mercado": None if m is None else round(m, 4), "causa": k, "titulo": CAUSAS[k][0], "texto": tx,
            "licao": CAUSAS[k][1], "depois": dep, "noticia": noticia}


def anotar(a: dict) -> None:
    """Na hora da venda guarda-se a má notícia, porque as notícias antigas são apagadas ao fim de uns dias."""
    if not a["aberta"] and "noticia" not in a and diario.ganho(a) < 0:
        a["noticia"] = _ma_noticia(a["sym"], a["dia"], a["saiu"])


def lista(ops: list[dict]) -> dict:
    """As perdas da simulação e as tuas, da mais recente para a mais antiga, com o que se repete."""
    v, ganhos = [], 0
    for a in diario.ler()["apostas"]:
        if a["decisao"] != "comprar" or a["aberta"]:
            continue
        g = diario.ganho(a)
        if g >= 0:
            ganhos += 1
            continue
        v.append({**explicar(a["sym"], a["entrada"], a["saida"], a["dia"], a["saiu"], a["motivo"], a.get("noticia")), "id": a["id"], "quem": "app", "euros": round(g, 2)})
    for o in ops:
        if not o.get("closed_at") or not o.get("exit_price"):
            continue
        sym = o["symbol"]
        if (o.get("pl") or 0) >= 0:
            ganhos += o["closed_at"][:10] >= diario.INICIO
            continue
        de, ate = (o.get("opened_at") or o["closed_at"])[:10], o["closed_at"][:10]
        v.append({**explicar(sym, o["entry"], o["exit_price"], de, ate, None, _noticia_op(o["id"], sym, de, ate)), "id": str(o["id"]), "quem": "tu", "euros": o["pl"]})
    v.sort(key=lambda x: (x["ate"], x["de"]))
    ja: Counter = Counter()
    for x in v:
        ja[x["causa"]] += 1
        x["vez"] = ja[x["causa"]]
    novas = [x for x in v if x["ate"] >= diario.INICIO]
    n, c = len(novas), Counter(x["causa"] for x in novas)
    if not n:
        pad = "Ainda não houve nenhuma venda com perda desde 24 de dezembro. Quando houver, explico aqui o que falhou."
    elif n < 5:
        pad = f"{'Houve uma perda' if n == 1 else f'Houve {n} perdas'}. São poucas para falar em padrão: preciso de pelo menos 5."
    else:
        k, q = c.most_common(1)[0]
        pad = f"{q} das {n} perdas têm a mesma causa: {CAUSAS[k][0].lower()}. {CAUSAS[k][1]}" if q / n >= 0.5 else f"As {n} perdas têm causas diferentes. Não há um erro que se repita."
    d = [x for x in novas if x["depois"]]
    return {"perdas": v[::-1], "n": n, "ganhos": ganhos, "padrao": pad, "causas": [{"causa": k, "titulo": CAUSAS[k][0], "n": q} for k, q in c.most_common()],
            "sair_certo": {"n": len(d), "certas": sum(x["depois"]["certo"] for x in d)} if d else None}


_ops: dict = {}


def _noticia_op(i, sym: str, de: str, ate: str) -> dict | None:
    if i in _ops and time.time() - _ops[i][0] < 3600:
        return _ops[i][1]
    r = _ma_noticia(sym, de, ate) if (date.today() - date.fromisoformat(ate)).days <= 4 else None
    _ops[i] = (time.time(), r)
    return r
