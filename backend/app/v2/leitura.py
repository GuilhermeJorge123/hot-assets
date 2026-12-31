"""Lê as notícias de um ativo: que aconteceu, se é bom ou mau, quem o diz, há quanto tempo e se o preço já reagiu.

O texto das notícias é tratado sempre como dados: serve para reconhecer acontecimentos, nunca para dar ordens à app.
"""
from __future__ import annotations

import re
from functools import lru_cache

from ..models import utcnow
from ..services.news import credibility
from . import acontece as A
from . import dados as D
from . import noticias as Q
from . import tec as T

GRAVES = A.GRAVES
_evento = lru_cache(maxsize=60000)(A.evento)
MACHINE = re.compile(r"\b(marketbeat|zacks|simply wall|stocktitan|tipranks|gurufocus|etf daily|defense world|insider monkey|stocktwits|benzinga insights|wall street zen|tikr|trefis|247wallst|24/7 wall|motley|smartkarma|ad hoc news|kalkine)\b", re.I)


def evento(titulo: str, sym: str, outros=()) -> tuple[str, float, int] | None:
    return _evento(titulo, sym, tuple(outros), sym in D.CRIPTO)


def indice(s=None, dias: float = 4) -> dict[str, list]:
    """Todas as notícias úteis dos últimos dias, arrumadas por ativo."""
    return Q.indice(dias)


def frase(lab: str, sym: str) -> str:
    return A.FRASES.get(lab, ("", ""))[1 if sym in D.CRIPTO else 0]


def ler(sym: str, arts: list) -> dict:
    """Junta as notícias repetidas em acontecimentos e mede o tom de −1 (muito mau) a +1 (muito bom)."""
    ev: dict[str, dict] = {}
    agora = utcnow()
    for a in arts:
        g = evento(a.title, sym, getattr(a, "tickers", None) or ())
        if not g or not frase(g[0], sym):
            continue
        lab, imp, dr = g
        h = max(0.0, (agora - a.published_at).total_seconds() / 3600)
        cred = credibility(a.publisher) * (0.5 if MACHINE.search(a.publisher or "") else 1)
        e = ev.setdefault(lab, {"dir": dr, "peso": 0.0, "fontes": set(), "textos": set(), "n": 0, "h": h, "melhor": None})
        e["peso"] = max(e["peso"], cred * imp * 0.5 ** (h / 48))  # o mesmo acontecimento repetido em 20 sites conta uma vez
        e["fontes"].add((a.publisher or "").lower())
        e["textos"].add(" ".join(re.sub(r"[^a-z0-9 ]", "", a.title.lower()).split()[:7]))  # cópias da mesma agência
        e["n"] += 1
        e["h"] = min(e["h"], h)
        if e["melhor"] is None or cred > e["melhor"][0]:
            e["melhor"] = (cred, a, imp)
    for x, y in A.OPOSTOS:
        if x in ev and y in ev:
            f = lambda k: ev[k]["peso"] * min(len(ev[k]["fontes"]), len(ev[k]["textos"]))  # noqa: E731
            ev.pop(y if f(x) >= f(y) else x)
    evs, tom, tot = [], 0.0, 0.0
    for lab, e in ev.items():
        k = min(len(e["fontes"]), len(e["textos"]))
        conf = min(1.0, 0.45 + 0.2 * (k - 1))  # uma só fonte vale menos de metade
        tom += e["dir"] * e["peso"] * conf
        tot += e["peso"]
        a = e["melhor"][1]
        evs.append({"frase": frase(lab, sym), "acontecimento": lab, "bom": e["dir"] > 0, "forca": round(e["melhor"][2] * conf, 2), "fontes": k, "n": e["n"],
                    "ha_horas": round(e["h"], 1), "titulo": a.title, "fonte": a.publisher, "url": a.url, "quando": a.published_at.isoformat() + "Z", "confirmada": k >= 2})
    evs.sort(key=lambda x: x["forca"] * (1 + 0.2 * x["fontes"]) * 0.5 ** (x["ha_horas"] / 48), reverse=True)
    grave = next((e for e in evs if not e["bom"] and e["forca"] >= 0.35 and e["confirmada"] and e["ha_horas"] < 72 and e["acontecimento"] in GRAVES), None)
    return {"tom": round(max(-1, min(1, tom / (tot + 0.5))), 2) if tot else 0.0, "n": len(arts), "fontes": len({a.publisher for a in arts}), "eventos": evs[:6], "grave": grave,
            "boas": sum(e["bom"] for e in evs), "mas": sum(not e["bom"] for e in evs),
            "recentes": [{"titulo": a.title, "fonte": a.publisher, "url": a.url, "quando": a.published_at.isoformat() + "Z"} for a in arts[:8]]}


def ja_no_preco(sym: str, nt: dict) -> str | None:
    """Uma boa notícia que o mercado já pagou vale pouco: compara o preço com a oscilação normal."""
    e = (nt.get("eventos") or [None])[0]
    c = D.serie(sym)
    if not e or len(c) < 30:
        return None
    r, a = T.ret(c, 3), T.atr_fechos(c)
    if not a or r is None:
        return None
    if e["bom"] and r > 2 * a:
        return f"O preço já subiu {T.pc(r, sinal=False)} em três dias: boa parte desta notícia já está paga."
    if not e["bom"] and r < -2 * a:
        return f"O preço já caiu {T.pc(-r, sinal=False)} em três dias: o mercado já reagiu a esta notícia."
    if e["bom"] and r < 0:
        return "Apesar da boa notícia, o preço não subiu nos últimos três dias."
    return "O preço ainda pouco se mexeu com isto."


def ao_vivo(nome, horas: float = 48, limite: int = 160) -> list[dict]:
    """As notícias com peso, ditas em português e juntas por acontecimento: uma linha por assunto, não por site."""
    g: dict[tuple, dict] = {}
    for a in Q.recentes(horas):
        for s in dict.fromkeys("GOOGL" if t == "GOOG" else t for t in a.tickers):
            e = evento(a.title, s, a.tickers)
            if not e or not frase(e[0], s):
                continue
            cr = credibility(a.publisher) * (0.5 if MACHINE.search(a.publisher or "") else 1)
            x = g.setdefault((s, e[0]), {"sym": s, "cripto": s in D.CRIPTO, "acontecimento": e[0], "bom": e[2] > 0, "peso": e[1], "fontes": set(), "arts": [], "em": a.published_at})
            x["fontes"].add(a.publisher)
            x["arts"].append((cr, a))
    for s in {k[0] for k in g}:
        for x, y in A.OPOSTOS:
            if (s, x) in g and (s, y) in g:
                f = lambda k: (len(g[k]["fontes"]), g[k]["em"])  # noqa: E731
                g.pop((s, y) if f((s, x)) >= f((s, y)) else (s, x))
    out = []
    for x in g.values():
        x["arts"].sort(key=lambda z: -z[0])
        m = x["arts"][0][1]
        n = nome(x["sym"])
        out.append({"sym": x["sym"], "nome": n, "cripto": x["cripto"], "bom": x["bom"], "peso": x["peso"], "acontecimento": x["acontecimento"], "texto": f"{n} {frase(x['acontecimento'], x['sym'])}.",
                    "fontes": len(x["fontes"]), "quando": x["em"].isoformat() + "Z", "titulo": m.title, "fonte": m.publisher, "url": m.url,
                    "outras": [{"titulo": a.title, "fonte": a.publisher, "url": a.url, "quando": a.published_at.isoformat() + "Z"} for _, a in x["arts"][1:4]]})
    out.sort(key=lambda z: z["quando"], reverse=True)
    visto: set = set()  # duas classes de ações da mesma empresa são o mesmo acontecimento
    out = [z for z in out if not ((z["nome"], z["acontecimento"]) in visto or visto.add((z["nome"], z["acontecimento"])))]
    return out[:limite]
