from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import User, UserSettings
from ..security import (check_login_rate, clear_session_cookie, current_user, hash_password, set_session_cookie,
                        verify_password)
from ..services.fxrates import SUPPORTED
from .common import ok

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    display_name: str = Field(default="", max_length=120)
    invite_code: str = ""


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class SettingsIn(BaseModel):
    base_currency: str | None = None
    sim_capital: float | None = Field(default=None, gt=0, le=1e9)
    sim_cost_bps: float | None = Field(default=None, ge=0, le=500)
    sim_max_positions: int | None = Field(default=None, ge=1, le=100)
    display_name: str | None = Field(default=None, max_length=120)
    prefs: dict | None = None


class PasswordIn(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=200)


def _me(u: User, st: UserSettings | None) -> dict:
    st = st or UserSettings()
    return {"id": u.id, "email": u.email, "display_name": u.display_name or u.email.split("@")[0], "is_admin": u.is_admin,
            "settings": {"base_currency": st.base_currency or "EUR", "sim_capital": st.sim_capital or 10000.0,
                         "sim_cost_bps": st.sim_cost_bps if st.sim_cost_bps is not None else 10.0,
                         "sim_max_positions": st.sim_max_positions or 10, "prefs": st.prefs or {}}}


@router.get("/config")
def auth_config():
    st = get_settings()
    return ok({"allow_registration": st.allow_registration, "invite_required": bool(st.invite_code)})


@router.post("/register")
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    st = get_settings()
    check_login_rate(f"reg:{request.client.host if request.client else 'x'}", limit=5, window_s=3600)
    if not st.allow_registration:
        raise HTTPException(403, "O registo de novas contas está desativado.")
    host = request.client.host if request.client else ""
    if st.lan_mode and not st.invite_code and host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Por segurança, as contas novas criam-se no próprio computador onde a app corre. "
                                 "No iPhone, entra com uma conta que já existe.")
    if st.invite_code and not hmac.compare_digest(body.invite_code.strip(), st.invite_code):
        raise HTTPException(403, "Código de convite inválido.")
    email = body.email.lower().strip()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Já existe uma conta com este email.")
    first = (db.scalar(select(func.count()).select_from(User)) or 0) == 0
    u = User(email=email, display_name=body.display_name.strip(), password_hash=hash_password(body.password), is_admin=first)
    db.add(u)
    db.flush()
    st_row = UserSettings(user_id=u.id)
    db.add(st_row)
    db.commit()
    resp = ok(_me(u, st_row), 201)
    set_session_cookie(resp, u.id)
    return resp


@router.post("/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    check_login_rate(f"login:{request.client.host if request.client else 'x'}:{body.email.lower()}")
    u = db.scalar(select(User).where(User.email == body.email.lower().strip()))
    if not u or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "Email ou palavra-passe incorretos.")
    resp = ok(_me(u, db.get(UserSettings, u.id)))
    set_session_cookie(resp, u.id)
    return resp


@router.post("/logout")
def logout():
    resp = ok({"ok": True})
    clear_session_cookie(resp)
    return resp


@router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return ok(_me(user, db.get(UserSettings, user.id)))


@router.put("/settings")
def update_settings(body: SettingsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    st = db.get(UserSettings, user.id) or UserSettings(user_id=user.id)
    if body.base_currency is not None:
        cur = body.base_currency.upper()
        if cur not in SUPPORTED:
            raise HTTPException(422, f"Moeda não suportada. Opções: {', '.join(SUPPORTED)}")
        st.base_currency = cur
    for f in ("sim_capital", "sim_cost_bps", "sim_max_positions"):
        v = getattr(body, f)
        if v is not None:
            setattr(st, f, v)
    if body.prefs is not None:
        st.prefs = {**(st.prefs or {}), **body.prefs}
    u = db.get(User, user.id)
    if body.display_name is not None:
        u.display_name = body.display_name.strip()
    db.add(st)
    db.commit()
    return ok(_me(u, st))


@router.post("/password")
def change_password(body: PasswordIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    if not verify_password(body.current, u.password_hash):
        raise HTTPException(400, "Palavra-passe atual incorreta.")
    u.password_hash = hash_password(body.new)
    db.commit()
    return ok({"ok": True})
