"""O vigia: a mesma app, a correr no GitHub de 15 em 15 minutos, mesmo com o Mac desligado.

Cada volta: lê preços e notícias, decide com as mesmas regras, envia os avisos para o telemóvel e escreve a página (ficheiros JSON).
Os ficheiros são públicos, por isso escrevem-se com um utilizador vazio e, com a palavra-passe do telemóvel escolhida, saem todos fechados.
As compras do dono só servem para os avisos e para as contas da carteira, que seguem cifradas para o vigia dele: nunca chegam a um ficheiro
nem ao registo da execução, que também é público.

    python -m app.v2.nuvem site/dados
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("vigia")
PAGINA, AVISOS = "pagina@vigia.local", "avisos@vigia.local"
ROTAS = ["/api/v2/estado", "/api/v2/agora", "/api/v2/mapa", "/api/v2/diario", "/api/v2/lista?tipo=stock", "/api/v2/lista?tipo=crypto", "/api/v2/lista?tipo=etf", "/api/v2/noticias", "/api/v2/mercado", "/api/v2/provas", "/api/v2/erros", "/api/v2/escola", "/api/v2/conselho", "/api/v2/preferencias", "/api/brands"]
VALOR = 1000
MINHAS = ["/api/v2/carteira", "/api/ops", "/api/v2/duelo", "/api/v2/erros", "/api/v2/resumo"]  # o que só o dono vê, no telemóvel dele


def nome_de(rota: str) -> str:
    """O ficheiro de cada pedido. O mesmo nome é calculado na página (lib/api.ts)."""
    return re.sub(r"[^a-z0-9]+", "_", rota.lower().removeprefix("/api/")).strip("_") + ".json"


def _utilizador(email: str):
    from sqlalchemy import select

    from ..db import session_scope
    from ..models import User, UserSettings

    with session_scope() as s:
        u = s.scalar(select(User).where(User.email == email))
        if not u:
            u = User(email=email, password_hash="!", display_name="Vigia", is_admin=False)
            s.add(u)
            s.flush()
            if not s.get(UserSettings, u.id):
                s.add(UserSettings(user_id=u.id))
        return u.id


_VIG: dict = {}  # o vigia ao segundo do dono, se o tiver: para onde se manda a lista de preços a vigiar
_CHAVE: list[bytes] = []  # a chave que fecha a página, quando o dono já escolheu a palavra-passe
_PUB: dict = {}  # o que a página precisa para um telemóvel se dar a conhecer: chaves públicas e quem já está ligado


def _dono(uid: str) -> bool:
    """Põe no sítio o que o Mac mandou, cifrado, para se poder avisar: compras em aberto, favoritas e os telemóveis a avisar."""
    from ..db import session_scope
    from ..services import alerts
    from ..services.prices import get_state, set_state

    from . import cerebro as B
    from . import diario, push, segundo, vigias

    try:
        d = json.loads(os.environ.get("HA_DONO") or "{}")
        diario.juntar(json.loads(os.environ.get("HA_DIARIO") or "[]"))
    except ValueError:
        return False
    _CHAVE[:] = [push.de64(x)] if (x := os.environ.get("HA_PAGINA") or "") else []
    if d.get("modo") != B.modo():
        B.muda_modo(d.get("modo") or "")
    _VIG.clear()
    if d.get("vigia"):
        _VIG.update(on=True, **d["vigia"])
        _PUB["ao_vivo"] = d["vigia"]["url"].replace("http", "ws", 1) + "/ao-vivo"
    pu = d.get("push") or {}
    if pu.get("pub"):
        _PUB.update(chave=pu["pub"], cifra=pu["cpub"], caixa=pu["caixa"], ligados=[push.marca(q) for q in pu.get("subs") or []], mortos=[])
    if not d.get("on") or not pu.get("subs"):
        return False
    with session_scope() as s:
        set_state(s, f"ops:{uid}", {"items": d.get("ops") or []})
        set_state(s, f"nostop:{uid}", d.get("usdc") or {})
        set_state(s, f"v2pref:{uid}", {**(get_state(s, f"v2pref:{uid}") or {}), "fav": d.get("fav") or []})
        vigias.junta(s, uid, d.get("vigias") or [])
        st = alerts.get(s, uid)
        set_state(s, f"push:{uid}", pu)
        set_state(s, segundo.CHAVE, dict(_VIG))
        st.update(on=True, hot=d.get("hot", True), manha=d.get("manha", True), click=d.get("pagina"))
        set_state(s, alerts.key(uid), st)
    return True


def _limpar(uid: str) -> None:
    """A memória fica guardada no GitHub entre voltas. O que é do dono sai antes: entra outra vez, cifrado, na volta seguinte."""
    from sqlalchemy import text

    from ..db import get_engine, session_scope
    from ..services import alerts
    from ..services.prices import get_state, set_state

    with session_scope() as s:
        for k in (f"ops:{uid}", f"nostop:{uid}", f"push:{uid}", "segundo"):  # as perguntas à espreita ficam: só têm símbolos e decisões
            set_state(s, k, {})
        set_state(s, f"v2pref:{uid}", {**(get_state(s, f"v2pref:{uid}") or {}), "fav": []})
        st = alerts.get(s, uid)
        st.update(on=False, click=None)
        set_state(s, alerts.key(uid), st)
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        c.execute(text("VACUUM"))
        c.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))


async def _livro(uid: str) -> bool:
    """As compras do dono, tal como estão no cofre (o telemóvel pode ter mudado alguma com o Mac desligado)."""
    from ..db import session_scope
    from ..services.prices import set_state
    from . import cofre

    if not _CHAVE or not _VIG:
        return False
    g = await cofre.guardado(_VIG)
    lv = (g or {}).get("livro")
    if not lv:
        return False
    try:
        ops = [o for o in (cofre.limpa(z) for z in cofre.abre(_CHAVE[0], base64.b64decode(lv["c"]))["ops"]) if o]
    except (ValueError, KeyError, TypeError, OSError):
        log.warning("a carteira do cofre não abriu com esta chave")
        return False
    with session_scope() as s:
        set_state(s, f"ops:{uid}", {"items": ops})
    return True


async def _carteira(uid: str) -> None:
    """As contas da carteira do dono, cifradas, para o vigia guardar. Nunca passam pela página pública."""
    import httpx

    from ..db import session_scope
    from ..main import app
    from ..models import User
    from ..security import current_user
    from . import cofre, segundo

    with session_scope() as s:
        u = s.get(User, uid)
        _ = u.settings and u.settings.prefs
        s.expunge(u)
    app.dependency_overrides[current_user] = lambda: u
    x = {}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://vigia", headers={"X-HA-Client": "1"}, timeout=60) as c:
            for r in MINHAS:
                try:
                    q = await c.get(r)
                    if q.status_code == 200:
                        x[r] = q.json()
                except Exception as e:  # noqa: BLE001
                    log.warning("carteira %s: %s", r.split("/")[-1], type(e).__name__)
    finally:
        app.dependency_overrides.pop(current_user, None)
    em = datetime.now(timezone.utc).isoformat(timespec="seconds")
    foi = await segundo.manda(_VIG, "/carteira", {"em": em, "c": base64.b64encode(cofre.fecha(_CHAVE[0], {"em": em, "x": x})).decode()})
    log.info("carteira: %s", "entregue" if foi else "não entregue")


async def _do_dono(uid: str) -> None:
    """Preços do que ele tem ou vigia e que não está entre as que a app segue. Não entram em nenhuma lista da página."""
    from ..db import session_scope
    from ..services.prices import get_state
    from . import dados as D
    from . import vigias

    with session_scope() as s:
        ops = (get_state(s, f"ops:{uid}") or {}).get("items") or []
        q = {o.get(k) for o in ops for k in ("symbol", "buy_symbol")} | set((get_state(s, f"v2pref:{uid}") or {}).get("fav") or [])
        q |= {y for x in vigias.itens(s, uid) for y in [*(x["alvo"].get("syms") or []), x["alvo"].get("sym")]}
    falta = sorted(x for x in q if x and x not in D.UNIVERSO and x not in D.CRIPTO and (x not in D.FECHOS or D.tipo(x) == "stock"))[:30]
    if falta:
        try:
            await asyncio.wait_for(D.historico_acoes(falta), 60)
        except Exception as e:  # noqa: BLE001
            log.info("preços extra: %s", type(e).__name__)


async def pensar() -> None:
    from ..db import session_scope
    from ..services import earnings
    from ..services.prices import get_state
    from . import ciclo as K
    from . import empresa, valor

    K.carregar()
    if not K.ESTADO.get("lista"):
        await K.precos(forca=True)
    K._interessam = lambda n: [x["sym"] for x in K.ESTADO.get("lista") or [] if x["tipo"] == "stock"][:n]  # nada na página pode denunciar o que o dono tem
    try:
        with session_scope() as s:
            em = (get_state(s, earnings.KEY) or {}).get("at")
        if not em or datetime.now(timezone.utc) - datetime.fromisoformat(em) > timedelta(hours=10):
            await asyncio.wait_for(earnings.refresh(), 90)
    except Exception as e:  # noqa: BLE001
        log.info("resultados: %s", type(e).__name__)
    try:
        await asyncio.wait_for(K.noticias_rapidas(tudo=True), 240)
    except Exception as e:  # noqa: BLE001
        log.info("notícias: %s", type(e).__name__)
    await asyncio.wait_for(empresa.passo(), 120)
    await K.precos(forca=True)
    try:
        await asyncio.wait_for(valor.passo(K._interessam(60), 25), 90)
    except Exception as e:  # noqa: BLE001
        log.info("valor: %s", type(e).__name__)


def _escreve(saida: Path, nome: str, x) -> None:
    """Com palavra-passe escolhida, cada ficheiro sai fechado: quem abrir a página sem entrar não lê nada."""
    from . import cofre

    if _CHAVE:
        (saida / nome.replace(".json", ".ha")).write_bytes(cofre.fecha(_CHAVE[0], x))
    else:
        (saida / nome).write_text(json.dumps(x, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


async def escrever(uid: str, saida: Path) -> int:
    """Pede à própria app cada página e guarda a resposta."""
    import httpx

    from ..api import v2 as API
    from ..db import session_scope
    from ..main import app
    from ..models import User
    from ..security import current_user
    from . import ciclo as K
    from . import dados as D
    from . import conselho, diario

    with session_scope() as s:
        u = s.get(User, uid)
        _ = u.settings.prefs  # carregado antes de sair da sessão
        s.expunge(u)
    app.dependency_overrides[current_user] = lambda: u
    top = {x["sym"] for x in K.ESTADO["lista"][:24]} | {x["sym"] for x in K.ESTADO["lista"] if x["decisao"] == "comprar"}
    espera, fim = API._sem_esperar, time.time() + 75  # tempo máximo para dados extra: a volta tem de caber em poucos minutos

    async def calmo(chave: str, coro, paciencia: float = 0.9):  # só as que estão à frente é que pedem mais dados
        if not chave.startswith("velas:") and chave.split(":")[-1] in top and not D.travado() and time.time() < fim:
            return await espera(chave, coro, min(8, max(0.1, fim - time.time())))
        return None, True
    API._sem_esperar = calmo
    saida.mkdir(parents=True, exist_ok=True)
    rotas = list(ROTAS)
    for onde in ("tudo", "acoes", "cripto"):
        rotas += [f"/api/v2/plano?valor={VALOR}&onde={onde}&partes={n}" for n in (1, 2, 3, 5)]
    rotas += [f"/api/v2/analise/{x['sym']}" for x in K.ESTADO["lista"]]
    rotas += [f"/api/v2/plano?valor={VALOR}&onde=tudo&partes=1&sym={x['sym']}" for x in K.ESTADO["lista"][:80]]
    n = 0
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://vigia", headers={"X-HA-Client": "1"}, timeout=60) as c:
            feitas = 0
            while feitas < len(rotas):
                r = rotas[feitas]
                feitas += 1
                try:
                    x = await c.get(r)
                except Exception as e:  # noqa: BLE001
                    log.warning("página %s: %s", nome_de(r), type(e).__name__)
                    continue
                if x.status_code != 200:
                    continue
                d = x.json()
                if "/analise/" in r and isinstance(d.get("velas"), list):
                    d["velas"] = d["velas"][-180:]
                    d["completo"] = True
                if "/plano?" in r and "partes=1" in r and "sym=" not in r and "pct=" not in r:  # as outras percentagens de venda
                    for l_ in [*d.get("compras", []), *d.get("perto", [])][:1]:
                        rotas += [f"{r}&pct={o['alvo']}" for o in l_["opcoes"]]
                _escreve(saida, nome_de(r), d)
                n += 1
    finally:
        API._sem_esperar = espera
        app.dependency_overrides.pop(current_user, None)
    _escreve(saida, "conselho_bruto.json", conselho.ler())
    _escreve(saida, "diario_bruto.json", diario.bruto())
    if _PUB.get("chave") or _CHAVE:
        (saida / "avisos.json").write_text(json.dumps({"fechada": bool(_CHAVE), **{k: _PUB[k] for k in ("chave", "cifra", "caixa", "ligados", "ao_vivo") if k in _PUB}}), encoding="utf-8")
    (saida / "vivo.json").write_text(json.dumps({"mortos": _PUB.get("mortos") or [], "em": datetime.now(timezone.utc).isoformat(timespec="seconds"), "versao": app.version, "ficheiros": n}), encoding="utf-8")
    return n


async def volta(saida: Path) -> int:
    from ..db import init_engine, session_scope
    from ..services.prices import ensure_core_assets
    from ..services.scoring import active_methodology

    t = time.time()
    init_engine()
    with session_scope() as s:
        ensure_core_assets(s)
        active_methodology(s)
    pag, avi = _utilizador(PAGINA), _utilizador(AVISOS)
    ha = _dono(avi)
    try:
        return await _trabalho(saida, pag, avi, ha, t, await _livro(avi))
    finally:
        _limpar(avi)


async def _trabalho(saida: Path, pag: str, avi: str, ha: bool, t: float, minhas: bool = False) -> int:
    from ..db import session_scope
    from ..services import alerts
    from . import ciclo as K
    from . import dados as D
    from . import segundo

    await pensar()
    if not K.ESTADO.get("lista"):
        log.error("sem preços nesta volta: a página fica como estava")
        return 1
    # mede já as que estão à frente e decide de vez: a meio de escrever as páginas, nenhuma nota pode mudar
    v = [x["sym"] for x in K.ESTADO["lista"][:40] if x["tipo"] != "crypto" and not x["atr_certo"]]
    if v and not D.travado():
        await asyncio.gather(*(D.velas_acao(x, max_age=3 * 3600) for x in v))
        await asyncio.to_thread(K.decidir)
    if _VIG:  # antes de entrar o que é do dono: esta lista também serve a página, que é pública
        m = await asyncio.to_thread(segundo.do_mercado, "github")
        log.info("vigia ao segundo: %s", "lista entregue" if m and await segundo.manda(_VIG, "/mercado", m) else "não respondeu")
    if ha or minhas:
        await _do_dono(avi)
    if ha:
        with session_scope() as s:
            r = alerts.check(s, so=avi)
            _PUB["mortos"] = alerts.chaves(s, avi).get("mortos") or []
        log.info("avisos enviados: %s", r["sent"])
    n = await escrever(pag, saida)
    if minhas:
        await _carteira(avi)
    D.guardar()
    log.info("volta feita em %.0f s: %s ativos, %s ficheiros", time.time() - t, len(K.ESTADO["lista"]), n)
    return 0 if n > 50 else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    log.setLevel(logging.INFO)  # o registo é público: só passa o que este ficheiro escreve. Os endereços dos pedidos levam chaves
    sys.exit(asyncio.run(volta(Path(sys.argv[1] if len(sys.argv) > 1 else "site/dados"))))
