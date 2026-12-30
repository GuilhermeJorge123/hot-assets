"""Os relatórios do Perguntar: cada resposta com análise fica no histórico, e as que ele guarda ficam para sempre.

Ao abrir um relatório antigo, a app diz também o que mudou desde esse dia: preço, nota e decisão de cada ativo.
"""
from __future__ import annotations

import secrets

from sqlalchemy.orm import Session

from ..models import AppState
from ..services.prices import get_state, set_state
from . import ciclo as K

RECENTES = 25  # respostas por guardar que ficam no histórico
MAXIMO = 200


def _indice(db: Session, uid: str) -> list[dict]:
    return list(get_state(db, f"rels:{uid}").get("items") or [])


def _apaga(db: Session, uid: str, i: str) -> None:
    x = db.get(AppState, f"rel:{uid}:{i}")
    if x:
        db.delete(x)


def novo(db: Session, uid: str, r: dict) -> str:
    i = secrets.token_hex(5)
    set_state(db, f"rel:{uid}:{i}", r)
    v = [{"id": i, "pergunta": r["pergunta"][:200], "titulo": r["titulo"][:120], "em": r["em"], "ativos": r["ativos"][:4], "guardado": False}, *_indice(db, uid)]
    igual = lambda x: " ".join(x["pergunta"].lower().split()).strip(" ?.!")  # noqa: E731
    vistas: set[str] = set()
    repetidos = [x["id"] for x in v if not x["guardado"] and (igual(x) in vistas or vistas.add(igual(x)))]  # a mesma pergunta outra vez: fica a resposta mais recente
    soltos = [*repetidos, *[x["id"] for x in v if not x["guardado"] and x["id"] not in repetidos][RECENTES:]]
    for x in soltos:
        _apaga(db, uid, x)
    set_state(db, f"rels:{uid}", {"items": [x for x in v if x["id"] not in soltos]})
    db.commit()
    return i


def lista(db: Session, uid: str) -> dict:
    v = _indice(db, uid)
    return {"guardados": [x for x in v if x["guardado"]], "recentes": [x for x in v if not x["guardado"]]}


def muda(db: Session, uid: str, i: str, guardado: bool | None = None, titulo: str | None = None) -> dict | None:
    v = _indice(db, uid)
    x = next((x for x in v if x["id"] == i), None)
    if not x:
        return None
    if guardado and not x["guardado"] and sum(y["guardado"] for y in v) >= MAXIMO:
        raise ValueError(f"Já tens {MAXIMO} relatórios guardados. Apaga algum para guardar este.")
    if guardado is not None:
        x["guardado"] = guardado
    if titulo and titulo.strip():
        x["titulo"] = titulo.strip()[:120]
    set_state(db, f"rels:{uid}", {"items": v})
    db.commit()
    return x


def apaga(db: Session, uid: str, i: str) -> bool:
    v = _indice(db, uid)
    if not any(x["id"] == i for x in v):
        return False
    _apaga(db, uid, i)
    set_state(db, f"rels:{uid}", {"items": [x for x in v if x["id"] != i]})
    db.commit()
    return True


def abre(db: Session, uid: str, i: str) -> dict | None:
    x = next((x for x in _indice(db, uid) if x["id"] == i), None)
    r = get_state(db, f"rel:{uid}:{i}") if x else None
    if not r:
        return None
    por = {y["sym"]: y for y in K.ESTADO.get("lista") or []}
    agora = [{"sym": s, "nome": a[3], "antes": a[0], "nota_antes": a[1], "decisao_antes": a[2], "agora": por[s]["preco"], "nota": por[s]["nota"], "decisao": por[s]["decisao"], "mudou": por[s]["preco"] / a[0] - 1}
             for s, a in (r.get("precos") or {}).items() if s in por and a[0]]
    return {**r, **{k: x[k] for k in ("id", "titulo", "guardado")}, "agora": agora}
