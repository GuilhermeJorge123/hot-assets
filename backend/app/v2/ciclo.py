"""O relógio da v2: atualiza preços e notícias, relê o mercado e volta a decidir. Tudo leve, para correr a cada minuto."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date

from ..db import session_scope
from ..models import utcnow
from ..services import earnings
from ..services.market import is_us_market_open
from ..services.prices import get_state, set_state
from . import cerebro as B
from . import dados as D
from . import leitura as L
from . import conselho, diario, escola, voz
from . import empresa, valor
from . import confere
from . import mundo as M
from . import noticias as Q

log = logging.getLogger(__name__)
ESTADO: dict = {}
REPETIDAS = {"GOOG"}  # a outra classe de ações da mesma empresa: nas listas entra só uma
PASSO = {"texto": "A ligar às fontes", "n": 0}
_lock: asyncio.Lock | None = None
_ult = {"acoes": 0.0, "hist": 0.0, "cripto": 0.0, "sent": 0.0, "agenda": 0.0, "empresa": 0.0, "guardar": 0.0, "conselho": 0.0, "alvos": 0.0}

def lock() -> asyncio.Lock:
    global _lock
    _lock = _lock or asyncio.Lock()
    return _lock


def carregar() -> None:
    if not ESTADO:
        ESTADO.update(D.ler("estado.json"))
    D.carregar()
    if ESTADO.get("lista") and ESTADO.get("ctx") and not B.CONTEXTO:  # reabertura: responde já com a última análise, enquanto chega a nova
        B.preparar(ESTADO["clima"], ESTADO["temas"], Q.indice(), ESTADO["ctx"]["resultados"])
        B.CONTEXTO["rank_vol"] = ESTADO["ctx"]["rank_vol"]
        B.CONTEXTO["compras"] = ESTADO["ctx"].get("compras") or {}
        B.CONTEXTO["contra"] = ESTADO["ctx"].get("contra")


def decidir() -> dict:
    """Relê tudo o que se sabe e refaz decisões e notas (cerca de 1 segundo)."""
    carregar()
    sent, macro = D.META.get("sent") or {}, D.META.get("agenda") or []
    with session_scope() as s:
        tms = M.temas(s)
        nts = L.indice(s)
        res = {x["symbol"]: x["date"] for x in earnings.upcoming(s, 45)}
        cl = M.clima(sent, tms)
        ag = M.agenda(s, macro)
        nn = get_state(s, "last_news_update").get("at")
    B.preparar(cl, tms, nts, res)
    antes_c, B.CONTEXTO["contra"] = B.CONTEXTO.get("contra"), None
    lista = B.escolhe_contra(B.ordenar([x for x in (B.avaliar(y) for y in [*(s for s in D.UNIVERSO if s not in REPETIDAS), *D.ETFS, *D.CRIPTO]) if x]), antes_c)
    acoes = [x for x in lista if x["tipo"] != "crypto"]
    cripto = [x for x in lista if x["tipo"] == "crypto"]
    antes = {x["sym"]: x for x in ESTADO.get("lista") or []}
    hoje = date.today().isoformat()
    B.CONTEXTO["compras"] = {x["sym"]: hoje for x in lista if x["decisao"] == "comprar"}
    reg = _registo(antes, lista, acoes, cripto, tms)
    novo = {"em": D.agora(), "noticias_em": nn and nn + "Z", "clima": cl, "temas": tms, "agenda": ag, "lista": lista, "registo": reg,
            "acao": B.analise(acoes[0]["sym"], None, acoes) if acoes else None, "cripto": B.analise(cripto[0]["sym"], None, cripto) if cripto else None,
            "bolsa_aberta": is_us_market_open(utcnow()),
            "contas": Q.contas(),
            "ctx": {"resultados": res, "rank_vol": B.CONTEXTO["rank_vol"], "compras": B.CONTEXTO["compras"], "contra": B.CONTEXTO.get("contra")}}
    ESTADO.update(novo)  # sem o esvaziar primeiro: quem estiver a ler nesse instante nunca encontra a app vazia
    for k in set(ESTADO) - set(novo):
        ESTADO.pop(k, None)
    D.gravar("estado.json", ESTADO)
    return novo


def _trocou() -> None:
    m = escola.ler()
    x = m["trocas"][-1] if m["trocas"] else None
    if x and x["dia"] == m["vista"]:
        ESTADO["registo"] = [*(ESTADO.get("registo") or []), {"em": D.agora(), "sym": None, "tipo": "crypto", "tom": 1, "texto": escola.frase(x)}]


async def _aprender() -> None:
    """O conselho guarda o que cada especialista disse hoje e corrige-se com os casos que já têm desfecho."""
    nts = B.CONTEXTO.get("noticias") or {}
    await asyncio.to_thread(conselho.guardar_casos, ESTADO["lista"], B.CONTEXTO, ESTADO["bolsa_aberta"], B._temas_do, lambda s: L.ler(s, nts.get(s) or []))
    if not D.travado():
        await asyncio.gather(*(D.velas_acao(s, max_age=12 * 3600) for s in conselho.por_decidir()))
    r = await asyncio.to_thread(conselho.corrigir)
    if r:
        log.info("conselho: aprendi com %s", r)


def _registo(antes: dict, lista: list[dict], acoes: list, cripto: list, tms: list) -> list[dict]:
    """O que mudou: só coisas que interessam a quem decide (novas compras, compras que deixaram de o ser, novo n.º 1, novos temas)."""
    reg = list(ESTADO.get("registo") or [])
    if antes:
        for x in lista:
            v = antes.get(x["sym"])
            if v and v["decisao"] != x["decisao"] and "comprar" in (v["decisao"], x["decisao"]):
                t = f"{x['nome']} passou a compra, com nota {x['nota']}." if x["decisao"] == "comprar" else f"{x['nome']} deixou de ser compra."
                reg.append({"em": D.agora(), "sym": x["sym"], "tipo": x["tipo"], "tom": 1 if x["decisao"] == "comprar" else -1, "texto": t})
        tv = {t["id"]: t["texto"] for t in ESTADO.get("temas") or []}
        for t in tms[:6]:
            if t["id"] in tv and tv[t["id"]] != t["texto"]:
                reg.append({"em": D.agora(), "sym": None, "tipo": "mundo", "tom": t["acoes"] or t["cripto"], "texto": f"{t['tema']}: {t['texto']}."})
    return reg[-60:]


async def noticias_rapidas(tudo: bool = False) -> dict:
    """Uma passagem do motor de notícias: fontes diretas, mundo, ativos em destaque, os que tens e mais um bloco dos outros."""
    alvos = []
    t = time.time()
    if tudo or t - _ult["alvos"] > 300:
        _ult["alvos"] = t
        for x in (ESTADO.get("lista") or []):
            if x["tipo"] == "crypto" and len([a for a in alvos if a in D.CRIPTO]) < 3 or x["tipo"] == "stock" and len([a for a in alvos if a not in D.CRIPTO]) < 6:
                alvos.append(x["sym"])
        alvos += [s for s in _compradas() if s not in alvos and s in {**D.UNIVERSO, **D.CRIPTO}][:8]
    r = await Q.recolher(alvos)

    def marca():
        with session_scope() as s:
            st = get_state(s, "last_news_update") or {}
            set_state(s, "last_news_update", {**st, "at": utcnow().isoformat(), "new": r["novas"], "fetched": r.get("lidas", 0)})
    if r["fontes_ok"]:
        await asyncio.to_thread(marca)
    return {"alvos": alvos, **r}


def _interessam(n: int) -> list[str]:
    """Ações por ordem de interesse: as que tens, as favoritas e as mais bem colocadas."""
    from sqlalchemy import select

    from ..models import User

    fav = []
    with session_scope() as s:
        for u in s.scalars(select(User.id)).all():
            fav += (get_state(s, f"v2pref:{u}") or {}).get("fav") or []
    v = [*_compradas(), *fav, *[x["sym"] for x in ESTADO.get("lista") or [] if x["tipo"] == "stock"]]
    return [s for s in dict.fromkeys(v) if s in D.FECHOS and s not in D.CRIPTO and "=" not in s][:n]


def _compradas() -> list[str]:
    from sqlalchemy import select

    from ..models import User

    out = []
    with session_scope() as s:
        for u in s.scalars(select(User.id)).all():
            out += [o["symbol"] for o in (get_state(s, f"ops:{u}") or {}).get("items") or [] if o.get("status") != "closed"]
            out += [p["symbol"] for p in (get_state(s, f"nostop:{u}") or {}).get("positions") or []]
    return list(dict.fromkeys(out))


async def precos(forca: bool = False) -> dict:
    """Preços de agora e, quando faz falta, histórico, velas, sentimento e agenda. Depois volta a decidir."""
    async with lock():
        carregar()
        t = time.time()
        if not any(len(D.FECHOS.get(x) or []) > 260 for x in D.UNIVERSO):
            with session_scope() as s:
                n = await asyncio.to_thread(D.semear, s)
            log.info("v2: %s ações com histórico já guardado", n)
        velho = D.META.get("historico") is None or D.META["historico"][:10] < date.today().isoformat() or len(D.FECHOS) < 400
        if velho and t - _ult["hist"] > 900:
            _ult["hist"] = t
            PASSO.update(texto="A ler dois anos de preços de 400 ações", n=1)
            await D.historico_acoes()
        if t - _ult["cripto"] > 900:
            PASSO.update(texto="A ler a história das criptomoedas", n=2)
            if await D.historico_cripto():
                _ult["cripto"] = t
        else:
            await D.precos_cripto()
        cad = 110 if is_us_market_open(utcnow()) else 900
        if forca or t - _ult["acoes"] > cad:
            _ult["acoes"] = t
            PASSO.update(texto="A atualizar os preços da bolsa", n=3)
            if not await D.precos_acoes():
                await D.reserva_acoes([x["sym"] for x in ESTADO.get("lista") or [] if x["tipo"] != "crypto"])
        if t - _ult["sent"] > 3600:
            _ult["sent"] = t
            s_ = await D.sentimento_cripto()
            if s_:
                D.META["sent"] = s_
        if t - _ult["agenda"] > 6 * 3600:
            _ult["agenda"] = t
            a_ = await D.agenda_macro()
            if a_ is not None:
                D.META["agenda"] = a_
            else:
                _ult["agenda"] = t - 5.5 * 3600  # falhou: volta a tentar daqui a meia hora
        if t - _ult["empresa"] > 1800:
            _ult["empresa"] = t
            asyncio.create_task(valor.passo(_interessam(40), 6))
            asyncio.create_task(empresa.passo())  # em paralelo: não atrasa a decisão
        if D.fase() or D.META.get("fora"):  # antes da abertura e depois do fecho: as que tens, as que marcaste e as que estão à frente
            await D.fora_de_horas(_interessam(28))
        try:
            if await asyncio.to_thread(escola.rever):  # uma vez por semana: a maneira de escolher a cripto do momento ainda é a melhor?
                _trocou()
        except Exception:  # noqa: BLE001 — aprender nunca pode travar a análise
            log.exception("v2: escola")
        PASSO.update(texto="A comparar todas e a decidir", n=4)
        await asyncio.to_thread(decidir)
        # velas completas das que estão à frente: medem a oscilação que define o preço de venda
        # repete até a frente assentar: com a oscilação verdadeira, uma pode cair e outra, ainda por medir, subir para o lugar dela
        for _ in range(4):
            faltam = [x["sym"] for x in ESTADO["lista"] if x["tipo"] != "crypto" and (x["decisao"] == "comprar" or x["nota"] >= 55)][:12]
            faltam = [x for x in faltam if time.time() - (D.VELAS.get(x) or {"at": 0})["at"] > 3000]
            if not faltam or D.travado():
                break
            await asyncio.gather(*(D.velas_acao(x) for x in faltam))
            await asyncio.to_thread(decidir)
        if await confere.passo(ESTADO["lista"]):  # o preço da n.º 1 é sempre visto numa segunda fonte
            await asyncio.to_thread(decidir)
        try:
            await diario.passo(ESTADO["lista"], ESTADO["bolsa_aberta"])
        except Exception:  # noqa: BLE001 — a prova diária nunca pode travar a análise
            log.exception("v2: prova diária")
        if t - _ult["conselho"] > 1500:
            _ult["conselho"] = t
            try:
                await _aprender()
            except Exception:  # noqa: BLE001 — aprender nunca pode travar a análise
                log.exception("v2: conselho")
        if t - _ult["guardar"] > 600:
            _ult["guardar"] = t
            await asyncio.to_thread(D.guardar)
        await asyncio.to_thread(voz.descansa)
        PASSO.update(texto="Pronto", n=5)
        return {"ativos": len(ESTADO["lista"]), "acao": (ESTADO["acao"] or {}).get("sym"), "cripto": (ESTADO["cripto"] or {}).get("sym")}
