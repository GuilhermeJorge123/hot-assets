"""O cofre do dono: o login da página do telemóvel e a carteira partilhada entre o Mac, o telemóvel e a análise no GitHub.

- Há uma chave que cifra tudo o que é do dono (e a página inteira). Nasce no Mac e nunca sai de lá em claro.
- Para o telemóvel a ter, o dono escolhe uma palavra-passe no Mac. Dela saem duas metades: uma prova quem ele é, a outra abre a chave. A
  palavra-passe não se guarda em lado nenhum. O vigia da Cloudflare só conhece a marca da primeira metade e a chave fechada com a segunda:
  não consegue abrir nada. Ao fim de poucas tentativas erradas, deixa de responder.
- O livro é a lista das compras, cifrada. Qualquer dos lados pode mexer. Quem grava diz a versão que tinha; se outro gravou entretanto,
  junta-se primeiro (a comparação é feita compra a compra com a última versão que os dois conheciam).
"""
from __future__ import annotations

import base64
import copy
import gzip
import hashlib
import json
import logging
import secrets
import unicodedata
from datetime import date

import httpx
from sqlalchemy.orm import Session

from ..services.prices import get_state, set_state
from . import dados as D
from . import push

log = logging.getLogger(__name__)
CHAVE = "cofre"
VOLTAS = 600_000  # quanto custa experimentar cada palavra-passe
CAMPOS = ("id", "symbol", "buy_symbol", "type", "currency", "entry", "amount", "target", "stop", "until", "opened_at", "status", "setup", "horizon", "so_lucro", "exit_price", "closed_at")


# ------------------------------------------------------------------ cifrar
def _gcm(k: bytes, iv: bytes, m: bytes) -> bytes:
    try:  # no GitHub há a biblioteca rápida; no Mac basta a da app, porque são poucos dados
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return push.gcm(k, iv, m)
    return AESGCM(k).encrypt(iv, m, None)


def fecha(k: bytes, x) -> bytes:
    iv = secrets.token_bytes(12)
    return iv + _gcm(k, iv, gzip.compress(json.dumps(x, ensure_ascii=False, separators=(",", ":"), default=str).encode(), 6, mtime=0))


def abre(k: bytes, b: bytes):
    """Levanta ValueError se a chave não for esta ou se alguém mexeu nos dados."""
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        m = push.gcm_abre(k, b[:12], b[12:])
    else:
        try:
            m = AESGCM(k).decrypt(b[:12], b[12:], None)
        except InvalidTag as e:
            raise ValueError("mensagem estragada") from e
    return json.loads(gzip.decompress(m))


def metades(palavra: str, email: str, sal: bytes, voltas: int | None = None) -> tuple[bytes, bytes]:
    """Da palavra-passe e do email saem a prova (32 bytes) e a chave que abre o cofre (16). O telemóvel faz a mesma conta."""
    p = unicodedata.normalize("NFKC", palavra).encode()
    z = hashlib.pbkdf2_hmac("sha256", p, sal + email.strip().lower().encode(), voltas or VOLTAS, 48)
    return z[:32], z[32:]


def chave(st: dict | None) -> bytes | None:
    return push.de64(st["k"]) if st and st.get("k") else None


def da_db(db: Session) -> bytes | None:
    return chave(get_state(db, CHAVE))


# ------------------------------------------------------------------ o livro das compras
def limpa(o) -> dict | None:
    """Uma compra que chega de fora só entra se fizer sentido."""
    try:
        o = {k: o.get(k) for k in CAMPOS if k in o}
        if not str(o["id"]).isdigit() or len(str(o["id"])) > 20 or o["status"] not in ("open", "closed") or not str(o["symbol"]).replace(".", "").replace("-", "").isalnum() or len(o["symbol"]) > 15:
            return None
        o["id"] = str(o["id"])
        for k in ("entry", "amount", "target", "stop"):
            o[k] = float(o[k])
            if not 0 < o[k] < 1e9:
                return None
        for k in ("until", "opened_at"):
            date.fromisoformat(str(o[k])[:10])
        o.setdefault("buy_symbol", o["symbol"])
        if o["type"] not in ("stock", "etf", "crypto") or o.get("currency", "USD") not in ("USD", "EUR") or o["target"] <= o["entry"]:
            return None
        if o["status"] == "closed":
            o["exit_price"] = float(o["exit_price"])
            date.fromisoformat(str(o["closed_at"])[:10])
            if not 0 < o["exit_price"] < 1e9:
                return None
        o["so_lucro"] = bool(o.get("so_lucro"))
        return o
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _iguais(a: dict | None, b: dict | None) -> bool:
    c = lambda x: x and {k: x.get(k) for k in CAMPOS if x.get(k) is not None}  # noqa: E731
    return c(a) == c(b)


def junta(base: list[dict], meu: list[dict], dele: list[dict]) -> list[dict]:
    """Junta duas versões da lista a partir da última que ambos conheciam. Se os dois mexeram na mesma compra, ganha quem a vendeu; senão, este lado."""
    b, m, d = ({o["id"]: o for o in v} for v in (base, meu, dele))
    out = []
    for i in sorted({*m, *d}, key=int):
        x, y, z = b.get(i), m.get(i), d.get(i)
        if _iguais(x, y):  # aqui não se mexeu: vale o outro lado (que a pode ter apagado)
            r = z
        elif _iguais(x, z) or z is None:
            r = y
        elif y is None:
            r = z
        else:
            r = z if z["status"] == "closed" and y["status"] != "closed" else y
        if r:
            out.append({**(y or {}), **r} if y else r)  # as notas só do Mac não se perdem
    return out


def _livro(st: dict, db: Session, uid: str) -> list[dict]:
    return copy.deepcopy((get_state(db, f"ops:{uid}") or {}).get("items") or [])


def _cab(sg: dict) -> dict:
    return {"Authorization": f"Bearer {sg['chave']}", "User-Agent": "HotAssets"}


async def guardado(sg: dict) -> dict | None:
    """O que está no vigia: o livro e os telemóveis novos. None se ele não respondeu."""
    try:
        async with httpx.AsyncClient(timeout=15, headers=_cab(sg)) as c:
            r = await c.get(sg["url"] + "/guardado")
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as e:
        log.info("cofre: %s", type(e).__name__)
        return None


async def _grava(sg: dict, v: int, c: str) -> int:
    async with httpx.AsyncClient(timeout=20, headers=_cab(sg)) as h:
        return (await h.put(sg["url"] + "/livro", json={"v": v, "c": c})).status_code


async def sincroniza(db: Session, sg: dict) -> dict | None:
    """No Mac: põe a carteira daqui igual à do telemóvel, juntando o que cada lado mudou."""
    st = get_state(db, CHAVE)
    k, uid = chave(st), sg.get("uid")
    if not k or not uid:
        return None
    db.commit()  # nunca falar com a internet com a base de dados presa
    for _ in range(4):
        g = await guardado(sg)
        if g is None:
            return None
        if not g.get("tem"):  # o vigia foi feito de novo e perdeu a entrada: volta a pôr-se
            if not await poe(sg, st):
                return None
            continue
        st = get_state(db, CHAVE)
        base, meu, lv = st.get("base") or [], _livro(st, db, uid), g.get("livro") or {}
        dele = base
        if lv.get("v", 0) != st.get("v", 0) or not lv:
            try:
                dele = [o for o in (limpa(z) for z in abre(k, base64.b64decode(lv["c"]))["ops"]) if o] if lv else []
            except (ValueError, KeyError, TypeError, OSError):
                log.warning("cofre: o livro do vigia não abre com a chave deste Mac; fica o daqui")
                dele = base
        novo = junta(base if lv else [], meu, dele)
        if [o for o in novo if not any(_iguais(o, x) for x in meu)] or len(novo) != len(meu):
            ops = get_state(db, f"ops:{uid}") or {}
            set_state(db, f"ops:{uid}", {**ops, "items": novo})
        so = [{a: o.get(a) for a in CAMPOS if o.get(a) is not None} for o in novo]
        v = lv.get("v", 0)
        if not lv or len(novo) != len(dele) or any(not _iguais(a, b) for a, b in zip(so, sorted(dele, key=lambda o: int(o["id"])))):
            v += 1
            db.commit()
            r = await _grava(sg, v, base64.b64encode(fecha(k, {"ops": so})).decode())
            if r == 409:  # o telemóvel gravou neste instante: recomeça-se com o que ele gravou
                set_state(db, CHAVE, {**get_state(db, CHAVE), "base": [o for o in dele], "v": lv.get("v", 0)})
                db.commit()
                continue
            if r != 200:
                return None
        set_state(db, CHAVE, {**get_state(db, CHAVE), "base": so, "v": v})
        _telemoveis(db, uid, g.get("novos") or [])
        db.commit()
        return {"v": v, "ops": len(so)}
    return None


def _telemoveis(db: Session, uid: str, novos: list) -> None:
    """Telemóveis que ligaram os avisos já com a sessão iniciada: o Mac passa a conhecê-los."""
    from ..services import alerts

    p = alerts.com_chaves(db, uid)
    tem = {q["endpoint"] for q in p.get("subs") or []}
    for n in novos[:6]:
        s = push.endereco(n)
        if not s or s["endpoint"] in tem:
            continue
        p["subs"] = [*(p.get("subs") or []), {**s, "nome": str(n.get("nome") or "Telemóvel")[:30], "em": str(n.get("em") or "")[:25]}][-alerts.MAX:]
        set_state(db, f"push:{uid}", p)
        a = alerts.get(db, uid)
        a["on"] = True
        set_state(db, alerts.key(uid), a)


# ------------------------------------------------------------------ escolher a palavra-passe
async def poe(sg: dict, st: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=20, headers=_cab(sg)) as c:
            r = await c.post(sg["url"] + "/cofre", json=st["entrada"])
        return r.status_code == 200
    except (httpx.HTTPError, KeyError):
        return False


async def escolhe(db: Session, sg: dict, email: str, palavra: str) -> dict:
    """Uma palavra-passe nova faz uma chave nova: os telemóveis que estavam ligados têm de entrar outra vez."""
    antes = get_state(db, CHAVE) or {}
    if chave(antes):  # traz primeiro o que o telemóvel tenha mudado, ainda com a chave antiga
        await sincroniza(db, sg)
        antes = get_state(db, CHAVE) or {}
    k, sal = secrets.token_bytes(16), secrets.token_bytes(16)
    prova, abre_ = metades(palavra, email, sal)
    iv = secrets.token_bytes(12)
    entrada = {"sal": push.b64(sal), "voltas": VOLTAS, "prova": hashlib.sha256(prova).hexdigest(), "k": push.b64(iv + _gcm(abre_, iv, k))}
    st = {"k": push.b64(k), "entrada": entrada, "base": [], "v": 0, "em": D.agora()}
    if not await poe(sg, st):
        raise ValueError("O vigia da Cloudflare não respondeu. Tenta outra vez daqui a pouco.")
    set_state(db, CHAVE, st)
    db.commit()
    await sincroniza(db, sg)
    return st


async def tira(db: Session, sg: dict) -> None:
    async with httpx.AsyncClient(timeout=20, headers=_cab(sg)) as c:
        r = await c.post(sg["url"] + "/cofre", json={"sal": None})
    if r.status_code != 200:
        raise ValueError("O vigia da Cloudflare não respondeu. Tenta outra vez daqui a pouco.")
    set_state(db, CHAVE, {})
    db.commit()
