"""Ao segundo: um vigia pequeno na Cloudflare do dono (segundo.js), sempre ligado, que avisa no momento em que um preço chega.

A análise continua a ser feita aqui e no GitHub. O vigia só recebe uma lista de preços a vigiar, cada um já com o texto do aviso:
- do dono (só o Mac a manda): o preço de venda e o limite das compras em aberto, e os preços que ele pediu para vigiar;
- do mercado (o Mac e o GitHub): a que preço uma ação ou moeda que hoje não é compra passa a ser, e quais são as da frente.
Cada aviso tem uma marca. O que o vigia já avisou não volta a sair pelo GitHub nem pelo Mac, e ao contrário.

É grátis e sem cartão. Se um dia passar do limite do plano grátis, a Cloudflare dá erro até à meia-noite UTC; não cobra. Nesse caso os
avisos continuam a sair pela análise do GitHub.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from ..services import alerts, market
from ..services.prices import get_state, set_state
from . import cerebro as B
from . import ciclo as K
from . import cofre
from . import dados as D
from . import leitura as L
from . import tec as T
from . import vigias

log = logging.getLogger(__name__)
API = "https://api.cloudflare.com/client/v4"
CHAVE, NOME, ETAPA = "segundo", "hot-assets", "v1"
VALE = 3 * 3600  # segundos que uma lista de compras vale sem ser renovada: depois disso as contas já são velhas
FRENTE = 40  # ações da frente a vigiar


class Erro(Exception):
    pass


# ------------------------------------------------------------------ o que vigiar
def _ms(d: datetime) -> int:
    return int((d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d).timestamp() * 1000)


def _pares(syms) -> dict[str, str]:
    return {s: f"{s}USDT" for s in syms if s in D.CRIPTO}


def sessoes(n: int = 6) -> list[list[int]]:
    """Abertura e fecho das próximas sessões da bolsa americana, em milissegundos."""
    out, d = [], market.to_ny(datetime.now(timezone.utc).replace(tzinfo=None)).date()
    while len(out) < n:
        if market.is_trading_day(d):
            fim = market.session_close_utc(d) - (timedelta(hours=3) if d in market.EARLY_CLOSE else timedelta())
            out.append([_ms(market.session_open_utc(d)), _ms(fim)])
        d += timedelta(days=1)
    return out


def do_dono(s: Session, uid: str, pagina: str | None) -> dict:
    """Os preços das compras dele e das perguntas à espreita, com os telemóveis a avisar. Sem valores investidos."""
    from ..api.ops import _view

    st, pu, niveis = alerts.get(s, uid), alerts.chaves(s, uid), []

    def nivel(m: str, sym: str, d: int, p: float, t: str, x: str, prio: int = 5, **k) -> None:
        if (sym in D.CRIPTO or sym in D.FECHOS and D.tipo(sym) != "crypto") and p and p > 0:
            niveis.append({"m": m, "s": sym, "d": d, "p": p, "ref": D.preco(sym), "t": t, "x": x, "u": f"/analisar/{sym}", "prio": prio, **k})

    for op in (get_state(s, f"ops:{uid}") or {}).get("items") or []:
        if op.get("status") == "closed" or op.get("currency", "USD") != "USD" or op["buy_symbol"] != op["symbol"]:
            continue  # as que se compram em euros noutra bolsa têm outro preço: ficam para a análise
        v = _view(s, op)
        n, sym = v.get("nome") or B.nome(op["symbol"]), op["symbol"]
        nivel(f"{op['id']}:pos", sym, 1, v["target"], *alerts.txt_venda(n, "{p}", v["target"]))
        if not v.get("so_lucro"):
            nivel(f"{op['id']}:neg", sym, -1, v["stop"], *alerts.txt_limite(n, "{p}", v["stop"]))
    for p in (get_state(s, f"nostop:{uid}") or {}).get("positions") or []:
        if p.get("target"):
            nivel(f"{p['id']}:pos", p["symbol"], 1, p["target"], *alerts.txt_venda(B.nome(p["symbol"]), "{p}", p["target"]))
    for x in vigias.itens(s, uid):
        a = x["alvo"]
        if a["tipo"] == "preco" and (not x.get("feita") or x.get("calada")) and (x.get("k0") or x["k"]) != "sim":  # se já lá estava ao pedir, espera-se que saia e volte
            nivel(f"vigia:{x['id']}", a["sym"], 1 if a["acima"] else -1, a["preco"], *vigias.txt_preco(a, "{p}"), 4)
    syms = {n["s"] for n in niveis}
    return {"on": bool(st.get("on")), "hot": bool(st.get("hot", True)), "livro": (get_state(s, cofre.CHAVE) or {}).get("v") or 0, "pagina": pagina, "niveis": niveis, "cripto": _pares(sorted(syms)), "acoes": sorted(x for x in syms if x not in D.CRIPTO),
            "feitas": [k for k in st.get("sent") or {} if k.endswith((":pos", ":neg"))],
            "push": {"priv": pu.get("priv"), "pub": pu.get("pub"), "subs": [{k: q[k] for k in ("endpoint", "p256dh", "auth")} for q in pu.get("subs") or []]}}


def _serie_a(sym: str) -> list[float]:
    """Os fechos com a próxima leitura no fim. Com a bolsa fechada, o próximo preço já é de uma sessão nova."""
    c = D.serie(sym)
    if D.tipo(sym) == "crypto" or market.is_us_market_open(datetime.now(timezone.utc).replace(tzinfo=None)):
        return c
    return [*c, c[-1]]


def zona(a: dict) -> dict | None:
    """O preço mais perto a que este ativo, que hoje não é compra, passa a ser. Não se adivinha: pergunta-se ao próprio motor, preço a preço."""
    sym = a["sym"]
    falta = {x["nome"] for x in a["condicoes"] if not x["ok"]}
    if not falta <= {"Preço em saldo", "Tendência de fundo a subir", "A própria moeda em subida", "Bitcoin em subida" if sym == "BTC" else ""}:
        return None  # falta-lhe mais do que o preço
    c = _serie_a(sym)
    if len(c) < 210:
        return None
    nt = L.ler(sym, (B.CONTEXTO.get("noticias") or {}).get(sym) or [])

    def em(p: float) -> dict | None:
        x = B.avaliar(sym, nt, [*c[:-1], p])
        return x if x and x["decisao"] == "comprar" else None

    p0, passo = c[-1], min(0.01, max(0.002, a["atr"] / 8))
    for k in range(0, 17):  # até duas oscilações de um dia, para baixo e para cima
        for d in ((-1, 1) if k else (-1,)):
            if em(p0 * (1 + d * k * passo)):
                fora, dentro = p0 * (1 + d * (k - 1) * passo), p0 * (1 + d * k * passo)
                if k:  # afina a fronteira
                    for _ in range(12):
                        m = (fora + dentro) / 2
                        fora, dentro = (fora, m) if em(m) else (m, dentro)
                longe = dentro
                for j in range(1, 17):  # e até onde continua a ser compra
                    if not em(dentro * (1 + d * j * passo) if k else dentro * (1 - j * passo)):
                        break
                    longe = dentro * (1 + d * j * passo) if k else dentro * (1 - j * passo)
                x = em(dentro)
                return {"d": d if k else -1, "p": dentro, "ate": longe, "nota": x["nota"], "x": x}
    return None


def do_mercado(origem: str) -> dict | None:
    """As que estão à frente, para mostrar o preço ao vivo, e o preço a que cada uma passa a compra."""
    lista = K.ESTADO.get("lista") or []
    if not lista or not B.CONTEXTO:
        return None
    ac = [x for x in lista if x["tipo"] != "crypto"]
    fim, niveis = int((time.time() + VALE) * 1000), []
    for cl, v, rot in (("stock", ac[:FRENTE], "ações"), ("crypto", [x for x in lista if x["tipo"] == "crypto"], "cripto")):
        topo = max((x["nota"] for x in v if x["decisao"] == "comprar"), default=0)
        for a in v:
            if a["decisao"] == "comprar" or a["decisao"] == "evitar" and cl == "stock" or not a["atr_certo"] and cl == "stock":
                continue
            z = zona(a)
            if not z or z["nota"] <= topo:  # não passava a n.º 1
                continue
            pl, sl = z["x"]["plano"], cl == "crypto"
            tx = f"Nota {z['nota']}. Compra perto de {{p}} dólares e vende tudo a {{a}} ({T.pc(pl['alvo_pct'])}). " + ("Se cair, esperas: só vendes com lucro." if sl else f"Se correr mal, sai a {{l}} ({T.pc(pl['limite_pct'])}).")
            if a.get("ordem"):
                tx += " Se já tinhas deixado a ordem, deve ter comprado: deixa agora a de venda."
            niveis.append({"nota": z["nota"], "cl": cl, "m": f"compra:{{dia}}:{a['sym']}", "s": a["sym"], "d": z["d"], "p": z["p"], "ref": a["preco"], "ate": fim, "compra": True, "ka": 1 + pl["alvo_pct"], "kl": 1 + pl["limite_pct"],
                           **({"piso": z["ate"]} if z["d"] < 0 else {}), "t": f"Compra n.º 1 em {rot}: {a['nome']}", "x": tx, "u": f"/analisar/{a['sym']}", "prio": 5})
    niveis.sort(key=lambda n: -n["nota"])
    from . import diario

    for h in diario.niveis():  # a hora de vender os Hot Assets que a app aconselhou, ao segundo
        if h["sym"] in D.CRIPTO or h["sym"] in D.FECHOS:
            niveis.append({"m": h["m"], "s": h["sym"], "d": h["d"], "p": h["p"], "ref": D.preco(h["sym"]), "ate": fim, "hot": True, "t": h["t"], "x": h["x"], "u": f"/analisar/{h['sym']}", "prio": 5})
    vb = B.CONTEXTO.get("voto_btc") or {}
    if vb.get("limiar") and D.preco("BTC"):  # a Bitcoin passar este preço muda a decisão de todas as moedas: a análise corre logo
        p, l_ = D.preco("BTC"), vb["limiar"]
        niveis.append({"m": f"acorda:{{dia}}:{l_:.0f}", "s": "BTC", "d": 1 if p < l_ else -1, "p": l_, "ref": p, "ate": fim, "analise": True, "t": "", "x": ""})
    com = {n["s"] for n in niveis}
    frente = sorted(dict.fromkeys([*(x["sym"] for x in ac[:FRENTE]), *(s for s in com if s not in D.CRIPTO)]), key=lambda s: s not in com)[:35]
    return {"em": int(time.time() * 1000), "origem": origem, "cripto": _pares(D.CRIPTO), "acoes": frente, "sessoes": sessoes(), "niveis": niveis}


# ------------------------------------------------------------------ falar com o vigia
def ligado(st: dict | None) -> bool:
    return bool(st and st.get("on") and st.get("url") and st.get("chave"))


def _cab(st: dict) -> dict:
    return {"Authorization": f"Bearer {st['chave']}", "User-Agent": "HotAssets"}


def avisa(st: dict, marca: str | None, titulo: str, texto: str, prio: int, rota: str | None) -> str | None:
    """"foi", "ja" (já tinha avisado), "nao" (nenhum telemóvel recebeu) ou None se o vigia não respondeu."""
    try:
        r = httpx.post(st["url"] + "/avisa", headers=_cab(st), json={"m": marca, "t": titulo, "x": texto, "prio": prio, "u": rota or None}, timeout=20)
        x = r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as e:
        log.info("segundo: %s", type(e).__name__)
        return None
    return None if x is None else "ja" if x.get("ja") else "foi" if x.get("foi") else "nao"


def entregas(st: dict, de: float) -> list[str] | None:
    """O que os telemóveis deixaram no vigia desde então, ainda cifrado. None se ele não respondeu."""
    try:
        r = httpx.get(st["url"] + "/entregas", headers=_cab(st), timeout=8)
        return [str(x["m"]) for x in r.json()["v"] if x["t"] >= de * 1000] if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.info("segundo entregas: %s", type(e).__name__)
        return None


async def manda(st: dict, rota: str, x: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=20, headers=_cab(st)) as c:
            r = await c.post(st["url"] + rota, json=x)
        return r.status_code == 200
    except httpx.HTTPError as e:
        log.info("segundo %s: %s %s", rota, type(e).__name__, str(e)[:100])
        return False


async def estado(st: dict) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=12, headers=_cab(st)) as c:
            r = await c.get(st["url"] + "/estado")
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


# ------------------------------------------------------------------ pôr na Cloudflare
async def _p(c: httpx.AsyncClient, metodo: str, rota: str, certos: tuple = (), **k) -> dict:
    """Um pedido à Cloudflare. `certos`: códigos de erro dela que não são problema (devolve {})."""
    try:
        r = await c.request(metodo, API + rota, **k)
        x = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise Erro("Não consegui falar com a Cloudflare. Vê a ligação à internet e tenta outra vez.") from e
    if x.get("success"):
        return x.get("result") or {}
    cod = {e.get("code") for e in x.get("errors") or []}
    if cod & set(certos):
        return {}
    log.info("cloudflare %s %s: %s %s", metodo, rota.split("/")[-1], r.status_code, sorted(cod, key=str))
    if r.status_code in (400, 401) and rota == "/accounts" or cod & {1000, 1001, 6003, 6111, 9109}:
        raise Erro("A Cloudflare não aceitou esse código. Cria um novo e cola-o inteiro.")
    if r.status_code == 403 or 10000 in cod:
        raise Erro("O código não tem as permissões precisas. Cria-o outra vez pelo botão destes passos, sem mudar nada.")
    if 10034 in cod:
        raise Erro("Falta confirmares o email da conta Cloudflare. Abre a mensagem que eles te mandaram, carrega na ligação e tenta outra vez.")
    msg = next((str(e.get("message")) for e in x.get("errors") or [] if e.get("message")), "")
    raise Erro(f"A Cloudflare respondeu com um erro ({', '.join(str(z) for z in cod) or r.status_code}). {msg[:140]}".strip())


def programa() -> str:
    return (Path(__file__).parent / "segundo.js").read_text(encoding="utf-8")


def _marca(js: str, *seg: str) -> str:
    return hashlib.sha256("|".join([js, *seg]).encode()).hexdigest()[:16]


async def _envia(c: httpx.AsyncClient, conta: str, chave: str, repo: str | None, ramo: str, gh: str, fh: str) -> None:
    js, base = programa(), f"/accounts/{conta}/workers/scripts/{NOME}"
    x = await _p(c, "GET", f"/accounts/{conta}/workers/services/{NOME}", (10007, 10090))
    etapa = ((x.get("default_environment") or {}).get("script") or {}).get("migration_tag")
    lig = [{"type": "durable_object_namespace", "name": "VIGIA", "class_name": "Vigia"}, {"type": "secret_text", "name": "CHAVE", "text": chave}]
    lig += [{"type": "secret_text", "name": n, "text": v} for n, v in (("FINNHUB", fh), ("GH_TOKEN", gh)) if v]
    lig += [{"type": "plain_text", "name": n, "text": v} for n, v in (("GH_REPO", repo), ("GH_RAMO", ramo)) if v]
    meta = {"main_module": "segundo.js", "compatibility_date": "2026-06-20", "bindings": lig}
    if etapa != ETAPA:
        meta["migrations"] = {**({"old_tag": etapa} if etapa else {}), "new_tag": ETAPA, "steps": [{"new_sqlite_classes": ["Vigia"]}]}
    await _p(c, "PUT", base, files={"metadata": (None, json.dumps(meta), "application/json"), "segundo.js": ("segundo.js", js, "application/javascript+module")})
    await _p(c, "PUT", base + "/schedules", json=[{"cron": "*/5 * * * *"}])
    await _p(c, "POST", base + "/subdomain", json={"enabled": True, "previews_enabled": False})


def _segredos() -> tuple[str, str, str]:
    from ..config import get_settings

    x = get_settings()
    return x.ha_cloudflare_token, x.ha_github_token, x.finnhub_api_key


async def ligar(db: Session, uid: str, token: str) -> dict:
    """Faz tudo de uma vez. Pode repetir-se sem estragar nada."""
    from . import github

    gh = get_state(db, github.CHAVE) or {}
    if not gh.get("on"):
        raise Erro("Primeiro faz o passo 1. O vigia ao segundo trabalha com a análise que corre no GitHub.")
    st = get_state(db, CHAVE) or {}
    _, tgh, fh = _segredos()
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {token}"}) as c:
        cs = await _p(c, "GET", "/accounts", params={"per_page": 50})
        if not cs:
            raise Erro("O código não dá acesso a nenhuma conta. Cria-o outra vez pelo botão destes passos, sem mudar nada.")
        conta = next((x["id"] for x in cs if x["id"] == st.get("conta")), cs[0]["id"])
        sub = (await _p(c, "GET", f"/accounts/{conta}/workers/subdomain", (10007,))).get("subdomain")
        if not sub:
            sub = (await _p(c, "PUT", f"/accounts/{conta}/workers/subdomain", json={"subdomain": f"ha-{secrets.token_hex(5)}"})).get("subdomain")
        if not sub:
            raise Erro("A Cloudflare não criou o endereço do vigia. Tenta outra vez daqui a pouco.")
        chave = st.get("chave") or secrets.token_urlsafe(32)
        await _envia(c, conta, chave, gh.get("repo"), gh.get("ramo") or "main", tgh, fh)
    st = {"on": True, "uid": uid, "conta": conta, "chave": chave, "url": f"https://{NOME}.{sub}.workers.dev", "marca": _marca(programa(), tgh, fh, gh.get("repo") or ""), "vivo": None, "erro": None, "dono": None, "desde": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    set_state(db, CHAVE, st)
    db.commit()
    return await passo(db)


async def desligar(db: Session) -> dict:
    st = get_state(db, CHAVE) or {}
    tk = _segredos()[0]
    if st.get("conta") and tk:
        async with httpx.AsyncClient(timeout=40, headers={"Authorization": f"Bearer {tk}"}) as c:
            await _p(c, "DELETE", f"/accounts/{st['conta']}/workers/scripts/{NOME}", (10007, 10090), params={"force": "true"})
    set_state(db, CHAVE, {"on": False})
    db.commit()
    return {"on": False}


async def passo(db: Session, so_dono: bool = False) -> dict:  # noqa: C901
    """No Mac, de tempos a tempos: manda o que mudou, vê se está vivo e atualiza o programa quando a app muda de versão."""
    from . import github

    st = get_state(db, CHAVE) or {}
    if not ligado(st):
        return st
    so_dono = so_dono and bool(st.get("vivo"))  # acabado de criar, insiste-se com tudo até responder
    await cofre.sincroniza(db, st)  # primeiro a carteira: os preços a vigiar saem dela
    d = await asyncio.to_thread(do_dono, db, st["uid"], (get_state(db, github.CHAVE) or {}).get("pagina"))
    db.commit()
    h = hashlib.sha1(json.dumps({**d, "niveis": [{k: v for k, v in n.items() if k != "ref"} for n in d["niveis"]]}, sort_keys=True).encode()).hexdigest()
    if (h != st.get("dono") or not so_dono) and await manda(st, "/dono", d):
        st["dono"] = h
    if not so_dono:
        m = await asyncio.to_thread(do_mercado, "mac")
        if m:
            await manda(st, "/mercado", m)
        v = await estado(st)
        if v:
            st["vivo"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            st["precos"] = sum(1 for t in v["precos"].values() if v["em"] - t < 15_000)
            log.info("vigia ao segundo: %d preços frescos de %d, fonte %s, recusas %s, github %s, %d níveis, %d telemóveis", st["precos"], len(v["precos"]), v.get("fonte"), v.get("recusas"), v.get("github") or "ok", v.get("niveis") or 0, v.get("telemoveis") or 0)
            alerts.esquece(db, st["uid"], [hashlib.sha256(x.encode()).hexdigest()[:12] for x in v.get("mortos") or []])
            db.commit()  # nunca falar com a internet com a base de dados presa
        tk, tgh, fh = _segredos()
        gh = get_state(db, github.CHAVE) or {}
        mk = _marca(programa(), tgh, fh, gh.get("repo") or "")
        if tk and mk != st.get("marca"):
            try:
                async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {tk}"}) as c:
                    await _envia(c, st["conta"], st["chave"], gh.get("repo"), gh.get("ramo") or "main", tgh, fh)
                st.update(marca=mk, erro=None)
            except Erro as e:
                st["erro"] = str(e)
    set_state(db, CHAVE, st)
    db.commit()
    return st


def apressa(db: Session) -> None:
    """Mudou uma compra, uma pergunta ou um telemóvel: o vigia tem de saber já."""
    if not ligado(get_state(db, CHAVE)):
        return
    import threading

    from ..db import session_scope

    def vai():
        try:
            with session_scope() as s:
                asyncio.run(passo(s, so_dono=True))
        except Exception as e:  # noqa: BLE001
            log.info("segundo: %s", type(e).__name__)
    threading.Thread(target=vai, daemon=True).start()


def vivo(st: dict | None) -> bool:
    v = st.get("vivo") if ligado(st) else None
    return bool(v) and (datetime.now(timezone.utc) - datetime.fromisoformat(v)).total_seconds() < 30 * 60
