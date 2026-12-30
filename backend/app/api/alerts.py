"""Avisos no telemóvel, enviados pela própria app: escolher o que se recebe, juntar ou tirar telemóveis e enviar um teste."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import current_user
from ..services import alerts
from ..services.prices import get_state, set_state
from ..v2 import github, push, segundo
from .common import ok

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


def _out(db: Session, uid) -> dict:
    st, p = alerts.get(db, uid), alerts.chaves(db, uid)
    c = alerts.codigo(p)
    return {"on": bool(st.get("on")), "hot": bool(st.get("hot", True)), "manha": bool(st.get("manha", True)),
            "telemoveis": [{"id": push.marca(q), "nome": q["nome"], "em": q["em"]} for q in p.get("subs") or [] if push.marca(q) not in (p.get("mortos") or [])],
            "codigo": {"n": c["n"], "falta": int(alerts.VALE - time.time() + c["de"])} if c else None}


@router.get("")
def get_alerts(user: User = Depends(current_user), db: Session = Depends(get_db)):
    novo = alerts.espreita(db, user.id)
    if novo:
        db.commit()
        pg = get_state(db, github.CHAVE).get("pagina")
        p = alerts.chaves(db, user.id)
        alerts.send({**p, "subs": [novo]}, "Avisos ligados", "É por aqui que te digo o que comprar e quando vender.", 4, "#/", pg)
        github.apressa()
        segundo.apressa(db)
    else:
        db.commit()
    return ok(_out(db, user.id))


class AlertsIn(BaseModel):
    on: bool | None = None
    hot: bool | None = None
    manha: bool | None = None


@router.post("")
def set_alerts(body: AlertsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = alerts.get(db, user.id)
    st.update(body.model_dump(exclude_none=True))
    set_state(db, alerts.key(user.id), st)
    db.commit()
    segundo.apressa(db)
    return ok(_out(db, user.id))


@router.post("/codigo")
def codigo(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Mostra um código de 6 números durante 15 minutos: o telemóvel que o escrever fica ligado."""
    alerts.novo_codigo(db, user.id)
    db.commit()
    return ok(_out(db, user.id))


@router.delete("/telemovel/{i}")
def tira(i: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    alerts.esquece(db, user.id, [i])
    db.commit()
    segundo.apressa(db)
    return ok(_out(db, user.id))


@router.post("/test")
def test_alert(user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = alerts.chaves(db, user.id)
    if not p.get("subs"):
        raise HTTPException(400, "Ainda não há nenhum telemóvel ligado.")
    if not alerts.send(p, "Teste da Hot Assets", "Os avisos estão a funcionar.", 4, "#/", get_state(db, github.CHAVE).get("pagina")):
        raise HTTPException(502, "O aviso não saiu. Vê a ligação à internet. Se continuar, tira o telemóvel da lista e liga-o outra vez.")
    return ok({"sent": True})
