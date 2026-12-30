"""Autenticação: Argon2 + JWT em cookie HttpOnly. Cada pedido privado é filtrado por user_id no backend."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import User, utcnow

COOKIE = "ha_session"
_ph = PasswordHasher()
_attempts: dict[str, deque] = defaultdict(deque)


def hash_password(p: str) -> str:
    return _ph.hash(p)


def verify_password(p: str, h: str) -> bool:
    try:
        return _ph.verify(h, p)
    except (VerifyMismatchError, InvalidHashError):
        return False


def make_token(user_id: str) -> str:
    st = get_settings()
    now = utcnow()
    return jwt.encode({"sub": user_id, "iat": int(now.timestamp()), "exp": int((now + timedelta(days=st.session_days)).timestamp())},
                      st.secret_key, algorithm="HS256")


def set_session_cookie(response, user_id: str) -> None:
    st = get_settings()
    response.set_cookie(COOKIE, make_token(user_id), max_age=st.session_days * 86400, httponly=True,
                        secure=st.cookie_secure, samesite="lax", path="/")


def clear_session_cookie(response) -> None:
    response.delete_cookie(COOKIE, path="/")


def check_login_rate(key: str, limit: int = 8, window_s: int = 300) -> None:
    q = _attempts[key]
    now = time.monotonic()
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Demasiadas tentativas. Tente novamente dentro de alguns minutos.")
    q.append(now)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão não iniciada")
    try:
        data = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão inválida ou expirada")
    user = db.get(User, data.get("sub"))
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Utilizador inexistente")
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Apenas administradores")
    return user


async def csrf_guard(request: Request, call_next):
    """Pedidos que alteram estado exigem um cabeçalho personalizado (impossível de enviar cross-site sem CORS)."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/") \
            and not request.url.path.startswith("/api/internal/") and request.headers.get("x-ha-client") != "1":
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": "Pedido rejeitado (CSRF)"}, status_code=403)
    return await call_next(request)
