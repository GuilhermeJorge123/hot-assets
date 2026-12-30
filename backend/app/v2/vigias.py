"""Perguntas que ficam à espreita: avisa no telemóvel quando a resposta mudar ou quando um preço lá chegar.

Não se repete a pergunta inteira de cada vez. Guarda-se o que a resposta decide (a decisão de um ativo, a melhor compra, o vento do mercado
ou um preço) e compara-se com o que a app pensa agora.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..services.prices import get_state, set_state
from . import cerebro as B
from . import ciclo as K
from . import dados as D
from . import entende as N
from . import tec as T

MAX = 20
PAUSA = timedelta(hours=1)  # um valor a saltar à volta do limiar não pode dar um aviso por minuto
PAL = {"comprar": "Comprar", "esperar": "Esperar", "evitar": "Evitar", "ordem": "deixar uma ordem de compra"}


def chave(uid: str) -> str:
    return f"vigias:{uid}"


def itens(s: Session, uid: str) -> list[dict]:
    return (get_state(s, chave(uid)) or {}).get("itens") or []


def _guarda(s: Session, uid: str, v: list[dict]) -> None:
    set_state(s, chave(uid), {"itens": v[-MAX:]})


def _ativo(sym: str) -> dict | None:
    return next((x for x in K.ESTADO.get("lista") or [] if x["sym"] == sym), None) or (B.avaliar(sym) if sym in D.FECHOS and B.CONTEXTO else None)


def _px(x: float) -> str:
    return T.num(x, 0) if x >= 100 and float(x).is_integer() else T.num(x)


def _dec(a: dict) -> str:
    return "ordem" if a.get("ordem") else a["decisao"]


def agora(alvo: dict) -> dict | None:
    """Como está agora aquilo que se vigia: {"k": o que se compara, "t": em palavras}."""
    k = alvo.get("tipo")
    if not K.ESTADO.get("lista") or not B.CONTEXTO:
        return None
    if k == "preco":
        p = D.preco(alvo["sym"])
        return p and {"k": "sim" if (p >= alvo["preco"]) == alvo["acima"] else "nao", "t": f"{B.nome(alvo['sym'])} está a {T.num(p)} dólares"}
    if k == "compra":
        a = _ativo(alvo["sym"])
        return a and {"k": "sim" if a["decisao"] == "comprar" else "nao", "t": f"{a['nome']}: {PAL[_dec(a)]}"}
    if k == "decisao":
        v = [a for s in alvo["syms"] if (a := _ativo(s))]
        return {"k": "|".join(f"{a['sym']}:{_dec(a)}" for a in v), "t": ", ".join(f"{a['nome']}: {PAL[_dec(a)]}" for a in v)} if len(v) == len(alvo["syms"]) else None
    if k == "melhor":
        out = []
        for cl, nm in (("stock", "ações"), ("crypto", "cripto")):
            if alvo.get("classe") in (None, cl):
                a = next((x for x in K.ESTADO["lista"] if (x["tipo"] == "crypto") == (cl == "crypto")), None)
                out.append((a["sym"] if a and a["decisao"] == "comprar" else "-", f"{nm}: {'comprar ' + a['nome'] if a and a['decisao'] == 'comprar' else 'nada para comprar já'}"))
        return {"k": "|".join(x for x, _ in out), "t": ", ".join(t for _, t in out)}
    if k == "mercado":
        c = K.ESTADO.get("clima") or {}
        return {"k": "|".join(c[x]["vento"] for x in ("acoes", "cripto")), "t": f"ações com vento {c['acoes']['vento']}, cripto com vento {c['cripto']['vento']}"} if c else None
    return None


def o_que(alvo: dict) -> str:
    k = alvo["tipo"]
    if k == "preco":
        return f"{B.nome(alvo['sym'])} {'chegar a' if alvo['acima'] else 'cair até'} {_px(alvo['preco'])} dólares"
    if k == "compra":
        return f"{B.nome(alvo['sym'])} passar a compra"
    if k == "decisao":
        n = [B.nome(s) for s in alvo["syms"]]
        return f"a decisão sobre {n[0] if len(n) == 1 else ', '.join(n[:-1]) + ' e ' + n[-1]} mudar"
    return "o vento do mercado mudar" if k == "mercado" else f"a melhor compra{ {'stock': ' em ações', 'crypto': ' em cripto'}.get(alvo.get('classe'), '')} mudar"


# ------------------------------------------------------------------ criar
def de_pedido(p: dict | None) -> dict | None:
    """O que faz sentido vigiar depois de uma resposta."""
    if not p:
        return None
    sy = [s for s in p.get("syms") or [] if s in D.FECHOS and s not in N.NOME_MOTOR][:3]
    if p["f"] in ("ativo", "comparar", "porque", "chega", "padrao", "plano", "alvos", "relacao") and sy:
        return {"tipo": "decisao", "syms": sy}
    if p["f"] in ("melhor", "plano", "rapida", "lista") and not sy:
        return {"tipo": "melhor", "classe": p.get("classe") if p.get("classe") in ("stock", "crypto") else None}
    if p["f"] in ("mercado", "tema", "noticias"):
        return {"tipo": "mercado"}
    return None


def valida(a) -> dict | None:
    if not isinstance(a, dict):
        return None
    if a.get("tipo") == "decisao":
        sy = [s for s in a.get("syms") or [] if isinstance(s, str) and s in D.FECHOS][:3]
        return {"tipo": "decisao", "syms": sy} if sy else None
    if a.get("tipo") == "compra" and a.get("sym") in D.FECHOS:
        return {"tipo": "compra", "sym": a["sym"]}
    if a.get("tipo") == "melhor":
        return {"tipo": "melhor", "classe": a.get("classe") if a.get("classe") in ("stock", "crypto") else None}
    if a.get("tipo") == "mercado":
        return {"tipo": "mercado"}
    if a.get("tipo") == "preco" and a.get("sym") in D.FECHOS and isinstance(a.get("preco"), (int, float)) and 0 < a["preco"] < 1e9:
        return {"tipo": "preco", "sym": a["sym"], "acima": bool(a.get("acima")), "preco": float(a["preco"])}
    return None


def nova(s: Session, uid: str, texto: str, alvo: dict) -> dict | None:
    e = agora(alvo)
    if not e:
        return None
    v = itens(s, uid)
    if ja := next((x for x in v if x["alvo"] == alvo and not x.get("feita")), None):
        return ja
    x = {"id": secrets.token_hex(4), "texto": texto[:200], "alvo": alvo, "k": e["k"], "k0": e["k"], "t": e["t"], "desde": D.agora(), "mudou": [], "feita": False}
    _guarda(s, uid, [*v, x])
    return x


def tira(s: Session, uid: str, i: str) -> None:
    _guarda(s, uid, [x for x in itens(s, uid) if x["id"] != i])


PEDE = re.compile(r"\b(avisa\w*|alerta\w*|notifica\w*|diz(?:-| )?me|quero (?:um )?(?:aviso|alerta|saber)|manda\w*(?:-| )?me (?:um )?(?:aviso|alerta|notificacao))\b.*?\b(quando|se|assim que|mal)\b(.*)")


def pedido(texto: str) -> dict | None:
    """"Avisa-me quando a Bitcoin passar os 70 000": devolve o que vigiar, ou None se não for um pedido destes."""
    m = PEDE.search(N._pos(texto))
    if not m or m.group(1).startswith("diz") and not re.search(r"\b(chegar|passar|descer|cair|subir|atingir|bater|for|deixar|mudar|virar)\b", m.group(3)):
        return None
    resto = texto[m.start(3):]
    t = N.n(resto)
    sy = [s for s in N.achar(resto) if s not in N.NOME_MOTOR]
    pr = N.alvo_preco(t) or _numero(t)
    if sy and pr and not re.search(r"\d\s*%", t):
        p = D.preco(sy[0])
        cima = True if re.search(r"\b(acima|subir|passar|ultrapass\w*|bater|mais de)\b", t) else False if re.search(r"\b(abaixo|cair|descer|baixar|menos de)\b", t) else None
        return {"tipo": "preco", "sym": sy[0], "acima": cima if cima is not None else bool(p and pr >= p), "preco": pr}
    if sy and (g := re.search(r"\b(subir|cair|descer|baixar)\b[^%]*?(\d+(?:[.,]\d+)?)\s*%", t)) and (p := D.preco(sy[0])):
        q = float(g.group(2).replace(",", ".")) / 100
        return {"tipo": "preco", "sym": sy[0], "acima": g.group(1) == "subir", "preco": round(p * (1 + q if g.group(1) == "subir" else 1 - q), 8)} if q < 1 or g.group(1) == "subir" else None
    if len(sy) == 1 and re.search(r"\bcompr", t):
        return {"tipo": "compra", "sym": sy[0]}
    if sy:
        return {"tipo": "decisao", "syms": sy[:3]}
    if re.search(r"\b(mercado|bolsa|vento)\b", t) and not re.search(r"compr", t):
        return {"tipo": "mercado"}
    if re.search(r"compr|oportunidad|melhor|invest|n\.?.? ?1", t):
        return {"tipo": "melhor", "classe": "crypto" if re.search(r"\bcripto|\bmoeda", t) else "stock" if re.search(r"\bac(ao|oes)\b|\bbolsa\b", t) else None}
    return None


def _numero(t: str) -> float | None:
    v = re.findall(r"(?<![\w%])(\d{1,3}(?:[ .]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)\s*(mil\b|k\b)?(?!\s*(?:%|dias?|horas?|minutos?|semanas?|meses|mes|anos?))", t)
    if not v:
        return None
    x, m = v[-1]
    x = re.sub(r"[ .](?=\d{3}(\D|$))", "", x).replace(",", ".")
    try:
        return float(x) * (1000 if m else 1)
    except ValueError:
        return None


# ------------------------------------------------------------------ vigiar
def txt_preco(a: dict, px: str) -> tuple[str, str]:
    n = B.nome(a["sym"])
    return f"{n} chegou ao preço que pediste", f"{n} está a {px} dólares. Pediste para avisar quando fosse {'pelo menos' if a['acima'] else 'no máximo'} {_px(a['preco'])} dólares."


def ver(s: Session, uid: str, calado: bool = False) -> list[tuple[str, str, str | None]]:
    """Compara cada uma com o que se pensa agora. Devolve os avisos novos: (título, texto, marca).
    `calado`: quem avisa é o vigia na nuvem; aqui só se regista, para se ver na app."""
    v, out, mexeu = itens(s, uid), [], False
    hora = datetime.now(timezone.utc)
    for x in v:
        if x.get("feita"):
            continue
        e = agora(x["alvo"])
        if not e or e["k"] == x["k"]:
            continue
        ult = x["mudou"][-1]["em"] if x["mudou"] else None
        if x["alvo"]["tipo"] != "preco" and ult and hora - datetime.fromisoformat(ult) < PAUSA:
            continue
        antes, x["k"], x["t"], mexeu = x["t"], e["k"], e["t"], True
        if x["alvo"]["tipo"] == "preco":
            if e["k"] != "sim":
                continue
            x["feita"], x["calada"] = True, calado
            tit, tx = txt_preco(x["alvo"], T.num(D.preco(x["alvo"]["sym"])))
        else:
            if x["alvo"]["tipo"] == "compra" and e["k"] != "sim":
                continue
            tit, tx = "Mudou a resposta que vigias", (f"Antes, {antes}. " if antes else "") + f"Agora, {e['t']}."
            if (sy := x["alvo"].get("syms") or [x["alvo"].get("sym")]) and len(sy) == 1 and sy[0] and (a := _ativo(sy[0])) and a["decisao"] == "comprar":
                tx += f" Compra perto de {T.num(a['preco'])} dólares e vende tudo a {T.num(a['plano']['alvo'])}."
        x["mudou"] = [*x["mudou"], {"em": hora.isoformat(timespec="seconds"), "t": tx}][-10:]
        out.append((tit, tx, f"vigia:{x['id']}" if x["alvo"]["tipo"] == "preco" else None))
    if mexeu:
        _guarda(s, uid, v)
    return out


def vista(s: Session, uid: str) -> list[dict]:
    return [{**{k: x[k] for k in ("id", "texto", "desde", "mudou", "feita")}, "agora": x["t"], "o_que": o_que(x["alvo"])} for x in reversed(itens(s, uid))]


def para_nuvem(s: Session, uid: str) -> list[dict]:
    """Só o que é preciso para vigiar. A pergunta escrita fica no Mac."""
    return [{"id": x["id"], "alvo": x["alvo"], "k": x.get("k0") or x["k"]} for x in itens(s, uid) if not x.get("feita") or x.get("calada")]


def junta(s: Session, uid: str, v) -> None:
    """No vigia: recebe a lista do Mac sem perder o que já viu mudar desde a última volta."""
    ja = {x["id"]: x for x in itens(s, uid)}
    _guarda(s, uid, [{"texto": "", "t": "", "desde": D.agora(), "mudou": [], "feita": False, **x, **({k: ja[x["id"]][k] for k in ("k", "t", "mudou", "feita")} if x["id"] in ja else {})} for x in v if isinstance(x, dict) and x.get("id") and x.get("alvo")])
