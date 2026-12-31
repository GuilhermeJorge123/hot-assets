"""Liga a app ao GitHub do dono, para o vigia correr lá de 15 em 15 minutos e avisar mesmo com o Mac desligado.

O dono cria um código de acesso e cola-o nos Ajustes; a app faz o resto: cria o repositório, envia o programa, cifra os segredos, liga a
página e arranca o vigia. O repositório e a página são públicos (é a condição para ser grátis). Vai para lá o programa e as escolhas da
app. Não vão as contas, a base de dados, os valores investidos nem as chaves: as compras em aberto e o endereço do telemóvel seguem cifrados,
como segredos do GitHub, que só o vigia lê e que ninguém consegue abrir na página.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from ..services import alerts
from ..services.prices import get_state, set_state
from . import caixa, cerebro, cofre, conselho, diario, push, segundo, vigias

log = logging.getLogger(__name__)
API = "https://api.github.com"
RAIZ = Path(__file__).resolve().parents[3]
REPO = "hot-assets"
DESCRICAO = "Vigia pessoal"
FLUXO = "vigia.yml"
CHAVE = "nuvem"
FORA = ("__pycache__", "/vozes/", "/data/", ".pyc", ".db", ".env")


class Erro(Exception):
    pass


def _cab(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "HotAssets"}


async def _p(c: httpx.AsyncClient, metodo: str, rota: str, certo=(200, 201, 202, 204), **k):
    for vez in range(3):
        try:
            r = await c.request(metodo, API + rota, **k)
        except httpx.HTTPError as e:
            if metodo != "POST" and vez < 2:
                await asyncio.sleep(1 + vez)
                continue
            raise Erro("Não consegui falar com o GitHub. Vê a ligação à internet e tenta outra vez.") from e
        if r.status_code in certo or metodo == "POST" or r.status_code != 400 and r.status_code < 500:
            break
        await asyncio.sleep(1 + vez)  # um pedido cortado a meio ou uma falha do lado deles: repetir não estraga nada
    if r.status_code == 401:
        raise Erro("O GitHub não aceitou esse código. Cria um novo e cola-o inteiro.")
    if r.status_code == 403 and "rate limit" in r.text.lower():
        raise Erro("O GitHub pediu uma pausa. Tenta daqui a uma hora.")
    if r.status_code not in certo:
        try:
            msg = str(r.json().get("message") or "")[:160]
        except (ValueError, AttributeError):
            msg = ""
        log.info("github %s %s: %s %s", metodo, rota.split("/")[-1], r.status_code, msg)
        if r.status_code in (403, 404) and metodo != "GET":
            raise Erro("O código não tem as permissões precisas. Ao criá-lo, deixa marcadas “repo” e “workflow”.")
        raise Erro(f"O GitHub respondeu com o erro {r.status_code}. Tenta outra vez daqui a pouco.")
    return r


def ficheiros() -> list[tuple[str, bytes]]:
    """O que vai para o repositório: o motor, a página já compilada e o horário. Nada da pasta de dados."""
    out: list[tuple[str, bytes]] = []
    b = RAIZ / "backend"
    for f in sorted((b / "app").rglob("*")):
        r = f.relative_to(RAIZ).as_posix()
        if f.is_file() and not any(x in "/" + r for x in FORA):
            out.append((r, f.read_bytes()))
    out.append(("backend/requirements.txt", (b / "requirements.txt").read_bytes()))
    pag = RAIZ / "frontend" / "dist-nuvem"
    for f in sorted(pag.rglob("*")):
        if f.is_file():
            out.append(("pagina/" + f.relative_to(pag).as_posix(), f.read_bytes()))
    out.append((f".github/workflows/{FLUXO}", (Path(__file__).parent / "vigia.yml").read_bytes()))
    out.append(("README.md", "# Vigia\n\nPágina pessoal. Lê preços e notícias públicas de 15 em 15 minutos e mostra o resultado das regras do dono. Não é aconselhamento financeiro.\n".encode()))
    return out


def marca(fs: list[tuple[str, bytes]]) -> str:
    h = hashlib.sha1()
    for n, d in fs:
        h.update(n.encode() + hashlib.sha1(d).digest())
    return h.hexdigest()[:16]


async def _enviar(c: httpx.AsyncClient, r: str, fs: list[tuple[str, bytes]], ramo: str = "main") -> None:
    """Todos os ficheiros num só registo, sem deixar para trás os que já não existem."""
    for k in range(6):  # acabado de criar, o repositório demora uns segundos a ter o primeiro registo
        x = await _p(c, "GET", f"/repos/{r}/git/ref/heads/{ramo}", certo=(200, 404, 409) if k < 5 else (200,))
        if x.status_code == 200:
            break
        await asyncio.sleep(1.5)
    ref = x.json()["object"]["sha"]
    arv = []
    for n, d in fs:
        try:
            arv.append({"path": n, "mode": "100644", "type": "blob", "content": d.decode("utf-8")})
        except UnicodeDecodeError:
            s = (await _p(c, "POST", f"/repos/{r}/git/blobs", json={"content": base64.b64encode(d).decode(), "encoding": "base64"})).json()["sha"]
            arv.append({"path": n, "mode": "100644", "type": "blob", "sha": s})
    t = (await _p(c, "POST", f"/repos/{r}/git/trees", json={"tree": arv})).json()["sha"]
    k = (await _p(c, "POST", f"/repos/{r}/git/commits", json={"message": "Atualização do vigia", "tree": t, "parents": [ref]})).json()["sha"]
    await _p(c, "PATCH", f"/repos/{r}/git/refs/heads/{ramo}", json={"sha": k})


async def _segredos(c: httpx.AsyncClient, r: str, v: dict[str, str]) -> None:
    pk = (await _p(c, "GET", f"/repos/{r}/actions/secrets/public-key")).json()
    for n, x in v.items():
        if x:
            await _p(c, "PUT", f"/repos/{r}/actions/secrets/{n}", json={"encrypted_value": caixa.fechar(pk["key"], x), "key_id": pk["key_id"]})
        else:
            await _p(c, "DELETE", f"/repos/{r}/actions/secrets/{n}", certo=(204, 404))


def do_dono(db: Session, uid: str, pagina: str) -> str:
    """O que o vigia precisa para avisar: sem um único valor em euros."""
    st = alerts.get(db, uid)
    ops = [{k: v for k, v in {**o, "amount": 100}.items() if k not in ("note", "nota")} for o in (get_state(db, f"ops:{uid}") or {}).get("items") or [] if o.get("status") != "closed"]
    u = get_state(db, f"nostop:{uid}") or {}
    pos = [{**p, "usdc": 100, "qty": 100 / p["entry"]} for p in u.get("positions") or [] if p.get("entry")]
    pu = alerts.com_chaves(db, uid)
    pu = {**{k: pu[k] for k in ("priv", "pub", "cpub", "caixa")}, "subs": [{k: q[k] for k in ("endpoint", "p256dh", "auth")} for q in pu.get("subs") or [] if push.marca(q) not in (pu.get("mortos") or [])]}
    return json.dumps({"on": bool(st.get("on")), "push": pu, "hot": st.get("hot", True), "manha": st.get("manha", True), "ops": ops, "usdc": {"positions": pos} if pos else {},
                       "fav": (get_state(db, f"v2pref:{uid}") or {}).get("fav") or [], "modo": cerebro.modo(), "vigias": vigias.para_nuvem(db, uid), "pagina": pagina,
                       "vigia": {k: sg[k] for k in ("url", "chave")} if segundo.ligado(sg := get_state(db, segundo.CHAVE)) else None}, ensure_ascii=False, sort_keys=True, default=str)


def do_diario() -> str:
    """As compras a fingir, para os Resultados serem os mesmos nos dois lados."""
    return json.dumps(diario.bruto(), ensure_ascii=False, sort_keys=True, default=str)


def _chave_pagina(db: Session) -> str:
    """A chave que fecha a página inteira. Vazia enquanto o dono não escolher a palavra-passe do telemóvel."""
    k = cofre.da_db(db)
    return push.b64(k) if k else ""


async def _da_pagina(c: httpx.AsyncClient, pagina: str, nome: str, k: bytes | None, maximo: int):
    """Um ficheiro da página, fechado ou aberto. None se não está lá ou se não se consegue ler."""
    t = {"t": int(datetime.now(timezone.utc).timestamp())}
    if k:
        r = await c.get(f"{pagina}dados/{nome}.ha", params=t)
        if r.status_code == 200 and len(r.content) < maximo:
            return await asyncio.to_thread(cofre.abre, k, r.content)
    r = await c.get(f"{pagina}dados/{nome}.json", params=t)
    return r.json() if r.status_code == 200 and len(r.content) < maximo else None


def _finnhub() -> str:
    from ..config import get_settings

    return get_settings().finnhub_api_key


def _token() -> str:
    from ..config import get_settings

    return get_settings().ha_github_token


def apressa() -> None:
    """Há um telemóvel novo: o vigia tem de saber já, sem esperar pela próxima volta do Mac."""
    import threading

    from ..db import session_scope

    def vai():
        try:
            with session_scope() as s:
                asyncio.run(passo(s))
        except Exception as e:  # noqa: BLE001
            log.info("apressa: %s", type(e).__name__)
    threading.Thread(target=vai, daemon=True).start()


async def ligar(db: Session, uid: str, token: str) -> dict:
    """Faz tudo de uma vez. Pode repetir-se sem estragar nada: o que já existe é aproveitado."""
    if not (RAIZ / "frontend" / "dist-nuvem" / "index.html").exists():
        raise Erro("Falta a página para o telemóvel nesta instalação. Volta a instalar a app.")
    fs = ficheiros()
    async with httpx.AsyncClient(timeout=60, headers=_cab(token)) as c:
        eu = (await _p(c, "GET", "/user")).json()["login"]
        r = f"{eu}/{REPO}"
        x = await _p(c, "GET", f"/repos/{r}", certo=(200, 404))
        meu = get_state(db, CHAVE)
        if x.status_code == 200 and meu.get("repo") != r:  # já existe um com este nome: só se usa se for mesmo da app
            y = await _p(c, "GET", f"/repos/{r}/contents/.github/workflows/{FLUXO}", certo=(200, 404))
            if y.status_code == 404 and x.json().get("description") != DESCRICAO:  # criado por nós numa tentativa que ficou a meio: aproveita-se
                raise Erro(f"Já tens no GitHub um repositório chamado “{REPO}” que não é da app. Muda-lhe o nome ou apaga-o, e tenta outra vez.")
        if x.status_code == 404:
            x = await _p(c, "POST", "/user/repos", json={"name": REPO, "description": DESCRICAO, "private": False, "auto_init": True, "has_issues": False, "has_projects": False, "has_wiki": False})
        ramo = x.json().get("default_branch") or "main"
        pagina = f"https://{eu.lower()}.github.io/{REPO}/"
        dono = do_dono(db, uid, pagina)
        db.commit()  # o que se escreveu fica já gravado: enquanto se fala com o GitHub, a base de dados não pode ficar presa
        await _segredos(c, r, {"HA_DONO": dono, "HA_DIARIO": (diar := do_diario()), "FINNHUB_API_KEY": _finnhub(), "HA_PAGINA": (pg := _chave_pagina(db))})
        db.commit()
        await _p(c, "POST", f"/repos/{r}/pages", certo=(201, 204, 409), json={"build_type": "workflow"})
        await _enviar(c, r, fs, ramo)  # só depois dos segredos e da página: enviar já arranca a primeira volta
        await _p(c, "PUT", f"/repos/{r}/actions/workflows/{FLUXO}/enable", certo=(204, 404, 409, 422))
        await _p(c, "POST", f"/repos/{r}/actions/workflows/{FLUXO}/dispatches", certo=(204, 404, 422), json={"ref": ramo})
    st = {"on": True, "repo": r, "ramo": ramo, "pagina": pagina, "marca": marca(fs), "dono": hashlib.sha1(dono.encode()).hexdigest(), "diario": hashlib.sha1(diar.encode()).hexdigest(), "fecho": hashlib.sha1(pg.encode()).hexdigest(), "uid": uid, "desde": datetime.now(timezone.utc).isoformat(timespec="seconds"), "enviado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "erro": None}
    set_state(db, CHAVE, st)
    db.commit()
    return st


async def desligar(db: Session) -> dict:
    st = get_state(db, CHAVE)
    if st.get("repo") and _token():
        async with httpx.AsyncClient(timeout=30, headers=_cab(_token())) as c:
            await _p(c, "PUT", f"/repos/{st['repo']}/actions/workflows/{FLUXO}/disable", certo=(204, 404, 422))
            await _segredos(c, st["repo"], {"HA_DONO": "", "HA_DIARIO": "", "FINNHUB_API_KEY": "", "HA_PAGINA": ""})
    st["on"] = False
    set_state(db, CHAVE, st)
    db.commit()
    return st


async def passo(db: Session) -> dict:
    """De tempos a tempos, no Mac: vê se o vigia está vivo e manda-lhe o que mudou (compras, favoritas, versão)."""
    st = get_state(db, CHAVE)
    if not st.get("on"):
        return {}
    agora = datetime.now(timezone.utc)
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
        try:
            r = await c.get(st["pagina"] + "dados/vivo.json", params={"t": int(agora.timestamp())})
            if r.status_code == 200:
                v = r.json()
                st["vivo"] = datetime.fromisoformat(v["em"]).isoformat()
                alerts.esquece(db, st["uid"], [str(x) for x in (v.get("mortos") or [])][:20])
                db.commit()
                k = cofre.da_db(db)
                db.commit()
                if (x := await _da_pagina(c, st["pagina"], "diario_bruto", k, 500_000)) is not None:
                    diario.juntar(x)
                if (x := await _da_pagina(c, st["pagina"], "conselho_bruto", k, 3_000_000)) is not None:
                    conselho.adota(x)  # quem está sempre ligado é quem vê mais casos
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
    tk = _token()
    if tk:
        try:
            async with httpx.AsyncClient(timeout=60, headers=_cab(tk)) as c:
                dono = do_dono(db, st["uid"], st["pagina"])
                db.commit()
                h = hashlib.sha1(dono.encode()).hexdigest()
                if h != st.get("dono"):
                    await _segredos(c, st["repo"], {"HA_DONO": dono})
                    st["dono"] = h
                d = do_diario()
                if (h := hashlib.sha1(d.encode()).hexdigest()) != st.get("diario"):
                    await _segredos(c, st["repo"], {"HA_DIARIO": d})
                    st["diario"] = h
                pg = _chave_pagina(db)
                db.commit()
                fechou = (h := hashlib.sha1(pg.encode()).hexdigest()) != st.get("fecho") and not (not pg and not st.get("fecho"))
                if fechou:
                    await _segredos(c, st["repo"], {"HA_PAGINA": pg})
                    st["fecho"] = h
                fs = ficheiros()
                if marca(fs) != st.get("marca"):
                    await _enviar(c, st["repo"], fs, st.get("ramo") or "main")
                    st.update(marca=marca(fs), enviado=agora.isoformat(timespec="seconds"))
                elif fechou:  # a palavra-passe mudou: a página tem de ser escrita outra vez, com a chave nova
                    await _p(c, "POST", f"/repos/{st['repo']}/actions/workflows/{FLUXO}/dispatches", certo=(204, 404, 422), json={"ref": st.get("ramo") or "main"})
                v = st.get("vivo")
                if not v or (agora - datetime.fromisoformat(v)).total_seconds() > 3 * 3600:  # parado: o GitHub desliga horários ao fim de dois meses sem mexer
                    await _p(c, "PUT", f"/repos/{st['repo']}/actions/workflows/{FLUXO}/enable", certo=(204, 404, 409, 422))
            st["erro"] = None
        except Erro as e:
            st["erro"] = str(e)
    set_state(db, CHAVE, st)
    db.commit()
    return st


def vivo(st: dict, minutos: int = 50) -> bool:
    """O vigia deu sinal há pouco? Se sim, é ele que avisa; se não, avisa o Mac."""
    v = st.get("vivo") if st.get("on") else None
    return bool(v) and (datetime.now(timezone.utc) - datetime.fromisoformat(v)).total_seconds() < minutos * 60
