"""O conselho: um grupo de especialistas, cada um só olha para uma coisa, e um coordenador que junta as opiniões pelo peso que cada um provou ter.

- Os especialistas de preço foram postos à prova em 27 930 compras do passado (2006 a 2026). O peso de cada um não foi escolhido à mão: saiu
  daí. Alguns contam ao contrário do que se espera (estar longe do máximo do ano, por exemplo, ajuda).
- Os de notícias, mundo, empresa e calendário não se podem testar no passado sem batota. Entram em estágio, com peso zero, e a app vai
  medindo se acertam. Só ganham peso se os resultados o mostrarem.
- Todos os dias a app guarda o que cada um disse de cada candidata, espera pelo desfecho e acerta os pesos (regressão logística atualizada
  caso a caso). É assim que melhora sozinha.
- Nas ações, a probabilidade que sai daqui bate certo com o que aconteceu, e quando passa o limiar há uma "escolha forte". Nas criptos,
  juntar especialistas não fez melhor do que a regra da `escola`: aí dão opinião, aprendem, mas não mandam.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from math import exp, isfinite, log, tanh

from . import dados as D
from . import tec as T

log_ = logging.getLogger(__name__)
FICHEIRO = "conselho.json"
BASE = json.loads((D.HERE / "conselho_base.json").read_text(encoding="utf-8"))
FORTE = BASE["stock"]["forte"]
ALVO = {"stock": 0.03, "crypto": 0.03}
CUSTO = {"stock": 0.0035, "crypto": 0.002}
PRAZO = 30
TIPO = {"stock": "stock", "crypto": "crypto"}

#        id: (nome, no que se foca)
QUEM = {
    "tendencia": ("Tendência", "A direção de fundo: o preço face às médias de 50 e 200 dias"),
    "forca": ("Força", "Quem ganha a quem, já a descontar a agitação"),
    "folego": ("Fôlego", "Os últimos três meses, comparados com os outros"),
    "mes": ("Último mês", "As últimas quatro semanas, comparadas com as outras"),
    "saldo": ("Saldo", "Se o preço caiu depressa demais em poucos dias"),
    "semana": ("Semana", "O tamanho da queda da semana face ao que é normal nela"),
    "calma": ("Calma", "Quanto abana num dia normal"),
    "topo": ("Topo", "A distância ao ponto mais alto do ano"),
    "volume": ("Dinheiro", "Se está a entrar mais dinheiro do que o costume"),
    "mercado": ("Mercado", "Para onde vai o mercado inteiro"),
    "susto": ("Susto", "Se o mercado acabou de cair de repente"),
    "medo": ("Medo", "Quanto medo há nos investidores"),
    "largura": ("Companhia", "Quantas das outras também estão a subir"),
    "noticias": ("Notícias", "O que saiu nos últimos quatro dias e em quantas fontes"),
    "mundo": ("Mundo", "Juros, guerras, tarifas e política"),
    "empresa": ("Contas", "Se a empresa cresce, ganha dinheiro e quanto deve"),
    "agenda": ("Calendário", "Resultados e datas marcadas que podem mexer no preço"),
}
PRECO = {"stock": BASE["stock"]["nomes"], "crypto": ["tendencia", "forca", "folego", "saldo", "semana", "calma", "topo", "volume", "mercado", "susto", "medo", "largura"]}
ESTAGIO = {"stock": ["noticias", "mundo", "empresa", "agenda"], "crypto": ["noticias", "mundo"]}
TODOS = {c: [*PRECO[c], *ESTAGIO[c]] for c in ("stock", "crypto")}
FIRME = 400.0  # quanta prova é preciso para mexer no peso de quem está em estágio
CONTA = {"stock": 1.0, "crypto": 0.1}  # as moedas mexem-se todas juntas: 22 casos no mesmo dia valem por dois ou três
MOSTRA = 0.04  # abaixo disto, um peso ainda não muda nada que se veja
_mem: dict = {}
_campo: dict = {}


# ------------------------------------------------------------------ o que se sabe
def _novo(cl: str) -> dict:
    n = len(TODOS[cl]) + 1
    if cl == "stock":
        b = BASE["stock"]
        k = len(b["w"])
        w = [*b["w"], *[0.0] * (n - k)]
        H = [[b["H"][i][j] if i < k and j < k else FIRME if i == j else 0.0 for j in range(n)] for i in range(n)]
        return {"w": w, "H": H, "n": b["n"], "novos": 0, "casos": [], "dia": None, "placar": {}, "diario": []}
    return {"w": [log(0.84 / 0.16), *[0.0] * (n - 1)], "H": [[(500.0 if i == 0 else FIRME) if i == j else 0.0 for j in range(n)] for i in range(n)], "n": 0, "novos": 0, "casos": [], "dia": None, "placar": {}, "diario": []}


def _serve(d) -> bool:
    try:
        for cl in TODOS:
            x, n = d[cl], len(TODOS[cl]) + 1
            if x["quem"] != TODOS[cl] or len(x["w"]) != n or len(x["H"]) != n or any(len(r) != n for r in x["H"]):
                return False
            if not all(isfinite(float(v)) and abs(v) < 20 for v in x["w"]) or not all(isfinite(float(v)) for r in x["H"] for v in r) or any(x["H"][i][i] <= 0 for i in range(n)):
                return False
            if len(x["casos"]) > 4000 or any(len(c["x"]) != n - 1 for c in x["casos"]):
                return False
        return True
    except (KeyError, TypeError, ValueError):
        return False


def ler() -> dict:
    if not _mem:
        d = D.ler(FICHEIRO)
        _mem.update(d if d and _serve(d) else {cl: {**_novo(cl), "quem": TODOS[cl]} for cl in TODOS})
    return _mem


def adota(d) -> bool:
    """O Mac e o GitHub aprendem o mesmo. Fica a memória de quem viu mais casos."""
    if not isinstance(d, dict) or not _serve(d):
        return False
    m = ler()
    peso = lambda x: (sum(x[c]["novos"] for c in TODOS), sum(len(x[c]["casos"]) for c in TODOS))  # noqa: E731
    if peso(d) <= peso(m):
        return False
    _mem.clear()
    _mem.update({cl: {k: d[cl][k] for k in ("w", "H", "n", "novos", "casos", "dia", "placar", "diario", "quem")} for cl in TODOS})
    D.gravar(FICHEIRO, _mem)
    return True


# ------------------------------------------------------------------ o que cada especialista vê, de -1 a 1
def _lim(x, a, b):
    return max(a, min(b, x if x is not None else 0.0))


def preparar(ctx: dict) -> None:
    """Contas que comparam todos com todos, uma vez por ciclo."""
    _campo.clear()
    for cl, syms, n3 in (("stock", D.UNIVERSO, 63), ("crypto", D.CRIPTO, 90)):
        c = {s: D.serie(s) for s in syms}
        c = {s: x for s, x in c.items() if len(x) >= 210}
        acima = [x[-1] > T.media(x, 50) for x in c.values()]
        _campo[cl] = {"folego": T.percentis({s: T.ret(x, n3) for s, x in c.items()}), "mes": T.percentis({s: T.ret(x, 21) for s, x in c.items()}),
                      "calma": T.percentis({s: T.atr_fechos(x) for s, x in c.items()}), "largura": sum(acima) / len(acima) if acima else 0.5}
    spy, vix, btc = D.serie("SPY"), D.serie("^VIX"), D.serie("BTC")
    _campo["spy"] = {"longe": spy[-1] / T.media(spy, 200) - 1 if len(spy) >= 200 else 0.0, "r5": T.ret(spy, 5) or 0.0, "vix": vix[-1] if vix else 18.0}
    _campo["btc"] = {"r7": T.ret(btc, 7) or 0.0, "voto": (ctx.get("voto_btc") or {}).get("n") or 0}


def _factos(sym: str, c: list[float], ctx: dict) -> dict:
    """Os números em bruto, para as frases e para as contas dizerem o mesmo."""
    cl = "crypto" if sym in D.CRIPTO else "stock"
    k, m50, m200 = _campo.get(cl) or {}, T.media(c, 50), T.media(c, 200)
    rows = (D.VELAS.get(sym) or {}).get("rows") or []
    vol = [r[5] for r in rows[-90:]]
    return {"cl": cl, "p": c[-1], "m50": m50, "m200": m200, "forca": (ctx.get("forca") or {}).get(sym, 50.0), "folego": (k.get("folego") or {}).get(sym, 50.0), "mes": (k.get("mes") or {}).get(sym, 50.0),
            "calma": (k.get("calma") or {}).get(sym, 50.0), "largura": k.get("largura", 0.5), "r2": T.rsi2(c), "semana": T.ret(c, 5 if cl == "stock" else 7) or 0.0, "agita": T.atr_fechos(c) or 0.03,
            "topo": c[-1] / max(c[-252:]) - 1, "volume": (sum(vol[-5:]) / 5) / (sum(vol) / len(vol)) if len(vol) >= 60 and sum(vol) else None}


def _preco(q: dict, ctx: dict) -> dict[str, float]:
    cr, s, b = q["cl"] == "crypto", _campo.get("spy") or {}, _campo.get("btc") or {}
    fg = ((ctx.get("sent") or D.META.get("sent") or {}).get("fng")) if cr else None
    return {
        "tendencia": 0.5 * tanh(4 * _lim(q["p"] / q["m200"] - 1, -1, 2)) + 0.5 * tanh(10 * _lim(q["m50"] / q["m200"] - 1, -1, 1)),
        "forca": q["forca"] / 50 - 1, "folego": q["folego"] / 50 - 1, "mes": q["mes"] / 50 - 1,
        "saldo": 1 - _lim(q["r2"], 0, 100) / 50, "semana": -tanh(_lim(q["semana"], -0.5, 0.5) / (2.2 * q["agita"] + 1e-3)),
        "calma": 1 - q["calma"] / 50, "topo": 1 + max(-2.0, 5 * _lim(q["topo"], -1, 0)), "volume": tanh(log(_lim(q["volume"], 0.05, 20))) if q["volume"] else 0.0,
        "mercado": (b.get("voto", 0) - 2) / 2 if cr else tanh(12 * _lim(s.get("longe", 0.0), -1, 1)),
        "susto": -tanh(_lim(b.get("r7", 0.0) / 0.08 if cr else s.get("r5", 0.0) / 0.02, -9, 9)),
        "medo": (50 - fg) / 50 if fg is not None else 0.0 if cr else tanh((_lim(s.get("vix", 18.0), 9, 60) - 18) / 8), "largura": 2 * q["largura"] - 1,
    }


def _estagio(sym: str, cl: str, nt: dict, temas: list[dict], resultados: str | None) -> dict[str, float]:
    ef = [t["efeito"] for t in temas[:4]]
    out = {"noticias": _lim(nt.get("tom") or 0.0, -1, 1), "mundo": _lim(sum(ef) / 3, -1, 1) if ef else 0.0}
    if cl == "stock":
        from . import empresa

        e, v = empresa.de(sym) or {}, []
        if e.get("cresce") is not None:
            v.append(tanh(4 * _lim(e["cresce"], -1, 2)))
        if e.get("margem") is not None:
            v.append(tanh(5 * _lim(e["margem"], -1, 1)))
        out["empresa"] = sum(v) / len(v) if v else 0.0
        try:
            f = (date.fromisoformat(resultados[:10]) - date.today()).days if resultados else None
        except (ValueError, TypeError):
            f = None
        out["agenda"] = -1.0 if f is not None and 0 <= f <= 7 else -0.4 if f is not None and 0 <= f <= 30 else 0.0
    return out


def olhar(sym: str, c: list[float], ctx: dict, nt: dict, temas: list[dict]) -> tuple[dict, dict[str, float]]:
    q = _factos(sym, c, ctx)
    x = {**_preco(q, ctx), **_estagio(sym, q["cl"], nt, temas, (ctx.get("resultados") or {}).get(sym))}
    return q, {k: round(x[k], 4) for k in TODOS[q["cl"]]}


# ------------------------------------------------------------------ o coordenador
def _sig(z: float) -> float:
    return 1 / (1 + exp(-_lim(z, -30, 30)))


def prob(cl: str, x: dict[str, float]) -> float:
    w = ler()[cl]["w"]
    return _sig(w[0] + sum(a * x[k] for a, k in zip(w[1:], TODOS[cl])))


def linha(p: float) -> dict:
    """O que aconteceu, no passado, às compras a que o conselho dava uma probabilidade parecida."""
    return next(z for z in reversed(BASE["stock"]["tabela"]) if p >= z["de"])


def forte(p: float) -> bool:
    return p >= FORTE["limiar"]


def pesos(cl: str) -> dict[str, float]:
    """Quanto pesa cada um na decisão, em 100."""
    w = ler()[cl]["w"][1:]
    t = sum(abs(a) for a in w)
    return {k: 100 * abs(a) / t if t > 0.2 else 0.0 for k, a in zip(TODOS[cl], w)}


def _frase(k: str, q: dict, x: float, ctx: dict, nt: dict, temas: list[dict], sym: str) -> str:
    cr, pc = q["cl"] == "crypto", lambda v, d=1: T.pc(abs(v), d, False)
    outras, s, b = "moedas" if cr else "ações", _campo.get("spy") or {}, _campo.get("btc") or {}
    if k == "tendencia":
        a, z = q["p"] / q["m200"] - 1, q["m50"] >= q["m200"]
        return f"Está {pc(a)} {'acima' if a >= 0 else 'abaixo'} da média de 200 dias, e a média curta está {'por cima' if z else 'por baixo'} da longa."
    if k == "forca":
        return f"Bate {min(99, round(q['forca']))}% das {outras} {'em 30 dias' if cr else 'no último ano'}, já a descontar a agitação."
    if k == "folego":
        return f"Em três meses fez melhor do que {min(99, round(q['folego']))}% das {outras}."
    if k == "mes":
        return f"No último mês fez melhor do que {min(99, round(q['mes']))}% das {outras}."
    if k == "saldo":
        return "Caiu depressa nos últimos dias: está em saldo." if q["r2"] < 10 else "Recuou um pouco nos últimos dias." if q["r2"] < 40 else "Subiu nos últimos dias: não há saldo nenhum." if q["r2"] > 80 else "Nem caro nem barato face aos últimos dias."
    if k == "semana":
        n = abs(q["semana"]) / (q["agita"] * 2.2)
        if abs(q["semana"]) < 0.002:
            return "Está ao mesmo preço de há uma semana."
        return f"{'Desceu' if q['semana'] < 0 else 'Subiu'} {pc(q['semana'])} numa semana, {'muito mais do que é normal nela' if n > 1.3 else 'o normal nela' if n > 0.5 else 'quase nada para ela'}."
    if k == "calma":
        r = f"perto de {pc(q['agita'])} num dia normal"
        return f"É das que menos abanam: {r}." if q["calma"] < 8 else f"É das que mais abanam: {r}." if q["calma"] > 92 else f"Abana mais do que {round(q['calma'])}% das {outras}: {r}."
    if k == "topo":
        return f"Está {pc(q['topo'])} abaixo do ponto mais alto do último ano." if q["topo"] < -0.005 else "Está no ponto mais alto do último ano."
    if k == "volume":
        return "Ainda não tenho o volume medido." if not q["volume"] else f"Está a ser trocada {T.num(q['volume'], 1)} vezes o que é costume." if q["volume"] > 1.15 else "Está a ser menos trocada do que é costume." if q["volume"] < 0.85 else "O dinheiro que entra e sai é o normal."
    if k == "mercado":
        return f"A Bitcoin tem {b.get('voto', 0)} de 4 sinais de subida." if cr else f"A bolsa americana está {pc(s.get('longe', 0))} {'acima' if s.get('longe', 0) >= 0 else 'abaixo'} da média de 200 dias."
    if k == "susto":
        v, n = (b.get("r7", 0.0), "A Bitcoin") if cr else (s.get("r5", 0.0), "A bolsa americana")
        return f"{n} {'desceu' if v < 0 else 'subiu'} {pc(v)} numa semana" + (": um susto destes costuma dar boas entradas." if not cr and v < -0.02 else ".")
    if k == "medo":
        f = (ctx.get("sent") or D.META.get("sent") or {}).get("fng")
        return (f"O índice de medo e ganância da cripto está em {f} de 100." if f is not None else "Ainda não tenho o índice de medo de hoje.") if cr else f"O índice de medo da bolsa está em {T.num(s.get('vix', 0), 1)}. O normal anda pelos 18."
    if k == "largura":
        return f"{round(100 * q['largura'])}% das {outras} estão acima da média de 50 dias."
    if k == "noticias":
        ev = (nt.get("eventos") or [None])[0]
        return f"Li {nt.get('n', 0)} notícias. A mais importante: {ev['frase']} ({ev['fonte']})." if ev else f"Li {nt['n']} notícias e nenhuma muda o valor." if nt.get("n") else "Não há notícias dos últimos quatro dias."
    if k == "mundo":
        t = temas[0] if temas else None
        return f"O que mais pesa: {t['texto'][:1].lower() + t['texto'][1:]}." if t else "Nada do que se passa no mundo mexe muito com ela agora."
    if k == "empresa":
        from . import empresa

        e = empresa.de(sym) or {}
        v = ([f"as vendas {'cresceram' if e['cresce'] >= 0 else 'caíram'} {pc(e['cresce'], 0)} num ano"] if e.get("cresce") is not None else []) + ([f"{'ganha' if e['margem'] >= 0 else 'perde'} {pc(e['margem'], 0)} do que vende"] if e.get("margem") is not None else [])
        return (" e ".join(v)[:1].upper() + " e ".join(v)[1:] + ".") if v else "Ainda não tenho as contas desta empresa."
    r = (ctx.get("resultados") or {}).get(sym)
    return f"Apresenta resultados a {r[8:10]}/{r[5:7]}." if r else "Não há resultados marcados para os próximos tempos."


def _avesso(k: str, q: dict, voto: float) -> str:
    """Quando o voto parece ao contrário do que se lê, diz-se porquê: é o que os testes mostraram, e não o que parece lógico."""
    if abs(voto) <= 0.12:
        return ""
    fav, alto = voto > 0, {"calma": q["calma"] > 50, "mes": q["mes"] > 50, "folego": q["folego"] > 50, "forca": q["forca"] > 50}.get(k)
    if alto is None:
        return ""
    if k == "calma":
        return (" Nos testes, as que mexem um pouco mais chegaram mais vezes ao preço de venda." if fav else "") if alto else (" Com tão pouco movimento, custa mais chegar ao preço de venda." if not fav else "")
    return " Nos testes, as que já tinham subido tanto renderam menos a seguir." if alto and not fav else " Nos testes, as que vinham de um descanso renderam mais a seguir." if fav and not alto else ""


def reunir(sym: str, c: list[float], ctx: dict, nt: dict, temas: list[dict], acerto: int | None, forte_: bool) -> dict:
    """A reunião toda, para mostrar: o que cada um diz, para que lado puxa e quanto conta."""
    q, x = olhar(sym, c, ctx, nt, temas)
    cl = q["cl"]
    m, ps = ler()[cl], pesos(cl)
    w = dict(zip(TODOS[cl], m["w"][1:]))
    med = dict(zip(PRECO["stock"], BASE["stock"]["media"])) if cl == "stock" else {}
    p = prob(cl, x)
    out = []
    for k in TODOS[cl]:
        conta = cl == "stock" and abs(w[k]) >= MOSTRA
        z = w[k] * (x[k] - med.get(k, 0.0))
        pts = 100 * p * (1 - p) * z if conta else 0.0
        voto = _lim(z / 0.35, -1, 1) if conta else _lim(x[k], -1, 1)
        pl = m["placar"].get(k) or [0, 0]
        out.append({"id": k, "nome": QUEM[k][0], "foco": QUEM[k][1], "voto": round(voto, 3), "pontos": round(pts, 1), "peso": round(ps[k]) if conta else 0, "conta": conta, "estagio": k in ESTAGIO[cl], "texto": _frase(k, q, x[k], ctx, nt, temas, sym) + (_avesso(k, q, voto) if conta else ""), "certos": pl[0], "vezes": pl[1]})
    fav = [o for o in out if o["voto"] > 0.12]
    con = [o for o in out if o["voto"] < -0.12]
    return {"classe": cl, "acerto": acerto, "forte": forte_, "quem": out, "favor": len(fav), "contra": len(con), "neutros": len(out) - len(fav) - len(con), "casos": m["n"] + m["novos"], "historia": {k: FORTE[k] for k in ("porano", "pos", "perda")}}


# ------------------------------------------------------------------ aprender com o que aconteceu
def _resolve(A: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    M = [[*A[i], b[i]] for i in range(n)]
    for i in range(n):
        j = max(range(i, n), key=lambda k: abs(M[k][i]))
        M[i], M[j] = M[j], M[i]
        for k in range(i + 1, n):
            f = M[k][i] / M[i][i]
            if f:
                M[k] = [u - f * v for u, v in zip(M[k], M[i])]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (M[i][n] - sum(M[i][j] * x[j] for j in range(i + 1, n))) / M[i][i]
    return x


def aprende(m: dict, X: list[list[float]], y: list[int], conta: float) -> None:
    """Junta casos novos ao que já se sabia: os pesos só se mexem na medida em que os casos novos o justificam."""
    n, w0, w, H0 = len(m["w"]), m["w"], list(m["w"]), m["H"]
    Z = [[1.0, *x] for x in X]
    for _ in range(6):
        p = [_sig(sum(a * b for a, b in zip(w, z))) for z in Z]
        H = [[H0[i][j] + conta * sum(q * (1 - q) * z[i] * z[j] for q, z in zip(p, Z)) for j in range(n)] for i in range(n)]
        g = [conta * sum((t - q) * z[i] for t, q, z in zip(y, p, Z)) - sum(H0[i][j] * (w[j] - w0[j]) for j in range(n)) for i in range(n)]
        dw = _resolve(H, g)
        w = [a + _lim(b, -0.5, 0.5) for a, b in zip(w, dw)]
        if max(abs(b) for b in dw) < 1e-7:
            break
    if all(isfinite(a) and abs(a) < 20 for a in w):
        m["w"], m["H"] = [round(a, 6) for a in w], [[round(v, 4) for v in r] for r in H]


def desfecho(cl: str, caso: dict, rows: list[list]) -> int | None:
    """1 se deu lucro, 0 se não, None se ainda não se sabe. As mesmas contas dos testes."""
    p, alvo = caso["p"], caso["p"] * (1 + min(ALVO[cl], 3 * caso["a"]) + (CUSTO[cl] if cl == "crypto" else 0))
    lim = p * (1 - 5 * caso["a"]) if cl == "stock" else 0
    dep = [r for r in rows if r[0] > caso["d"]][:PRAZO]
    for r in dep:
        if lim and r[3] <= lim:
            return 0
        if r[2] >= alvo:
            return 1
    return int(dep[-1][4] / p - 1 - CUSTO[cl] > 0) if len(dep) == PRAZO else None


def guardar_casos(lista: list[dict], ctx: dict, aberta: bool, temas_do, noticias_de) -> int:
    """Uma vez por dia e classe: o que cada especialista disse de cada candidata."""
    m, n = ler(), 0
    for cl in TODOS:
        ref = D.FECHOS.get("SPY" if cl == "stock" else "BTC") or []
        if not ref:
            continue
        hoje = datetime.now(timezone.utc)
        if cl == "stock" and (aberta or ref[-1][0] != hoje.date().isoformat() or hoje.hour < 21):
            continue  # só com o dia fechado, com o preço do fecho
        dia = ref[-1][0]
        if m[cl]["dia"] and m[cl]["dia"] >= dia or cl == "crypto" and hoje.hour < 12:
            continue
        for a in lista:
            if (a["tipo"] != cl) or D.velho(a["sym"]):
                continue
            if cl == "stock" and not a.get("regra"):
                continue
            c = D.serie(a["sym"])
            _, x = olhar(a["sym"], c, ctx, noticias_de(a["sym"]), temas_do(a))
            m[cl]["casos"].append({"s": a["sym"], "d": dia, "p": c[-1], "a": round(T.atr_fechos(c) if cl == "stock" else a["atr"], 5), "x": [x[k] for k in TODOS[cl]]})
            n += 1
        m[cl]["dia"] = dia
    if n:
        D.gravar(FICHEIRO, m)
    return n


def por_decidir(max_: int = 12) -> list[str]:
    """As ações com casos à espera de desfecho, das mais antigas para as mais novas."""
    velho = (date.today() - timedelta(days=2)).isoformat()
    return list(dict.fromkeys(c["s"] for c in sorted(ler()["stock"]["casos"], key=lambda c: c["d"]) if c["d"] <= velho))[:max_]


def corrigir() -> dict:
    """Vê o que aconteceu a cada caso guardado e acerta os pesos."""
    m, feitos = ler(), {}
    for cl in TODOS:
        x, X, y, fica = m[cl], [], [], []
        for c in x["casos"]:
            r = desfecho(cl, c, (D.VELAS.get(c["s"]) or {}).get("rows") or [])
            if r is None:
                if c["d"] >= (date.today() - timedelta(days=90)).isoformat():
                    fica.append(c)
                continue
            X.append(c["x"])
            y.append(r)
        if not X:
            x["casos"] = fica
            continue
        antes = dict(zip(TODOS[cl], x["w"][1:]))
        for v, r in zip(X, y):  # cada um acerta quando puxou para o lado que aconteceu
            for i, k in enumerate(TODOS[cl]):
                s = x["w"][i + 1] * (v[i] - (BASE["stock"]["media"][i] if cl == "stock" and i < len(BASE["stock"]["media"]) else 0)) if cl == "stock" and abs(x["w"][i + 1]) >= MOSTRA else v[i]
                if abs(s) > 0.05:
                    p = x["placar"].setdefault(k, [0, 0])
                    p[0] += (s > 0) == bool(r)
                    p[1] += 1
        aprende(x, X, y, CONTA[cl])
        x["casos"], x["novos"] = fica, x["novos"] + len(X)
        mud = sorted(((k, b - antes[k]) for k, b in zip(TODOS[cl], x["w"][1:])), key=lambda z: -abs(z[1]))[0]
        x["diario"] = [*x["diario"], {"dia": date.today().isoformat(), "n": len(X), "certos": sum(y), "quem": mud[0], "sobe": abs(antes[mud[0]] + mud[1]) > abs(antes[mud[0]])}][-60:]
        feitos[cl] = len(X)
    if feitos:
        D.gravar(FICHEIRO, m)
    return feitos


def vista() -> dict:
    """Para os Resultados: quem pesa quanto, quem tem acertado e o que se aprendeu nos últimos dias."""
    m = ler()
    out = {}
    for cl in TODOS:
        x, ps = m[cl], pesos(cl)
        w = dict(zip(TODOS[cl], x["w"][1:]))
        q = [{"id": k, "nome": QUEM[k][0], "foco": QUEM[k][1], "peso": round(ps[k]) if cl == "stock" and abs(w[k]) >= MOSTRA else 0, "certos": (x["placar"].get(k) or [0, 0])[0], "vezes": (x["placar"].get(k) or [0, 0])[1], "estagio": k in ESTAGIO[cl]} for k in TODOS[cl]]
        out[cl] = {"quem": sorted(q, key=lambda z: (-z["peso"], z["nome"])), "casos": x["n"], "novos": x["novos"], "espera": len(x["casos"]),
                   "diario": [{**d, "nome": QUEM[d["quem"]][0]} for d in x["diario"][-6:][::-1]]}
    return {**out, "forte": {k: FORTE[k] for k in ("n", "pos", "ret", "perda", "porano", "mediana", "anos")}}
