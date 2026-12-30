"""Metodologia (versões aprovadas por humanos) e disparo de tarefas."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import jobs
from ..config import get_settings
from ..db import get_db
from ..models import MethodologyVersion, User
from ..security import admin_user, current_user
from ..services.scoring import DEFAULT_THRESHOLDS, DEFAULT_WEIGHTS, active_methodology
from .common import ok

router = APIRouter(prefix="/api", tags=["admin"])


class MethodologyIn(BaseModel):
    version: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    weights: dict[str, float] = {}
    thresholds: dict[str, float] = {}
    notes: str = Field(default="", max_length=4000)


@router.get("/methodology")
def get_methodology(user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = active_methodology(db)
    db.commit()
    versions = db.scalars(select(MethodologyVersion).order_by(MethodologyVersion.created_at.desc())).all()
    return ok({"active": {"version": m.version, "weights": m.weights, "thresholds": m.thresholds},
               "defaults": {"weights": DEFAULT_WEIGHTS, "thresholds": DEFAULT_THRESHOLDS},
               "versions": [{"version": v.version, "is_active": v.is_active, "created_at": v.created_at,
                             "created_by": v.created_by, "notes": v.notes} for v in versions]})


@router.post("/methodology")
def new_methodology(body: MethodologyIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    if db.get(MethodologyVersion, body.version):
        raise HTTPException(409, "Essa versão já existe")
    unknown = (set(body.weights) - set(DEFAULT_WEIGHTS)) | (set(body.thresholds) - set(DEFAULT_THRESHOLDS))
    if unknown:
        raise HTTPException(422, f"Parâmetros desconhecidos: {', '.join(sorted(unknown))}")
    cur = active_methodology(db)
    w = {**DEFAULT_WEIGHTS, **cur.weights, **body.weights}
    if abs(w["news_impact"] + w["sentiment"] + w["momentum"] - 1) > 1e-6:  # momentum pode ser 0
        raise HTTPException(422, "news_impact + sentiment + momentum devem somar 1")
    db.execute(update(MethodologyVersion).values(is_active=False))
    db.add(MethodologyVersion(version=body.version, weights=w,
                              thresholds={**cur.thresholds, **body.thresholds},
                              notes=body.notes, is_active=True, created_by=user.email))
    db.commit()
    return ok({"version": body.version})


@router.post("/admin/jobs/{name}")
async def admin_run_job(name: str, user: User = Depends(admin_user)):
    if name not in jobs.JOBS:
        raise HTTPException(404, "Tarefa desconhecida")
    return ok({"job": name, "result": await jobs.run_job(name)})


@router.post("/internal/jobs/{name}")
async def cron_run_job(name: str, x_cron_secret: str = Header(default="")):
    """Permite a um cron externo disparar tarefas (ex.: se o alojamento adormecer)."""
    secret = get_settings().cron_secret
    if not secret or not hmac.compare_digest(x_cron_secret, secret):
        raise HTTPException(403, "Proibido")
    if name not in jobs.JOBS:
        raise HTTPException(404, "Tarefa desconhecida")
    return ok({"job": name, "result": await jobs.run_job(name)})


# ------------------------------------------------------------------ chaves de API (só administradores)
KEY_FIELDS = {"finnhub_api_key": "FINNHUB_API_KEY", "twelvedata_api_key": "TWELVEDATA_API_KEY",
              "llm_api_key": "LLM_API_KEY", "llm_provider": "LLM_PROVIDER", "llm_model": "LLM_MODEL",
              "llm_base_url": "LLM_BASE_URL", "llm_fallback_api_key": "LLM_FALLBACK_API_KEY", "llm_fallback_model": "LLM_FALLBACK_MODEL",
              "t212_api_key": "T212_API_KEY", "t212_api_secret": "T212_API_SECRET"}
SECRET_FIELDS = {"finnhub_api_key", "twelvedata_api_key", "llm_api_key", "llm_fallback_api_key", "t212_api_key", "t212_api_secret"}


class KeysIn(BaseModel):
    finnhub_api_key: str | None = Field(default=None, max_length=300)
    twelvedata_api_key: str | None = Field(default=None, max_length=300)
    llm_api_key: str | None = Field(default=None, max_length=500)
    llm_provider: str | None = Field(default=None, pattern=r"^(gemini|anthropic|openai|agent)$")
    llm_model: str | None = Field(default=None, max_length=120)
    llm_base_url: str | None = Field(default=None, max_length=300)
    llm_fallback_api_key: str | None = Field(default=None, max_length=500)
    llm_fallback_model: str | None = Field(default=None, max_length=120)
    t212_api_key: str | None = Field(default=None, max_length=300)
    t212_api_secret: str | None = Field(default=None, max_length=300)


def _env_path():
    from ..config import keys_file_path

    return keys_file_path()


def _mask(v: str) -> str:
    return "" if not v else ("•" * 6 + v[-4:] if len(v) > 8 else "•" * 6)


def _keys_view() -> dict:
    st = get_settings()
    out = {}
    for f in KEY_FIELDS:
        v = getattr(st, f) or ""
        out[f] = {"set": bool(v), "hint": _mask(v)} if f in SECRET_FIELDS else v
    return out


def write_env(updates: dict[str, str]) -> None:
    """Atualiza (ou acrescenta) linhas KEY=valor no ficheiro .env, preservando o resto."""
    path = _env_path()
    lines = path.read_text().splitlines() if path.exists() else []
    done = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip()
        if k in updates and not line.lstrip().startswith("#"):
            lines[i] = f"{k}={updates[k]}"
            done.add(k)
    lines += [f"{k}={v}" for k, v in updates.items() if k not in done]
    path.write_text("\n".join(lines) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass


async def _test_keys() -> dict:
    import asyncio

    from ..providers.base import ProviderError
    from ..services import registry

    res = {}
    fh, td, llm = registry.finnhub(), registry.twelvedata(), registry.llm()
    if fh.configured:
        try:
            q = await fh.quote("AAPL")
            res["finnhub"] = {"ok": bool(q), "msg": "Ligação válida." if q else "Resposta vazia."}
        except ProviderError as e:
            res["finnhub"] = {"ok": False, "msg": str(e)}
    if td.configured:
        try:
            bars = await td.time_series("AAPL", "1day", outputsize=2)
            res["twelvedata"] = {"ok": bool(bars), "msg": "Ligação válida."}
        except ProviderError as e:
            res["twelvedata"] = {"ok": False, "msg": str(e)}
    from ..services import t212

    if t212.configured():
        try:
            n = await asyncio.to_thread(t212.refresh, True)
            res["t212"] = {"ok": n > 0, "msg": f"Ligação válida: {n} instrumentos na tua conta." if n else "Resposta vazia."}
        except Exception as e:  # noqa: BLE001
            res["t212"] = {"ok": False, "msg": str(e)[:200]}
    for key, c in (("llm", getattr(llm, "primary", llm)), ("llm2", getattr(llm, "backup", None))):
        if c is not None and c.configured:
            try:
                r = await c.complete_json("Responde só com JSON.", 'Devolve {"ok": true}', max_tokens=200)
                res[key] = {"ok": r.data.get("ok") is True, "msg": f"Modelo {r.model} respondeu."}
            except ProviderError as e:
                res[key] = {"ok": False, "msg": str(e)}
    return res


@router.get("/admin/keys")
def get_keys(user: User = Depends(admin_user)):
    return ok(_keys_view())


@router.put("/admin/keys")
async def put_keys(body: KeysIn, user: User = Depends(admin_user)):
    import asyncio

    from ..services import registry

    updates = {}
    for f, env in KEY_FIELDS.items():
        v = getattr(body, f)
        if v is None:
            continue
        v = v.strip()
        if any(c in v for c in "\r\n\"'` "):
            raise HTTPException(422, f"Valor inválido em {f}")
        updates[env] = v
    if updates:
        write_env(updates)
        get_settings.cache_clear()
        registry.reset()
    tests = await _test_keys()

    async def warmup():  # primeira recolha imediata, para não esperar pelo próximo ciclo
        for name in ("prices", "fx", "news", "daily_analysis", "history"):
            await jobs.run_job(name)

    asyncio.create_task(warmup())
    return ok({"keys": _keys_view(), "tests": tests})


# ------------------------------------------------------------------ listas Top 10 fixas
class ListsIn(BaseModel):
    stocks: list[str] = Field(default_factory=list, max_length=10)
    cryptos: list[str] = Field(default_factory=list, max_length=10)


@router.get("/lists")
def get_fixed_lists(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services.universe import CRYPTO, get_lists

    return ok({**get_lists(db), "available_cryptos": [{"symbol": k, "name": v[0]} for k, v in CRYPTO.items()]})


@router.put("/lists")
def put_fixed_lists(body: ListsIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    from ..services.universe import set_lists

    lists = set_lists(db, body.stocks, body.cryptos)
    db.commit()
    return ok(lists)
