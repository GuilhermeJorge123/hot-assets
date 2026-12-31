"""A prova da app: de cada vez que um ativo novo chega a n.º 1 com o conselho de comprar, 1 000 € a fingir nele. Vende à percentagem
que a app aconselha.

- Se aparecer outro, mais 1 000 € nesse, no mesmo dia ou não. Enquanto se tem um, não se volta a comprar o mesmo.
- Uma ordem de compra aconselhada também conta: se o preço lá chegar nessa sessão, a compra faz-se a esse preço.
- Na cripto só se vende com lucro, como ele faz: uma compra que caia fica em aberto, e a perda vê-se no "por vender".
- Quando a app diz "Esperar", não compra. Mas segue à parte a candidata do dia, para se ver se esperar foi certo.
- As vendas são conferidas com as velas diárias verdadeiras (máximo e mínimo), por isso contam mesmo com a app fechada.
- Cada compra diz de onde vem: "vivo" (decidida naquele momento) ou "recalculado" (a mesma regra aplicada depois, só com os
  preços conhecidos até esse dia e sem notícias). As duas nunca se misturam sem o dizer.
"""
from __future__ import annotations

import asyncio
import json
import logging
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from math import comb

from ..services import market
from . import cerebro as B
from . import dados as D
from . import tec as T

log = logging.getLogger(__name__)
FICHEIRO = "diario.json"
VALOR = 1000.0
INICIO = "2026-12-24"  # a versão 2 começou neste dia: nada do que vem antes conta para os resultados
PASSADO = json.loads((D.HERE / "diario_passado.json").read_text(encoding="utf-8"))
CLASSES = ("stock", "crypto")


def passado() -> dict:
    return {c: PASSADO[c][B.modo()] for c in CLASSES}


_mem: dict = {}


def ler() -> dict:
    if not _mem:
        _mem.update(D.ler(FICHEIRO) or {})
        _mem.setdefault("apostas", [])
        _mem.setdefault("relatorios", [])
        if any(a["dia"] < INICIO for a in _mem["apostas"]) or any(r["dia"] < INICIO for r in _mem["relatorios"]):
            if not D.ler("diario_antes.json"):
                D.gravar("diario_antes.json", dict(_mem))  # sai dos ecrãs e das contas, mas fica uma cópia no disco
            _mem["apostas"] = [a for a in _mem["apostas"] if a["dia"] >= INICIO]
            _mem["relatorios"] = []  # os textos antigos traziam o total antigo
            _mem.pop("vazios", None)
        _mem["inicio"] = INICIO
        if _mem.get("regra") != 3:
            _regra3(_mem)
    return _mem


def _id(a: dict) -> str:
    """Uma espera por dia e classe; compras, as que houver."""
    return f"{a['dia']}:{a['classe']}" + (f":{a['sym']}" if a["decisao"] == "comprar" else "")


def _regra3(m: dict) -> None:
    """O que está em aberto e foi comprado com o plano antigo passa a vender à percentagem pequena que a app aconselha hoje."""
    for a in m["apostas"]:
        a["id"] = _id(a)
        if a["aberta"] and B.modo() == "certo":
            p = B.plano(D.tipo(a["sym"]))
            atr = (1 - a["limite"] / a["entrada"]) / p["limite"] if p["limite"] else 1.0
            a["alvo"] = min(a["alvo"], a["entrada"] * (1 + B.lucro_alvo(p, atr)))
            if a["decisao"] == "comprar":
                a["ate"] = min(a["ate"], D.sessoes(a["dia"], p["dias"], a["classe"] == "crypto"))
    m["regra"] = 3


def _tem(m: dict, sym: str, dia: str) -> bool:
    """Já lá estão 1 000 € nesse ativo, ou foi vendido nesse mesmo dia."""
    return any(a["sym"] == sym and a["decisao"] == "comprar" and a["dia"] <= dia and (a["aberta"] or a["saiu"] >= dia) for a in m["apostas"])


# ------------------------------------------------------------------ a mesma regra, num dia do passado
def escolher(dia: str, classe: str, todas: bool = False, sem: set | None = None):
    """O n.º 1 desse dia, só com preços até esse dia. Devolve {sym, nota, decisao, closes}; com `todas`, os símbolos que passavam nas condições."""
    syms = D.UNIVERSO if classe == "stock" else D.CRIPTO
    c = {}
    for s in syms:
        if sem and s in sem:
            continue
        rows = D.FECHOS.get(s) or []
        k = bisect_right(rows, dia, key=lambda r: r[0])
        if k >= 251 and rows[k - 1][0] == dia:
            c[s] = [r[1] for r in rows[k - 260:k]]
    if len(c) < (50 if classe == "stock" else 5):
        return None
    out = []
    if classe == "stock":
        f = T.percentis({s: T.forca_acao(x) for s, x in c.items()})
        vr = D.FECHOS.get("^VIX") or []
        k = bisect_right(vr, dia, key=lambda r: r[0])
        vix = vr[k - 1][1] if k else 0
        for s, x in c.items():
            m, r = T.media(x, 200), T.rsi2(x)
            if s not in f or x[-1] <= m:
                continue
            calma = B.plano("stock").get("agita")
            ok = (r < 10 and f[s] >= 70 or vix > 30 and r < 5) and (not calma or (T.atr_fechos(x) or 0) <= calma)
            out.append((ok, _bruto(f[s], (x[-1] / m - 1) / 0.30, 100 - r), s))
    else:
        f = T.percentis({s: T.forca_cripto(x) for s, x in c.items()})
        vol = {}
        for s in c:
            rows = (D.VELAS.get(s) or {}).get("rows") or []
            k = bisect_right(rows, dia, key=lambda r: r[0])
            if k >= 90:
                vol[s] = sum(r[5] for r in rows[k - 90:k])
        grandes = set(sorted(vol, key=vol.get, reverse=True)[:12])
        fav = "BTC" in c and T.voto(c["BTC"])["favor"]
        for s, x in c.items():
            if s not in grandes or s not in f:
                continue
            m = T.media(x, 50)
            mom = max(0, min(100, 50 + (x[-1] / max(x[-21:-1]) - 1) * 400))
            out.append((fav and x[-1] > m and f[s] >= 50, _bruto(f[s], (x[-1] / m - 1) / 0.25, mom), s))
    if todas:
        return [s for ok, _, s in out if ok]
    if not out:
        return None
    ok, b, s = max(out)
    return {"sym": s, "decisao": "comprar" if ok else "esperar", "nota": B.nota_compra(b) if ok else round(40 + 29 * b / 100), "preco": c[s][-1], "m50": T.media(c[s], 50)}


def _bruto(f: float, dist: float, mom: float) -> float:
    tend = max(0, min(100, 50 + 50 * dist)) if dist > 0 else max(0, 40 + 60 * dist)
    return 0.35 * f + 0.2 * tend + 0.2 * mom + 0.15 * 55 + 0.1 * 50


# ------------------------------------------------------------------ apostas
def _aposta(classe: str, sym: str, dia: str, origem: str, decisao: str, nota: int, preco: float, atr: float, m50: float, porque: str | None = None, pct: float | None = None, acerto: int | None = None) -> dict:
    p = B.plano(D.tipo(sym))
    lim = min(m50, preco * 0.995) if classe == "crypto" else preco * (1 - p["limite"] * atr)
    a = {"id": "", "dia": dia, "classe": classe, "sym": sym, "nome": B.nome(sym), "origem": origem, "decisao": decisao, "nota": nota, "entrada": preco,
            "em": D.agora() if origem == "vivo" else None, "alvo": preco * (1 + (pct or B.lucro_alvo(p, atr))), "limite": lim, "ate": D.sessoes(dia, p["dias"] if decisao == "comprar" else 14, classe == "crypto"),
            "porque": porque, "acerto": acerto, "aberta": True, "saida": None, "saiu": None, "motivo": None}
    return {**a, "id": _id(a)}


DIVISOES = [n / m for n, m in ((2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (7, 1), (8, 1), (10, 1), (15, 1), (20, 1), (25, 1), (30, 1), (50, 1), (3, 2))]
DIVISOES += [1 / x for x in DIVISOES]


def divisao(sym: str, dia: str, preco: float) -> float:
    """Quando uma empresa divide (ou junta) as ações, a história toda é corrigida mas o preço a que se comprou não. Devolve por quanto se
    tem de dividir esse preço para bater certo com a história de hoje (1 se está tudo bem)."""
    r = D.FECHOS.get(sym) or []
    k = bisect_right(r, dia, key=lambda x: x[0])
    if sym in D.CRIPTO or not k or not preco or (date.fromisoformat(dia) - date.fromisoformat(r[k - 1][0])).days > 5:
        return 1.0
    q = preco / r[k - 1][1]
    if 0.72 < q < 1.39:
        return 1.0
    d = min(DIVISOES, key=lambda x: abs(q / x - 1))
    return d if abs(q / d - 1) < 0.12 else 1.0


def acerta(a: dict) -> None:
    d = divisao(a["sym"], a["dia"], a["entrada"])
    if d != 1:
        log.warning("v2: %s dividiu as ações por %s; preços da compra corrigidos", a["sym"], round(d, 3))
        for k in ("entrada", "alvo", "limite"):
            a[k] /= d


def conferir(a: dict) -> None:
    """Vê nas velas verdadeiras, desde o dia a seguir à compra, se chegou ao alvo, ao limite ou ao fim do prazo."""
    if not a["aberta"]:
        return
    cr, espera = a["classe"] == "crypto", a["classe"] == "crypto" and a["decisao"] == "comprar"  # na cripto, só se vende com lucro
    if D.salto(a["sym"]):
        return
    acerta(a)
    todas = (D.VELAS.get(a["sym"]) or {}).get("rows") or []
    rows = [r for r in todas if r[0] > a["dia"]]
    f = D.FECHOS.get(a["sym"]) or []

    def fecha(preco, dia, motivo):
        a.update(aberta=False, saida=preco, saiu=dia, motivo=motivo)
    for d, o, h, lo, *_v in rows:
        if d >= a["ate"] and not espera:
            return fecha(o, d, "prazo")
        if not cr and lo <= a["limite"]:
            return fecha(min(o, a["limite"]), d, "limite")
        if h >= a["alvo"]:
            return fecha(max(o, a["alvo"]), d, "alvo")
    # preço de agora, para vender no momento e não só na próxima vela
    if f and f[-1][0] >= a["dia"]:
        px, d = f[-1][1], f[-1][0]
        if px >= a["alvo"]:
            fecha(a["alvo"], d, "alvo")
        elif not cr and px <= a["limite"]:
            fecha(px, d, "limite")


def ganho(a: dict, preco: float | None = None) -> float:
    """Euros ganhos ou perdidos em 1 000 €, com os custos de comprar e vender."""
    px = a["saida"] if not a["aberta"] else (preco or D.preco(a["sym"]) or a["entrada"])
    return VALOR * (px / a["entrada"] - 1 - B.CUSTO[D.tipo(a["sym"])] / 100)


def _dias_em_falta(classe: str, tem: set[str], fim: str) -> list[str]:
    ref = "SPY" if classe == "stock" else "BTC"
    return [r[0] for r in D.FECHOS.get(ref) or [] if INICIO <= r[0] <= fim and r[0] not in tem]


def _entra(m: dict, a: dict) -> None:
    m["apostas"] = [x for x in m["apostas"] if not (x["decisao"] == "esperar" and x["dia"] == a["dia"] and x["sym"] == a["sym"])]
    m["apostas"].append(a)


async def _ordem(m: dict, lista: list[dict], aberta: bool, ny: datetime) -> int:
    """A ordem que a app manda deixar antes da abertura. Se o preço lá chegar nessa sessão, são 1 000 € a esse preço."""
    od, hoje, n = m.setdefault("ordens", {}), ny.date().isoformat(), 0
    if not aberta:
        ac = [x for x in lista if x["tipo"] != "crypto" and x["atr_certo"] and not D.velho(x["sym"])]
        x = next((x for x in ac if x.get("ordem")), None)
        dia = x["ordem"]["dia"] if x else D.proxima_sessao()
        if ac and dia > hoje or dia == hoje and ny.hour < 10:
            if x and not any(y["decisao"] == "comprar" for y in ac):
                od[dia] = {"sym": x["sym"], "preco": x["ordem"]["preco"], "atr": x["atr"], "nota": x["nota"], "feita": None}
            elif ac:
                od.pop(dia, None)
    for dia, o in list(od.items()):
        if o["feita"] is not None or dia > hoje:
            continue
        if not D.travado():
            await D.velas_acao(o["sym"], max_age=300 if dia == hoje else 3600)
        r = next((r for r in (D.VELAS.get(o["sym"]) or {}).get("rows") or [] if r[0] == dia), None)
        f = next((q[1] for q in reversed(D.FECHOS.get(o["sym"]) or []) if q[0] == dia), None)
        px = min(r[1], o["preco"]) if r and r[3] <= o["preco"] else o["preco"] if f and f <= o["preco"] else None
        if px:
            o["feita"] = True
            if not _tem(m, o["sym"], dia):
                _entra(m, _aposta("stock", o["sym"], dia, "vivo", "comprar", o["nota"], px, o["atr"], px, "ordem"))
                n += 1
        elif r and (dia < hoje or not aberta and ny.hour >= 16):
            o["feita"] = False
    for d in sorted(od)[:-40]:
        del od[d]
    return n


async def passo(lista: list[dict], aberta: bool) -> dict:
    """Corre em cada ciclo: recupera dias em falta, faz a compra do dia à hora certa e confere as vendas."""
    m = ler()
    agora_ = datetime.now(timezone.utc)
    ny = market.to_ny(agora_.replace(tzinfo=None))
    hoje_ny, hoje_utc = ny.date().isoformat(), agora_.date().isoformat()
    novas = 0
    for cl in CLASSES:
        tem = {a["dia"] for a in m["apostas"] if a["classe"] == cl} | set(m.get("vazios", {}).get(cl) or [])
        # 1. dias passados sem registo (primeira abertura, ou app fechada)
        if cl == "stock":
            fechou = market.is_trading_day(ny.date()) and not aberta and ny.hour >= 13
            fim = hoje_ny if fechou else (ny.date() - timedelta(days=1)).isoformat()
        else:
            fim = (agora_.date() - timedelta(days=1)).isoformat()
        for dia in _dias_em_falta(cl, tem, fim):
            sem: set = set()
            while True:
                e = await asyncio.to_thread(escolher, dia, cl, False, sem)
                if not e or cl == "stock" and D.travado() and e["sym"] not in D.VELAS:
                    break
                if cl == "stock":
                    await D.velas_acao(e["sym"], max_age=6 * 3600)
                atr = T.atr_pct([r for r in (D.VELAS.get(e["sym"]) or {}).get("rows") or [] if r[0] <= dia])
                calma = B.plano(cl).get("agita")
                if atr and calma and atr > calma and e["decisao"] == "comprar" and len(sem) < 6:
                    sem.add(e["sym"])  # medida a sério, mexe demais: nesse dia a app não a aconselhava
                    continue
                break
            if not e or e["decisao"] == "comprar" and _tem(m, e["sym"], dia):
                m.setdefault("vazios", {}).setdefault(cl, []).append(dia)
                continue
            if cl == "stock" and D.travado() and e["sym"] not in D.VELAS:
                break
            if not atr:
                if cl == "stock":  # sem velas ainda: tenta no próximo ciclo
                    break
                continue
            m["apostas"].append(_aposta(cl, e["sym"], dia, "recalculado", e["decisao"], e["nota"], e["preco"], atr, e["m50"]))
            conferir(m["apostas"][-1])  # já, para o dia seguinte saber se ainda a tem
            novas += 1
        # 2. ao vivo: cada n.º 1 novo com conselho de compra leva 1 000 €. Nas ações, a partir das 10:00 de Nova Iorque (15:00 em Lisboa)
        if cl == "stock":
            novas += await _ordem(m, lista, aberta, ny)
        hoje = hoje_ny if cl == "stock" else hoje_utc
        cedo = ny.hour < 10 and ny.date().isoformat() == hoje
        if cl == "stock" and (cedo or not aberta):
            continue
        x = next((y for y in lista if (y["tipo"] == "crypto") == (cl == "crypto") and y["tipo"] != "etf" or y["decisao"] == "comprar" and y["tipo"] == "etf" and cl == "stock"), None)
        if not x or not x["atr_certo"] or D.velho(x["sym"]) or any(c["nome"] == "Preços atualizados" and not c["ok"] for c in x["condicoes"]):
            continue
        if x.get("contra") and _tem(m, x["sym"], hoje) and not any(a["dia"] == hoje and a["classe"] == cl and a["decisao"] == "comprar" for a in m["apostas"]):
            x = next((y for y in lista if y.get("contra") and not _tem(m, y["sym"], hoje)), x)  # já se tem a primeira: no dia seguinte entra a segunda, e depois a terceira
        if x["decisao"] == "comprar":
            if not _tem(m, x["sym"], hoje):
                _entra(m, _aposta(cl, x["sym"], hoje, "vivo", "comprar", x["nota"], x["preco"], x["atr"], T.media(D.serie(x["sym"]), 50) or x["preco"], pct=x["plano"]["alvo_pct"] if x.get("contra") or x.get("forte") else None, acerto=(x.get("prova") or {}).get("ganhou")))
                novas += 1
            continue
        if cedo or hoje in {a["dia"] for a in m["apostas"] if a["classe"] == cl}:
            continue
        if x.get("ordem") and x["ordem"]["aberta"] and ny.hour < 15:
            continue  # há uma ordem de compra à espera do preço: se lá chegar, a compra entra nessa altura; senão, o dia fecha sem compra
        falta = next((c["nome"] for c in x["condicoes"] if not c["ok"]), None)
        m["apostas"].append(_aposta(cl, x["sym"], hoje, "vivo", "esperar", x["nota"], x["preco"], x["atr"],
                                    T.media(D.serie(x["sym"]), 50) or x["preco"], falta))
        novas += 1
    # 3. vendas
    abertas = [a for a in m["apostas"] if a["aberta"]]
    if not D.travado():
        await asyncio.gather(*(D.velas_acao(s) for s in {a["sym"] for a in abertas if a["classe"] == "stock"}))
    from . import erros

    for a in abertas:
        conferir(a)
        erros.anotar(a)
    m["apostas"].sort(key=lambda a: a["dia"])
    _relatorio(m, agora_)
    D.gravar(FICHEIRO, m)
    return {"novas": novas, "abertas": sum(a["aberta"] for a in m["apostas"])}


# ------------------------------------------------------------------ o Mac e o vigia têm o mesmo diário
CAMPOS = ("id", "dia", "classe", "sym", "nome", "origem", "decisao", "nota", "entrada", "em", "alvo", "limite", "ate", "porque", "acerto", "aberta", "saida", "saiu", "motivo")


def seguinte(sym: str) -> str:
    """Depois de vender uma cripto, qual é a próxima: o dinheiro não fica à espera."""
    from . import ciclo

    if sym not in D.CRIPTO:
        return ""
    x = next((y for y in ciclo.ESTADO.get("lista") or [] if y["tipo"] == "crypto" and y["decisao"] == "comprar" and y["sym"] != sym), None)
    return f" Para a seguir, a melhor é {x['nome']}, com venda a {T.pc(x['plano']['alvo_pct'])}." if x else ""


def niveis() -> list[dict]:
    """O preço de venda de cada Hot Asset que a app comprou a fingir: quem a seguiu tem de saber a hora de sair, no momento em que ela chega."""
    out = []
    for a in ler()["apostas"]:
        if a["decisao"] != "comprar" or not a["aberta"]:
            continue
        cr, pct = a["classe"] == "crypto", T.pc(a["alvo"] / a["entrada"] - 1)
        out.append({"m": f"hot:{a['id']}:pos", "sym": a["sym"], "d": 1, "p": a["alvo"], "t": f"Hora de vender {a['nome']}: chegou aos {pct}", "x": f"Aconselhei a compra a {T.num(a['entrada'])} dólares, no dia {a['dia'][8:10]}/{a['dia'][5:7]}, e está a {{p}}. Se a compraste, vende tudo agora.{seguinte(a['sym'])}"})
        if not cr:
            out.append({"m": f"hot:{a['id']}:neg", "sym": a["sym"], "d": -1, "p": a["limite"], "t": f"Sai de {a['nome']}: bateu no limite", "x": f"Aconselhei a compra a {T.num(a['entrada'])} dólares e está a {{p}}, no limite de perda. Se a compraste, vende tudo agora."})
    return out


def saidas(dias: int = 1) -> list[dict]:
    """As vendas da simulação de hoje e de ontem, para avisar quem as seguiu."""
    de = (date.today() - timedelta(days=dias)).isoformat()
    out = []
    for a in ler()["apostas"]:
        if a["decisao"] != "comprar" or a["aberta"] or (a["saiu"] or "") < de or a["origem"] != "vivo":
            continue
        bom = a["motivo"] == "alvo"
        t = f"Hora de vender {a['nome']}: chegou aos {T.pc(a['alvo'] / a['entrada'] - 1)}" if bom else f"Sai de {a['nome']}: {'bateu no limite' if a['motivo'] == 'limite' else 'acabou o prazo'}"
        out.append({"m": f"hot:{a['id']}:{'pos' if bom else 'neg'}", "sym": a["sym"], "t": t, "x": f"Aconselhei a compra a {T.num(a['entrada'])} dólares, no dia {a['dia'][8:10]}/{a['dia'][5:7]}, e o preço de venda é {T.num(a['saida'])}. Se a compraste, vende tudo agora.{seguinte(a['sym'])}"})
    return out


def bruto() -> list[dict]:
    return [{k: a.get(k) for k in CAMPOS} for a in ler()["apostas"][-90:]]


def juntar(v) -> int:
    """Junta as compras a fingir registadas no outro lado. Esperas, há uma por dia e classe: fica a primeira
    decidida ao vivo. Compras, ficam todas, menos as repetidas do mesmo ativo enquanto já se tinha."""
    if not isinstance(v, list):
        return 0
    m, mudou = ler(), 0
    ordem = lambda a: (a["origem"] != "vivo", a.get("em") or "9")  # noqa: E731
    por = {a["id"]: a for a in m["apostas"]}
    for b in v[-400:]:
        try:
            b = {k: b.get(k) for k in CAMPOS}
            date.fromisoformat(b["dia"]), date.fromisoformat(b["ate"])
            if b["dia"] < INICIO or b["id"] not in (_id(b), f"{b['dia']}:{b['classe']}") or b["classe"] not in CLASSES or b["decisao"] not in ("comprar", "esperar") or b["origem"] not in ("vivo", "recalculado") or b["motivo"] not in (None, *MOTIVO):
                continue
            if (b["sym"] in D.CRIPTO) != (b["classe"] == "crypto") or b["sym"] not in D.CRIPTO and b["sym"] not in D.UNIVERSO and D.tipo(b["sym"]) != "etf":
                continue
            for k in ("entrada", "alvo", "limite"):
                b[k] = float(b[k])
                if not 0 < b[k] < 1e9:
                    raise ValueError(k)
            b["nota"], b["aberta"] = int(b["nota"]), bool(b["aberta"])
            b["acerto"] = max(1, min(99, int(b["acerto"]))) if b.get("acerto") else None
            if not b["aberta"]:
                b["saida"] = float(b["saida"])
                date.fromisoformat(b["saiu"])
            b["id"] = _id(b)
            b["nome"], b["porque"] = str(b["nome"])[:60], str(b["porque"])[:80] if b["porque"] else None
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        a = por.get(b["id"])
        if a is None and b["decisao"] == "comprar":
            fim = lambda q: "9" if q["aberta"] else q["saiu"]  # noqa: E731
            junto = next((q for q in por.values() if q["sym"] == b["sym"] and q["decisao"] == "comprar" and q["dia"] <= fim(b) and b["dia"] <= fim(q)), None)
            if junto and junto["dia"] <= b["dia"]:
                continue
            if junto:
                del por[junto["id"]]
        if a is None or ordem(b) < ordem(a) or (b["sym"] == a["sym"] and b.get("em") == a.get("em") and a["aberta"] and not b["aberta"]):
            por[b["id"]] = b
            mudou += 1
    if mudou:
        m["apostas"] = sorted(por.values(), key=lambda a: a["dia"])
        vz = m.get("vazios") or {}
        for cl in vz:
            vz[cl] = [d for d in vz[cl] if not any(a["dia"] == d and a["classe"] == cl for a in por.values())]
        D.gravar(FICHEIRO, m)
    return mudou


# ------------------------------------------------------------------ contas
def _preco_em(sym: str, dia: str) -> float | None:
    r = D.FECHOS.get(sym) or []
    k = bisect_right(r, dia, key=lambda x: x[0])
    return r[k - 1][1] if k else None


def curva(apostas: list[dict]) -> list[list]:
    """Resultado acumulado de cada dia: o que já se vendeu mais o que está em aberto, ao preço desse dia."""
    d0, out = date.fromisoformat(INICIO), []
    for i in range((date.today() - d0).days + 1):
        d = (d0 + timedelta(days=i)).isoformat()
        t = 0.0
        for a in apostas:
            if a["dia"] > d:
                continue
            t += ganho(a) if not a["aberta"] and a["saiu"] <= d else VALOR * ((_preco_em(a["sym"], d) or a["entrada"]) / a["entrada"] - 1 - B.CUSTO[D.tipo(a["sym"])] / 100)
        out.append([d, round(t, 2)])
    return out


def contas(apostas: list[dict]) -> dict:
    fe = [a for a in apostas if not a["aberta"]]
    g = [ganho(a) for a in fe]
    ab = [ganho(a) for a in apostas if a["aberta"]]
    return {"compras": len(apostas), "abertas": len(ab), "fechadas": len(fe), "com_lucro": sum(x > 0 for x in g), "realizado": round(sum(g), 2), "em_aberto": round(sum(ab), 2),
            "total": round(sum(g) + sum(ab), 2), "media": round(sum(g) / len(g) / 10, 2) if g else None, "no_alvo": sum(a["motivo"] == "alvo" for a in fe)}


def saude(apostas: list[dict]) -> dict:
    """Compara os acertos com o que os testes diziam, contando todas as compras com mais de três semanas, vendidas ou não
    (olhar só para as vendidas enganava: as que correm bem vendem-se primeiro). É um alarme, não uma prova."""
    ate = (date.today() - timedelta(days=21)).isoformat()
    v = [a for a in apostas if a["decisao"] == "comprar" and a["dia"] <= ate]
    n = len(v)
    if n < 15:
        return {"estado": "cedo", "n": n, "faltam": 15 - n, "texto": f"Preciso de pelo menos 15 compras com mais de três semanas para julgar" + (f", e só há {n}." if n else ", e ainda não há nenhuma.")}
    p = sum(B.ESPERA["dias21"] if a["classe"] == "crypto" else PASSADO["stock"][B.modo()]["ganhou"] for a in v) / n / 100
    k = sum(ganho(a) > 0 for a in v)
    baixo = sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))
    r = {"n": n, "ganhou": round(k / n * 100), "esperado": round(p * 100)}
    base = f"Das {n} compras com mais de três semanas, {k} deram ou estão a dar lucro ({r['ganhou']} em 100). Os testes diziam {r['esperado']} em 100"
    if baixo < 0.05:
        return {**r, "estado": "abaixo", "texto": base + ". Está pior do que devia: põe menos dinheiro ou espera até recuperar."}
    return {**r, "estado": "normal", "texto": base + ": está dentro do normal."}


def _e(x: float) -> str:
    return ("+" if x > 0 else "") + T.num(x, 0) + " €"


MOTIVO = {"alvo": "chegou ao preço de venda", "limite": "bateu no limite de perda", "tendencia": "perdeu a tendência de subida", "prazo": "acabou o prazo"}


def _relatorio(m: dict, agora_: datetime) -> None:
    """Um relatório por dia, fechado depois da bolsa americana (22:00 em Lisboa). Durante o dia vai-se atualizando."""
    dia = agora_.date().isoformat()
    ap = m["apostas"]
    buy = [a for a in ap if a["decisao"] == "comprar"]
    comp = [a for a in buy if a["dia"] == dia]
    vend = [a for a in buy if a["saiu"] == dia]
    cv = curva(buy)
    hoje = cv[-1][1] - cv[-2][1] if len(cv) > 1 else 0.0
    fr = []
    for cl, n in (("stock", "Nas ações"), ("crypto", "Na cripto")):
        do_dia = [x for x in ap if x["dia"] == dia and x["classe"] == cl]
        a = next((x for x in do_dia if x["decisao"] == "esperar"), None)
        cs = [f"{x['nome']} a {T.num(x['entrada'])} dólares" for x in do_dia if x["decisao"] == "comprar"]
        if cs:
            fr.append(f"{n}, pus 1 000 € em {' e mais 1 000 € em '.join(cs)}.")
        elif a:
            fr.append(f"{n}, não comprei: {a['nome']} era a melhor, mas faltava-lhe uma condição.")
        elif cl == "stock" and not market.is_trading_day(agora_.date()):
            fr.append("A bolsa americana está fechada hoje.")
    for a in vend:
        fr.append(f"Vendi {a['nome']} com {_e(ganho(a))}: {MOTIVO[a['motivo']]}.")
    if not buy:
        fr.append("Ainda não fiz nenhuma compra, por isso o resultado está em 0 €.")
    elif len(cv) > 1:
        fr.append(f"As compras em aberto e vendidas {'ganharam' if hoje >= 0 else 'perderam'} {T.num(abs(hoje), 0)} € no dia. Total: {_e(cv[-1][1])}.")
    r = {"dia": dia, "texto": " ".join(fr), "do_dia": round(hoje, 2), "total": cv[-1][1] if cv else 0, "compras": len(comp), "vendas": len(vend), "fechado": agora_.hour >= 22}
    m["relatorios"] = ([x for x in m["relatorios"] if x["dia"] != dia] + [r])[-120:]


def _ficha(a: dict) -> dict:
    from . import caminho

    if a["classe"] == "crypto":
        f = caminho.investimento(a["sym"], VALOR, a["entrada"], a["alvo"], None, a["dia"], None)
        return caminho.so_lucro(f)
    return caminho.investimento(a["sym"], VALOR, a["entrada"], a["alvo"], a["limite"], a["dia"], a["ate"], acerto=a.get("acerto"))


def resumo() -> dict:
    m = ler()
    buy = [a for a in m["apostas"] if a["decisao"] == "comprar"]
    c = contas(buy)
    hoje = m["relatorios"][-1] if m["relatorios"] else None
    inv = [{**{k: a.get(k) for k in ("id", "classe", "sym", "nome")}, **{k: v for k, v in _ficha(a).items() if k != "linha"}} for a in buy if a["aberta"]]
    return {**c, "investidos": sorted(inv, key=lambda x: x["previsto"] or "9")[:4], "vale": round(sum(x["vale"] for x in inv), 2), "investido": VALOR * len(inv), "inicio": INICIO, "sempre": contas(m["apostas"])["total"], "curva": [x[1] for x in curva(buy)][-60:], "saude": saude(buy), "hoje": hoje,
            "ultimas": [{**a, "ganho": round(ganho(a), 2), "preco": D.preco(a["sym"])} for a in m["apostas"][-6:]][::-1]}


def vista() -> dict:
    m = ler()
    ap = [{**a, "ganho": round(ganho(a), 2), "preco": a["saida"] or D.preco(a["sym"]), "motivo_pt": MOTIVO.get(a["motivo"] or "")} for a in m["apostas"]]
    buy = [a for a in m["apostas"] if a["decisao"] == "comprar"]
    esp = [a for a in m["apostas"] if a["decisao"] == "esperar"]
    vistas = {"tudo": lambda a: True, "stock": lambda a: a["classe"] == "stock", "crypto": lambda a: a["classe"] == "crypto"}
    # "sempre": comprar a n.º 1 todos os dias, mesmo quando a app disse para esperar. É a régua para saber se a app escolhe bem os dias.
    # o que está investido agora, uma ficha completa por compra
    inv = [{**{k: a.get(k) for k in ("id", "classe", "sym", "nome", "nota", "origem")}, "ordem": a.get("porque") == "ordem", "alvo_pct": round(a["alvo"] / a["entrada"] - 1, 4), **_ficha(a)} for a in buy if a["aberta"]]
    inv.sort(key=lambda x: (x["previsto"] or "9", x["dia"]))
    vend = [{**{k: a.get(k) for k in ("id", "classe", "sym", "nome", "nota", "dia", "saiu", "entrada", "saida", "motivo")}, "ganho": round(ganho(a), 2), "dias": (date.fromisoformat(a["saiu"]) - date.fromisoformat(a["dia"])).days, "motivo_pt": MOTIVO.get(a["motivo"] or "")}
            for a in buy if not a["aberta"]]
    vend.sort(key=lambda x: x["saiu"], reverse=True)

    def placar(v: list[dict]) -> dict:
        """Conselhos já decididos: uma compra acerta se deu lucro, uma espera acerta se comprar teria dado prejuízo."""
        c = [a for a in v if a["decisao"] == "comprar" and not a["aberta"]]
        e = [a for a in v if a["decisao"] == "esperar" and not a["aberta"]]
        cc, ec = sum(ganho(a) > 0 for a in c), sum(ganho(a) <= 0 for a in e)
        return {"certos": cc + ec, "total": len(c) + len(e), "compras": [cc, len(c)], "esperas": [ec, len(e)], "por_decidir": sum(a["aberta"] for a in v)}

    def dinheiro(v: list[dict]) -> dict:
        ab = [a for a in v if a["aberta"]]
        g = sum(ganho(a) for a in v if not a["aberta"])
        vale = sum(VALOR + ganho(a) for a in ab)
        return {"investido": VALOR * len(ab), "n": len(ab), "vale": round(vale, 2), "por_realizar": round(vale - VALOR * len(ab), 2), "no_bolso": round(g, 2), "vendidas": len(v) - len(ab), "total": round(g + vale - VALOR * len(ab), 2)}
    from . import ciclo

    primeiros = []
    for cl in CLASSES:  # quem está em n.º 1 neste momento e o que se fez com isso
        x = next((y for y in ciclo.ESTADO.get("lista") or [] if (y["tipo"] == "crypto") == (cl == "crypto")), None)
        if x:
            primeiros.append({"classe": cl, "sym": x["sym"], "nome": x["nome"], "nota": x["nota"], "decisao": x["decisao"], "alvo_pct": x["plano"]["alvo_pct"], "ordem": x.get("ordem"), "falta": next((c["nome"] for c in x["condicoes"] if not c["ok"]), None),
                              "tenho": next((a["dia"] for a in buy if a["aberta"] and a["sym"] == x["sym"]), None)})
    return {"primeiros": primeiros, "investidos": inv, "vendidos": vend, "placar": {k: placar([a for a in m["apostas"] if f(a)]) for k, f in vistas.items()}, "dinheiro": {k: dinheiro([a for a in buy if f(a)]) for k, f in vistas.items()},
            "testes": {c: round(B.prova(c)["sig"]["pos"]) for c in CLASSES}, "valor": VALOR, "inicio": INICIO, "apostas": ap[::-1], "contas": {**{k: contas([a for a in buy if f(a)]) for k, f in vistas.items()}, "esperar": contas(esp)},
            "sempre": {k: contas([a for a in m["apostas"] if f(a)]) for k, f in vistas.items()},
            "curvas": {k: curva([a for a in buy if f(a)]) for k, f in vistas.items()}, "curvas_sempre": {k: curva([a for a in m["apostas"] if f(a)]) for k, f in vistas.items()},
            "saude": saude(buy), "relatorios": m["relatorios"][::-1][:30]}
