"""API da versão 2: Agora, Mercado, Analisar, Carteira (guarda), Provas e Perguntar."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import admin_user, current_user
from ..v2 import cerebro as B
from ..v2 import ciclo as K
from ..v2 import compras as C
from ..v2 import cofre, conselho, conversa, diario, empresa, erros, escola, guarda, ia
from ..v2 import dados as D
from ..v2 import leitura as L
from ..v2 import noticias as Q
from ..v2 import plano as P
from ..services.prices import get_state
from ..v2 import duelo, github, raiox, relatorios, resumo, segundo, valor, vigias
from ..v2 import tec as T
from ..v2 import voz as V
from ..services import alerts
from .common import ok

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v2", tags=["v2"])
_tarefa: asyncio.Task | None = None


def _arranca() -> None:
    """Primeira abertura: faz já a análise em segundo plano, em vez de esperar pelo próximo ciclo."""
    global _tarefa
    if K.lock().locked() or (_tarefa and not _tarefa.done()):
        return

    async def vai():
        try:
            await K.precos()
        except Exception:  # noqa: BLE001
            log.exception("v2: primeira análise")
            K.PASSO.update(texto="Não consegui ligar às fontes. Volto a tentar dentro de um minuto.", n=0)
    _tarefa = asyncio.create_task(vai())


_fundo: dict[str, asyncio.Task] = {}


async def _sem_esperar(chave: str, coro, paciencia: float = 0.9):
    """Pede em segundo plano e só espera um instante: a página abre logo e completa-se sozinha a seguir. Devolve (valor, já chegou?)."""
    t = _fundo.get(chave)
    if t is None:
        t = _fundo[chave] = asyncio.create_task(coro())
    ok_, _ = await asyncio.wait({t}, timeout=paciencia)
    if not ok_:
        return None, False
    _fundo.pop(chave, None)
    return (None if t.cancelled() or t.exception() else t.result()), True


async def _estado() -> dict | None:
    if not K.ESTADO:
        await asyncio.to_thread(K.carregar)
    if not K.ESTADO.get("lista") or not B.CONTEXTO:
        _arranca()
    return K.ESTADO if K.ESTADO.get("lista") else None


def _frescura() -> dict:
    p = [x for x in (D.META.get("precos_acoes"), D.META.get("precos_cripto")) if x]
    return {"precos": (min(p) if K.ESTADO.get("bolsa_aberta") and len(p) == 2 else max(p)) if p else None, "precos_acoes": D.META.get("precos_acoes"), "precos_cripto": D.META.get("precos_cripto"),
            "acoes_paradas": D.velho("SPY"), "noticias": K.ESTADO.get("noticias_em"), "analise": K.ESTADO.get("em"), "bolsa_aberta": K.ESTADO.get("bolsa_aberta")}


def _leve(x: dict) -> dict:
    f0 = next((c for c in x["condicoes"] if not c["ok"]), None)
    return {"contra": bool(x.get("contra")), "forte": bool(x.get("forte")), "acerto": x.get("acerto"), **{k: x[k] for k in ("sym", "nome", "tipo", "decisao", "nota", "preco", "dia", "semana", "mes", "setor", "faisca")},
            "alvo_pct": x["plano"]["alvo_pct"], "alvo": x["plano"]["alvo"], "ganhou": x["prova"]["ganhou"], "falta": f0["nome"] if f0 else None,
            "gatilho": (x["gatilho"] or {}).get("texto"), "ordem": x.get("ordem"), "certas": sum(c["ok"] for c in x["condicoes"]), "total": len(x["condicoes"])}


def _menu(db: Session, user: User) -> dict | None:
    """Resumo vivo para os menus: cada separador mostra logo o que lá está."""
    e = K.ESTADO
    if not e.get("lista") or not B.CONTEXTO:
        return None
    g = guarda.ver(db, user)
    mini = lambda a: a and {**{k: a[k] for k in ("sym", "nome", "decisao", "nota", "preco", "dia", "tipo")}, "alvo": a["plano"]["alvo"], "alvo_pct": a["plano"]["alvo_pct"], "falta": next((c["nome"] for c in a["condicoes"] if not c["ok"]), None), "ordem": a.get("ordem")}  # noqa: E731
    d = diario.resumo()
    return {"acao": mini(e["acao"]), "cripto": mini(e["cripto"]), "clima": {k: {"nota": e["clima"][k]["nota"], "vento": e["clima"][k]["vento"]} for k in ("acoes", "cripto")}, "frase": e["clima"]["frase"],
            "contas": e.get("contas"), "motores": [m for m in e["clima"]["motores"] if m["acoes"] or m["cripto"]][:4], "temas": [{"tema": t["tema"], "texto": t["texto"]} for t in e["temas"][:3]],
            "agenda": e["agenda"][:2], "compras": [{k: i[k] for k in ("sym", "nome", "acao", "tom", "ganho", "ganho_pct", "origem")} for i in g["itens"][:4]], "agir": g["agir"], "tens": len(g["itens"]), "ganho_meu": round(sum(i["ganho"] or 0 for i in g["itens"] if i["origem"] != "usdc"), 2), "posto_meu": round(sum(i["posto"] or 0 for i in g["itens"] if i["origem"] != "usdc"), 2),
            "vistos": len(e["lista"]), "diario": {k: d[k] for k in ("investidos", "investido", "vale", "total", "compras", "fechadas", "com_lucro", "abertas", "curva", "hoje", "saude")}, "registo": e["registo"][::-1][:12]}


@router.get("/estado")
async def estado(user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    return ok({"pronto": bool(K.ESTADO.get("lista")), "passo": K.PASSO, "frescura": _frescura(), "ia": await ia.estado(), "menu": _menu(db, user)})


@router.get("/agora")
async def agora(user: User = Depends(current_user), db: Session = Depends(get_db)):
    e = await _estado()
    if not e:
        return ok({"pronto": False, "passo": K.PASSO, "frescura": _frescura()})
    g = guarda.ver(db, user) if B.CONTEXTO else {"itens": [], "agir": 0}
    lst = e["lista"]
    ac = [x for x in lst if x["tipo"] != "crypto"]
    cr = [x for x in lst if x["tipo"] == "crypto"]
    return ok({"pronto": True, "frescura": _frescura(), "clima": {k: v for k, v in e["clima"].items() if k != "motores"}, "acao": e["acao"], "cripto": e["cripto"],
               "acoes": [_leve(x) for x in ac[:10]], "criptos": [_leve(x) for x in cr[:10]], "compras": {"acoes": sum(x["decisao"] == "comprar" for x in ac), "cripto": sum(x["decisao"] == "comprar" and not x.get("contra") for x in cr)},
               "vistos": {"acoes": len(ac), "cripto": len(cr)}, "agir": [i for i in g["itens"] if i["tom"] != "neutral"][:4], "tens": len(g["itens"]),
               "registo": e["registo"][::-1][:8], "temas": e["temas"][:4], "eurusd": D.eurusd(), "diario": diario.resumo(), "contas": e.get("contas"),
               "palco": {k: _palco(e[k]) for k in ("acao", "cripto") if e[k]}, "europa": _europa(db, e["acao"]["sym"], e["acao"]["tipo"]) if e["acao"] else None})


def _palco(a: dict) -> dict:
    """O que o gráfico principal desenha: o próprio ativo ou, quando se espera pela Bitcoin, a Bitcoin e o preço que muda tudo."""
    g = a.get("gatilho") or {}
    s = g["sym"] if a["decisao"] != "comprar" and g.get("preco") and g.get("sym") in D.FECHOS else a["sym"]
    return {"sym": s, "nome": B.nome(s), "pontos": D.FECHOS[s][-130:], "gatilho": g.get("preco") if s == g.get("sym") else None, "acima": g.get("acima"), "atr": a["atr"] if s == a["sym"] else T.atr_fechos(D.serie(s))}


@router.get("/mapa")
async def mapa(user: User = Depends(current_user)):
    """Todos os ativos de uma vez, para o mapa térmico e para o funil: nota, condição em que ficaram e movimentos."""
    e = await _estado()
    if not e:
        return ok({"pronto": False, "passo": K.PASSO})
    portas = {"stock": ["Tendência de fundo a subir", "Das mais fortes do último ano", "Preço em saldo", "Sem resultados à porta", "Sem más notícias graves"],
              "crypto": ["Bitcoin em subida", "A própria moeda em subida", "Mais forte do que as outras", "Fácil de comprar e vender", "Sem más notícias graves"]}
    ordem = {s: i for i, s in enumerate(D.UNIVERSO)}
    rv = B.CONTEXTO.get("rank_vol") or {}
    out = {"stock": [], "crypto": []}
    for x in e["lista"]:
        cl = "crypto" if x["tipo"] == "crypto" else "stock"
        falhou = next((c["nome"] for c in x["condicoes"] if not c["ok"]), None)
        falhou = "Sem resultados à porta" if falhou == "Sem saltos grandes" else falhou  # as duas são a mesma pergunta: pode dar um salto?
        p = 5 if falhou is None else next((i for i, n in enumerate(portas[cl]) if n == falhou), 0)
        out[cl].append({"s": x["sym"], "n": x["nome"], "t": x["tipo"], "nota": x["nota"], "d": x["decisao"], "p": p, "px": x["preco"], "dia": x["dia"], "sem": x["semana"], "mes": x["mes"],
                        "set": x["setor"] or ("fundos (ETF)" if x["tipo"] == "etf" else None), "o": rv.get(x["sym"], 22) if cl == "crypto" else ordem.get(x["sym"], 60)})
    return ok({"pronto": True, "portas": portas, **out})


@router.get("/diario")
async def diario_(user: User = Depends(current_user)):
    await _estado()
    return ok(diario.vista())


def _ops(db: Session, user: User) -> list[dict]:
    from ..services.prices import get_state
    from .ops import _view

    return [_view(db, o) for o in (get_state(db, f"ops:{user.id}") or {}).get("items") or [] if o.get("status") == "closed"]


class CompraIn(BaseModel):
    sym: str = Field(default="", max_length=20)
    euros: float = Field(gt=0, le=10_000_000)
    preco: float | None = Field(default=None, gt=0)
    moeda: str = Field(default="USD", pattern="^(USD|EUR)$")
    dia: str | None = Field(default=None, max_length=10)
    alvo: float | None = Field(default=None, gt=0)
    limite: float | None = Field(default=None, gt=0)
    ate: str | None = Field(default=None, max_length=10)
    certeza: bool = False
    so_lucro: bool | None = None


class VendaIn(BaseModel):
    preco: float | None = Field(default=None, gt=0)
    moeda: str = Field(default="USD", pattern="^(USD|EUR)$")
    dia: str | None = Field(default=None, max_length=10)


ORIGEM = "^(plano|carteira|usdc)$"


def _mexe(db: Session, f):
    """Corre a mudança; um engano volta com texto e sugestão, sem gravar nada."""
    try:
        r = f()
        db.commit()
        segundo.apressa(db)
        return ok({"feito": True, "compra": r})
    except C.Engano as e:
        db.rollback()
        return ok({"feito": False, "texto": str(e), "sugestao": e.sugestao})


@router.get("/compras/preco")
async def compra_preco(sym: str, dia: str, user: User = Depends(current_user)):
    """O preço desse dia, para preencher o formulário."""
    await _estado()
    sym = sym.upper()[:20]
    if sym not in D.FECHOS and re.fullmatch(r"[A-Z.\-]{1,8}", sym):
        await D.acao_nova(sym)
    try:
        px = C.no_mercado(sym, dia)
    except ValueError:
        px = None
    if not px:
        return ok({"preco": None})
    al, li, ate = C.plano_de(sym, px)
    return ok({"preco": px, "cambio": C.cambio(dia), "alvo_pct": al / px - 1, "limite_pct": li / px - 1, "ate": ate})


@router.post("/compras")
async def compra_junta(b: CompraIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    return _mexe(db, lambda: C.junta(db, user.id, b.model_dump()))


@router.post("/compras/desfazer")
def compra_desfaz(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _mexe(db, lambda: C.desfaz(db, user.id))


@router.put("/compras/{origem}/{i}")
async def compra_corrige(origem: str, i: str, b: CompraIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    if not re.fullmatch(ORIGEM, origem):
        raise HTTPException(404, "Não encontrei essa compra.")
    return _mexe(db, lambda: C.corrige(db, user.id, origem, i, {**b.model_dump(), "sym": b.sym or i}))


@router.post("/compras/{origem}/{i}/vender")
async def compra_vende(origem: str, i: str, b: VendaIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    if origem == "usdc":
        from .nostop import SellIn, sell

        sell(i, SellIn(price=b.preco or D.preco(i) or 0), user, db)
        return ok({"feito": True})
    if not re.fullmatch(ORIGEM, origem):
        raise HTTPException(404, "Não encontrei essa compra.")
    return _mexe(db, lambda: C.vende(db, user.id, origem, i, b.preco, b.moeda, b.dia))


@router.delete("/compras/{origem}/{i}")
def compra_apaga(origem: str, i: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not re.fullmatch(ORIGEM, origem):
        raise HTTPException(404, "Não encontrei essa compra.")
    return _mexe(db, lambda: C.apaga(db, user.id, origem, i))


@router.get("/conselho")
async def conselho_(user: User = Depends(current_user)):
    """Os especialistas: quanto pesa cada um, quem tem acertado e o que se aprendeu nos últimos dias."""
    await _estado()
    return ok(conselho.vista())


@router.get("/escola")
async def escola_(user: User = Depends(current_user)):
    """O que a app aprendeu: a regra que hoje escolhe a cripto do momento e como se saíram as outras."""
    await _estado()
    return ok(escola.vista())


@router.get("/erros")
async def erros_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Cada venda com perda, explicada: as da simulação e as tuas."""
    await _estado()
    return ok(erros.lista(_ops(db, user)))


def resumo_de(db: Session, user: User) -> dict | None:
    e = K.ESTADO
    if not e.get("lista") or not B.CONTEXTO:
        return None
    g = guarda.ver(db, user)["itens"]
    ev = []
    for s in dict.fromkeys([i["sym"] for i in g] + _pref(db, user)["fav"]):  # só o que já é teu ou marcaste
        x = next((z for z in L.ler(s, (B.CONTEXTO.get("noticias") or {}).get(s) or [])["eventos"] if z["confirmada"] and z["ha_horas"] < 30), None)
        if x:
            ev.append({"sym": s, "nome": B.nome(s), "frase": x["frase"], "bom": x["bom"], "url": x["url"]})
    return resumo.manha(e, g, ev, velhas=D.velho("SPY"))


@router.get("/resumo")
async def resumo_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """O resumo da manhã, em cartões que a voz lê."""
    await _estado()
    r = resumo_de(db, user)
    return ok({"pronto": True, **r} if r else {"pronto": False, "passo": K.PASSO})


@router.get("/lista")
async def lista(tipo: str = "stock", user: User = Depends(current_user)):
    e = await _estado()
    if not e:
        return ok([])
    return ok([_leve(x) for x in e["lista"] if (x["tipo"] == "crypto") == (tipo == "crypto")])


def _setores(e: dict) -> list[dict]:
    por: dict = {}
    for x in e["lista"]:
        if x["tipo"] == "stock" and x["setor"]:
            por.setdefault(x["setor"], []).append(x)
    out = [{"setor": k, "mes": sum(y["mes"] or 0 for y in v) / len(v), "semana": sum(y["semana"] or 0 for y in v) / len(v), "n": len(v),
            "melhor": max(v, key=lambda y: y["nota"])["sym"]} for k, v in por.items() if len(v) >= 3]
    return sorted(out, key=lambda x: -x["mes"])


@router.get("/noticias")
async def noticias(user: User = Depends(current_user)):
    """O que se passa agora, dito em português: uma linha por acontecimento, com as fontes por trás."""
    await _estado()
    v = await asyncio.to_thread(L.ao_vivo, B.nome)
    dec = {x["sym"]: x for x in K.ESTADO.get("lista") or []}
    for x in v:
        d = dec.get(x["sym"])
        x["dia"], x["decisao"] = (d["dia"], d["decisao"]) if d else (None, None)
    return ok({"contas": await asyncio.to_thread(Q.contas), "itens": v, "temas": [{k: t[k] for k in ("id", "tema", "texto", "acoes", "cripto", "n", "fontes", "noticias")} for t in K.ESTADO.get("temas") or []]})


@router.get("/sistema")
async def sistema(user: User = Depends(current_user)):
    await _estado()
    return ok(raiox.sistema(K.ESTADO, await ia.estado()))


@router.get("/mercado")
async def mercado(user: User = Depends(current_user)):
    e = await _estado()
    if not e:
        return ok({"pronto": False, "passo": K.PASSO})
    setores = _setores(e)
    nomes = {t["id"]: {"ganham": [B.setor_pt(x) for x in t["ganham"]], "perdem": [B.setor_pt(x) for x in t["perdem"]]} for t in e["temas"]}
    return ok({"pronto": True, "frescura": _frescura(), "clima": e["clima"], "temas": [{**t, **nomes[t["id"]]} for t in e["temas"]], "agenda": e["agenda"], "setores": setores,
               "moedas": [{"sym": x["sym"], "nome": x["nome"], "mes": x["mes"], "semana": x["semana"], "dia": x["dia"]} for x in sorted((y for y in e["lista"] if y["tipo"] == "crypto"), key=lambda y: -(y["mes"] or 0))]})


@router.get("/procurar")
async def procurar(q: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Procura por símbolo ou nome em tudo o que a app acompanha (e no diretório das bolsas dos EUA)."""
    from sqlalchemy import or_, select

    from ..models import SymbolDirectory

    q = q.strip().lower()[:40]
    if not q:
        return ok([])
    e = await _estado()
    out = []
    for x in (e or {}).get("lista") or []:
        a, b = x["sym"].lower(), x["nome"].lower()
        p = 0 if a == q else 1 if a.startswith(q) else 2 if b.startswith(q) else 3 if q in b else None
        if p is not None:
            out.append((p, -x["nota"], {k: x[k] for k in ("sym", "nome", "tipo", "decisao", "nota", "preco", "dia")}))
    out.sort(key=lambda x: x[:2])
    res = [x[2] for x in out[:8]]
    if len(res) < 6 and len(q) >= 2:
        ja = {x["sym"] for x in res}
        rows = db.execute(select(SymbolDirectory.symbol, SymbolDirectory.description).where(or_(SymbolDirectory.symbol.ilike(f"{q}%"), SymbolDirectory.description.ilike(f"{q}%"))).limit(12)).all()
        res += [{"sym": s, "nome": (n or s)[:60], "tipo": "stock", "decisao": None, "nota": None} for s, n in rows if s not in ja and re.fullmatch(r"[A-Z]{1,5}", s)][: 8 - len(res)]
    return ok(res)


@router.get("/analise/{sym}")
async def analise(sym: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sym = sym.upper()
    if not re.fullmatch(r"[A-Z0-9.\-]{1,12}", sym):
        raise HTTPException(404, "Não conheço esse símbolo.")
    e = await _estado()
    if not e or not B.CONTEXTO:
        return ok({"pronto": False, "passo": K.PASSO})
    if sym not in D.FECHOS:
        if not await D.acao_nova(sym):
            raise HTTPException(404, f"Não encontrei histórico de {sym} no Yahoo Finance. Confirma o símbolo, por exemplo NVDA ou BTC.")
        from sqlalchemy import select

        from ..models import SymbolDirectory

        n = db.scalar(select(SymbolDirectory.description).where(SymbolDirectory.symbol == sym))
        B.CONTEXTO.setdefault("nomes", {})[sym] = {"n": (n or sym).split(" - ")[0]}
    completo = True
    if D.tipo(sym) != "crypto":
        _, completo = await _sem_esperar(f"velas:{sym}", lambda: D.velas_acao(sym))
    grupo = [x for x in e["lista"] if (x["tipo"] == "crypto") == (D.tipo(sym) == "crypto")]
    a = B.analise(sym, None, grupo)
    if not a:
        raise HTTPException(404, f"{sym} tem menos de 210 dias de história: não dá para uma análise honesta.")
    pos = next((i + 1 for i, x in enumerate(grupo) if x["sym"] == sym), None)
    rows = (D.VELAS.get(sym) or {}).get("rows") or []
    a["velas"] = [r[:6] for r in rows[-260:]] or [[d, c, c, c, c, 0] for d, c in D.FECHOS[sym][-260:]]
    a["velas"] = _ate_hoje(a["velas"], D.FECHOS[sym])
    a["lugar"], a["de"] = pos, len(grupo)
    a["frescura"] = _frescura()
    ex, c1 = await _sem_esperar(f"extra:{sym}", lambda: empresa.extra(sym))
    longa, c2 = (None, True) if a["tipo"] == "crypto" else await _sem_esperar(f"longo:{sym}", lambda: D.longo(sym), 0.6)
    a["completo"] = completo and c1 and c2
    if a["tipo"] == "stock":
        _, c3 = await _sem_esperar(f"valor:{sym}", lambda: valor.buscar(sym), 0.5)
        a["valor"], a["completo"] = valor.ler_empresa(sym), a["completo"] and c3
    a["raiox"] = await asyncio.to_thread(raiox.ver, a, e["agenda"], _setores(e) if a["setor"] else None, ex)
    a["fav"] = sym in _pref(db, user)["fav"]
    a["historia"] = await asyncio.to_thread(raiox.historia, sym, longa)
    a["contas"] = {k: e["contas"][k] for k in ("dia", "fontes", "lixo", "ativos")} if e.get("contas") else None
    if a["tipo"] != "crypto":
        a["europa"] = _europa(db, sym, a["tipo"])
    return ok(a)


def _ate_hoje(v: list[list], f: list) -> list[list]:
    """O último preço do gráfico é sempre o mesmo do cimo da página, mesmo que as velas ainda não tenham chegado."""
    if not v or not f:
        return v
    out = [list(r) for r in v]
    for d, c in f:
        if d > out[-1][0]:
            o = out[-1][4]
            out.append([d, o, max(o, c), min(o, c), c, 0])
    if out[-1][0] == f[-1][0] and out[-1][4] != f[-1][1]:
        c = f[-1][1]
        out[-1][2:5] = [max(out[-1][2], c), min(out[-1][3], c), c]
    return out[-260:]


def _europa(db: Session, sym: str, tp: str) -> dict | None:
    """A mesma ação (ou o ETF equivalente) cotada em euros, quando existe numa bolsa disponível na Trading 212."""
    from ..services import eulistings, etfs

    s = etfs.ucits_of(sym) if tp == "etf" else eulistings.eu_symbol(db, sym)
    return {"sym": s, "etf": tp == "etf"} if s and (tp == "etf" or eulistings.tradable_eu(s)) else None


@router.get("/opiniao/{sym}")
async def opiniao(sym: str, user: User = Depends(current_user)):
    e = await _estado()
    if not e or not B.CONTEXTO or sym.upper() not in D.FECHOS:
        return ok(None)
    a = B.analise(sym.upper(), None, [x for x in e["lista"] if (x["tipo"] == "crypto") == (sym.upper() in D.CRIPTO)])
    return ok(await ia.opiniao(a) if a else None)


@router.get("/carteira")
async def carteira(user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not await _estado() or not B.CONTEXTO:
        return ok({"pronto": False, "passo": K.PASSO})
    return ok({"pronto": True, "frescura": _frescura(), **guarda.ver(db, user)})


@router.get("/plano")
async def plano_(valor: float = 0, onde: str = "tudo", partes: int = 1, pct: float | None = None, sym: str | None = None, user: User = Depends(current_user)):
    """Quanto queres investir: em quê, com que percentagem vendes se subir e com que percentagem sais se descer."""
    e = await _estado()
    if not e or not B.CONTEXTO:
        return ok({"pronto": False, "passo": K.PASSO})
    if not 1 <= valor <= 10_000_000 or onde not in ("tudo", "acoes", "cripto") or not 1 <= partes <= 5:
        raise HTTPException(422, "Escreve um valor em euros entre 1 e 10 milhões.")
    lst = e["lista"]
    if sym and sym.upper() not in {x["sym"] for x in lst}:
        a = B.avaliar(sym.upper()) if sym.upper() in D.FECHOS else None
        lst = [a] if a else lst
    return ok({"pronto": True, "frescura": _frescura(), **P.fazer(lst, valor, onde, partes, pct, sym.upper() if sym else None)})


@router.get("/provas")
async def provas(user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    return ok({"passado": {c: B.prova(c) for c in ("stock", "crypto")}, "modos": {c: {m: {**{k: B.PROVAS[c][m]["sig"][k] for k in ("pos", "alvo", "ret", "d", "depois")}, "ano": B.PROVAS[c][m]["yr"], "queda": B.PROVAS[c][m]["dd"]} for m in B.PLANOS} for c in ("stock", "crypto")},
               "dividir": B.PROVAS["dividir"], "nunca": B.PROVAS["nunca"], "custos": B.CUSTO})


# ------------------------------------------------------------------ preferências: quanto tens, em quantas partes, favoritas e modo de venda
PARTES = {"stock": 5, "crypto": 3}


def _pref(db: Session, user: User) -> dict:
    from ..services.prices import get_state

    p = get_state(db, f"v2pref:{user.id}") or {}
    return {"capital": p.get("capital") or {"stock": 0, "crypto": 0}, "partes": {**PARTES, **(p.get("partes") or {})}, "fav": p.get("fav") or [], "modo": B.modo()}


def _lugares(p: dict, itens: list[dict]) -> dict:
    """Cada classe tem um número de lugares do mesmo tamanho. Uma compra ocupa um; quando vendes, fica livre."""
    out = {}
    for c in ("stock", "crypto"):
        o = {}
        for i in itens:
            if (i["sym"] in D.CRIPTO) == (c == "crypto") and i["origem"] != "carteira":
                o.setdefault(i["sym"], i["nome"])
        n = p["partes"][c]
        out[c] = {"total": n, "ocupados": [{"sym": s, "nome": x} for s, x in o.items()], "livres": max(0, n - len(o)), "valor": round(p["capital"].get(c, 0) / n, 2) if p["capital"].get(c) else None}
    return out


class Pref(BaseModel):
    capital: dict[str, float] | None = None
    partes: dict[str, int] | None = None
    modo: str | None = None
    fav: str | None = None  # põe ou tira esta favorita


@router.get("/preferencias")
async def preferencias(user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = _pref(db, user)
    g = guarda.ver(db, user) if B.CONTEXTO else {"itens": []}
    leves = {x["sym"]: _leve(x) for x in K.ESTADO.get("lista") or []}
    return ok({**p, "lugares": _lugares(p, g["itens"]), "favoritas": [leves[s] for s in p["fav"] if s in leves], "dividir": B.PROVAS["dividir"], "sair": B.PROVAS["nunca"]["crypto"]["sair"],
               "modos": {c: {m: {**{k: B.PROVAS[c][m]["sig"][k] for k in ("pos", "alvo", "ret", "d", "depois")}, "ano": B.PROVAS[c][m]["yr"], "queda": B.PROVAS[c][m]["dd"]} for m in B.PLANOS} for c in ("stock", "crypto")}})


@router.post("/preferencias")
async def muda_preferencias(b: Pref, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services.prices import set_state

    p = _pref(db, user)
    if b.capital:
        p["capital"] = {c: max(0.0, min(1e9, float(b.capital.get(c, p["capital"].get(c, 0)) or 0))) for c in ("stock", "crypto")}
    if b.partes:
        p["partes"] = {c: max(1, min(12, int(b.partes.get(c, p["partes"][c])))) for c in ("stock", "crypto")}
    if b.fav:
        s = b.fav.upper()
        if not re.fullmatch(r"[A-Z0-9.\-]{1,12}", s):
            raise HTTPException(404, "Não conheço esse símbolo.")
        p["fav"] = [x for x in p["fav"] if x != s] if s in p["fav"] else [*p["fav"], s][-60:]
    set_state(db, f"v2pref:{user.id}", {k: p[k] for k in ("capital", "partes", "fav")})
    db.commit()
    if b.modo and b.modo in B.PLANOS and b.modo != B.modo():
        B.muda_modo(b.modo)
        if K.ESTADO.get("lista"):
            async with K.lock():
                await asyncio.to_thread(K.decidir)
    return await preferencias(user, db)



class Frase(BaseModel):
    texto: str = Field(min_length=1, max_length=600)
    voz: str = Field(default="M5", max_length=4)


@router.get("/voz")
async def voz_(tentar: bool = False, user: User = Depends(current_user)):
    """A voz natural: em que ponto está a instalação e que vozes há."""
    e = await asyncio.to_thread(V.prepara, tentar)
    return ok({**{k: e[k] for k in ("fase", "parte", "erro")}, "vozes": [{"id": k, "nome": n, "quem": q} for k, (n, q) in V.VOZES.items()]})


@router.post("/voz")
async def voz_diz(b: Frase, user: User = Depends(current_user)):
    if V.ESTADO["fase"] != "pronta":
        raise HTTPException(409, "A voz natural ainda não está pronta.")
    try:
        return ok(await asyncio.to_thread(V.fala, b.texto, b.voz))
    except ValueError as e:
        raise HTTPException(422, "Não há nada para dizer.") from e
    except Exception as e:  # noqa: BLE001 — a página passa para a voz do sistema
        log.exception("voz natural")
        raise HTTPException(503, "A voz natural falhou.") from e


@router.get("/voz/{ch}.wav")
async def voz_som(ch: str, user: User = Depends(current_user)):
    from fastapi.responses import FileResponse

    f = V.ficheiro(ch)
    if not f:
        raise HTTPException(404, "Esse som já não existe.")
    return FileResponse(f, media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})


class Msg(BaseModel):
    texto: str = Field(min_length=1, max_length=2000)
    historico: list[dict] = Field(default_factory=list, max_length=20)


def _procura(db: Session, q: str) -> tuple[str, str] | None:
    """O símbolo de uma empresa pelo nome, no diretório das bolsas dos EUA."""
    from sqlalchemy import select

    from ..models import SymbolDirectory

    if len(q) < 3:
        return None
    rows = db.execute(select(SymbolDirectory.symbol, SymbolDirectory.description).where(SymbolDirectory.description.ilike(f"{q}%")).limit(40)).all()
    v = [(s, (n or s).split(" - ")[0]) for s, n in rows if re.fullmatch(r"[A-Z]{1,5}", s) and re.match(rf"{re.escape(q)}\b", n or "", re.I) and not re.search(r"\b(warrants?|units?|rights?|notes?|preferred|etf|fund)\b", n or "", re.I)]
    return min(v, key=lambda x: (len(x[1]), len(x[0]))) if v else None


@router.post("/perguntar")
async def perguntar(m: Msg, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    if B.CONTEXTO and (alvo := vigias.pedido(m.texto)):  # "avisa-me quando…": em vez de responder, fica à espreita
        x = vigias.nova(db, user.id, m.texto, alvo)
        if x:
            db.commit()
            on = alerts.get(db, user.id).get("on")
            fim = " Recebes o aviso no telemóvel." if on else " Fica escrito aqui na app. Para receberes no telemóvel, liga os avisos nos Ajustes."
            tx = f"{x['t']}: isso já acontece agora. Aviso-te se sair e voltar." if alvo["tipo"] == "preco" and x["k"] == "sim" else f"Combinado. Aviso-te quando {vigias.o_que(alvo)}. Neste momento, {x['t']}.{fim}"
            return ok({**conversa.VAZIO, "texto": tx, "vigia": {"id": x["id"], "o_que": vigias.o_que(alvo)}, "seguir": ["O que compro hoje?", "Como está o mercado?"]})
    g = guarda.ver(db, user) if B.CONTEXTO else None
    r = await conversa.responder(m.texto, m.historico, g, _lugares(_pref(db, user), (g or {"itens": []})["itens"]), lambda: resumo_de(db, user), lambda: erros.lista(_ops(db, user)), lambda q: _procura(db, q), lambda s: (_europa(db, s, D.tipo(s)) or {}).get("sym"))
    if r.get("relatorio"):
        r["relatorio"]["id"] = relatorios.novo(db, user.id, r["relatorio"])
        r["relatorio"]["guardado"] = False
    if alvo := vigias.de_pedido(r.get("pedido")):
        ja = next((x["id"] for x in vigias.itens(db, user.id) if x["alvo"] == alvo and not x.get("feita")), None)
        r["vigiavel"] = {"alvo": alvo, "o_que": vigias.o_que(alvo), "id": ja}
    return ok(r)


class Vigia(BaseModel):
    texto: str = Field(min_length=1, max_length=2000)
    alvo: dict


def _vigias(db: Session, user: User) -> dict:
    return {"itens": vigias.vista(db, user.id), "avisos": bool(alerts.get(db, user.id).get("on"))}


@router.get("/vigias")
async def vigias_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    return ok(_vigias(db, user))


@router.post("/vigias")
async def vigia_nova(b: Vigia, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    alvo = vigias.valida(b.alvo)
    x = vigias.nova(db, user.id, b.texto, alvo) if alvo else None
    if not x:
        raise HTTPException(422, "Não consigo vigiar isso neste momento.")
    db.commit()
    segundo.apressa(db)
    return ok({"id": x["id"], **_vigias(db, user)})


@router.delete("/vigias/{i}")
def vigia_tira(i: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    vigias.tira(db, user.id, i)
    db.commit()
    segundo.apressa(db)
    return ok(_vigias(db, user))


@router.get("/duelo")
async def duelo_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """As tuas compras ao lado do que a app dizia nos mesmos dias."""
    if not await _estado() or not B.CONTEXTO:
        return ok({"pronto": False, "passo": K.PASSO})
    v = [{"sym": i["sym"], "dia": str(i["desde"])[:10], "ret": round((i["ganho_pct"] or 0) / 100, 4), "aberta": True} for i in guarda.ver(db, user)["itens"] if i["desde"] and i["ganho_pct"] is not None and not (i.get("engano") and not i["engano"]["total"])]
    v += [{"sym": o["symbol"], "dia": (o.get("opened_at") or o["closed_at"])[:10], "ret": round(o["ret"] / 100, 4), "aberta": False} for o in _ops(db, user) if o.get("closed_at")]
    return ok({"pronto": True, **await duelo.ver(v)})


class Liga(BaseModel):
    token: str | None = Field(default=None, max_length=200)


def _nuvem(st: dict, sg: dict | None = None) -> dict:
    from ..config import get_settings

    sg = sg or {}
    return {"segundo": {**{k: sg.get(k) for k in ("vivo", "erro", "desde", "precos")}, "on": segundo.ligado(sg), "a_trabalhar": segundo.vivo(sg), "tem_codigo": bool(get_settings().ha_cloudflare_token)}, **{k: st.get(k) for k in ("on", "repo", "pagina", "vivo", "erro", "desde")}, "a_trabalhar": github.vivo(st), "tem_codigo": bool(github._token())}


@router.get("/nuvem")
def nuvem_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services.prices import get_state

    return ok(_nuvem(get_state(db, github.CHAVE), get_state(db, segundo.CHAVE)))


@router.post("/nuvem/ligar")
async def nuvem_liga(b: Liga, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Liga o vigia no GitHub do próprio. O código de acesso fica no .env deste computador e nunca volta à página."""
    from ..config import get_settings
    from .admin import write_env

    t = (b.token or "").strip() or github._token()
    if not re.fullmatch(r"[A-Za-z0-9_]{20,200}", t or ""):
        raise HTTPException(422, "Cola o código que o GitHub te deu. Começa por ghp_ ou github_pat_.")
    try:
        st = await github.ligar(db, user.id, t)
    except github.Erro as e:
        raise HTTPException(422, str(e)) from e
    if t != get_settings().ha_github_token:
        write_env({"HA_GITHUB_TOKEN": t})
        get_settings.cache_clear()
    return ok(_nuvem(st, get_state(db, segundo.CHAVE)))


@router.post("/nuvem/desligar")
async def nuvem_desliga(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Desliga tudo: sem a análise no GitHub, o vigia ao segundo não tem o que vigiar."""
    try:
        sg = await segundo.desligar(db) if segundo.ligado(get_state(db, segundo.CHAVE)) else {}
        return ok(_nuvem(await github.desligar(db), sg))
    except (github.Erro, segundo.Erro) as e:
        raise HTTPException(422, str(e)) from e


class Palavra(BaseModel):
    palavra: str = Field(min_length=8, max_length=200)


async def _entrada(db: Session, user: User) -> dict:
    from ..services.prices import get_state

    st, sg = get_state(db, cofre.CHAVE) or {}, get_state(db, segundo.CHAVE)
    db.commit()
    g = await cofre.guardado(sg) if st.get("k") and segundo.ligado(sg) else None
    return {"on": bool(st.get("k")), "pode": segundo.ligado(sg), "email": user.email, "em": st.get("em"), "dentro": [{"nome": s.get("n"), "em": datetime.fromtimestamp(s["em"] / 1000, timezone.utc).isoformat(timespec="seconds")} for s in (g or {}).get("sessoes") or []]}


@router.get("/entrada")
async def entrada(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """O login da página do telemóvel: se já há palavra-passe e que aparelhos estão dentro."""
    return ok(await _entrada(db, user))


@router.post("/entrada")
async def entrada_escolhe(b: Palavra, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from ..services.prices import get_state

    sg = get_state(db, segundo.CHAVE)
    if not segundo.ligado(sg):
        raise HTTPException(422, "Primeiro liga a app na internet e os preços ao segundo, nos passos 1 e 2.")
    if len(set(b.palavra)) < 4 or b.palavra.lower() in (user.email.lower(), user.email.split("@")[0].lower(), "12345678", "password", "palavrapasse"):
        raise HTTPException(422, "Essa é fácil de adivinhar. Escolhe outra.")
    try:
        await cofre.escolhe(db, sg, user.email, b.palavra)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    github.apressa()  # a página passa a ser escrita já com a chave nova
    return ok(await _entrada(db, user))


@router.delete("/entrada")
async def entrada_tira(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from ..services.prices import get_state

    try:
        await cofre.tira(db, get_state(db, segundo.CHAVE))
    except (ValueError, httpx.HTTPError, KeyError, TypeError) as e:
        raise HTTPException(422, str(e) if isinstance(e, ValueError) else "O vigia da Cloudflare não respondeu. Tenta outra vez daqui a pouco.") from e
    github.apressa()
    return ok(await _entrada(db, user))


@router.post("/segundo/ligar")
async def segundo_liga(b: Liga, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Põe o vigia ao segundo na Cloudflare do próprio. O código de acesso fica no .env deste computador e nunca volta à página."""
    from ..config import get_settings
    from .admin import write_env

    t = (b.token or "").strip() or get_settings().ha_cloudflare_token
    if not re.fullmatch(r"[A-Za-z0-9_-]{30,200}", t or ""):
        raise HTTPException(422, "Cola o código que a Cloudflare te deu, inteiro.")
    try:
        sg = await segundo.ligar(db, user.id, t)
    except segundo.Erro as e:
        raise HTTPException(422, str(e)) from e
    if t != get_settings().ha_cloudflare_token:
        write_env({"HA_CLOUDFLARE_TOKEN": t})
        get_settings.cache_clear()
    github.apressa()  # a análise do GitHub fica a saber para onde manda os preços a vigiar
    return ok(_nuvem(get_state(db, github.CHAVE), sg))


@router.post("/segundo/desligar")
async def segundo_desliga(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    try:
        sg = await segundo.desligar(db)
    except segundo.Erro as e:
        raise HTTPException(422, str(e)) from e
    github.apressa()
    return ok(_nuvem(get_state(db, github.CHAVE), sg))


@router.get("/relatorios")
def relatorios_(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ok(relatorios.lista(db, user.id))


@router.get("/relatorios/{i}")
async def relatorio(i: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    await _estado()
    r = relatorios.abre(db, user.id, i)
    if not r:
        raise HTTPException(404, "Esse relatório já não existe.")
    return ok(r)


class MudaRel(BaseModel):
    guardado: bool | None = None
    titulo: str | None = Field(default=None, max_length=120)


@router.put("/relatorios/{i}")
def relatorio_muda(i: str, b: MudaRel, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        x = relatorios.muda(db, user.id, i, b.guardado, b.titulo)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if not x:
        raise HTTPException(404, "Esse relatório já não existe.")
    return ok(x)


@router.delete("/relatorios/{i}")
def relatorio_apaga(i: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not relatorios.apaga(db, user.id, i):
        raise HTTPException(404, "Esse relatório já não existe.")
    return ok({"apagado": True})


@router.post("/atualizar")
async def atualizar(user: User = Depends(current_user)):
    """Botão Atualizar: notícias e preços já, e nova decisão."""
    n = await K.noticias_rapidas(tudo=True)
    await K.precos(forca=True)
    return ok({"noticias": n["novas"], "frescura": _frescura()})


