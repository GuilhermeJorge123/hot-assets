"""HOT ASSETS AI — aplicação FastAPI (API + frontend compilado + scheduler + streaming)."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import admin, alerts, auth, ctrade, edge, market, nostop, ops, performance, portfolio, v2
from .config import get_settings
from .db import init_engine, session_scope
from .security import csrf_guard
from .services.prices import ensure_core_assets
from .services.scoring import active_methodology

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for _noisy in ("httpx", "httpcore"):  # os URLs dos pedidos levam chaves de API: não os escrever no registo
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    st = get_settings()
    if st.environment == "production" and (not st.secret_key.strip() or st.secret_key == "change-me-in-production"):
        raise RuntimeError("Defina SECRET_KEY em produção.")
    init_engine()
    with session_scope() as s:
        ensure_core_assets(s)
        active_methodology(s)
    stop = asyncio.Event()
    scheduler, stream_task = None, None
    if st.enable_scheduler:
        from .jobs import build_scheduler
        from .services.stream import run_stream

        scheduler = build_scheduler()
        scheduler.start()
        stream_task = asyncio.create_task(run_stream(stop))
        log.info("scheduler iniciado")
        from .v2 import voz

        # a voz natural instala-se sozinha na primeira vez, já depois de a app ter os preços
        asyncio.get_running_loop().call_later(40, lambda: asyncio.get_running_loop().run_in_executor(None, voz.prepara))
    yield
    stop.set()
    if scheduler:
        scheduler.shutdown(wait=False)
    if stream_task:
        stream_task.cancel()


app = FastAPI(title="HOT ASSETS AI", version="4.0.0", lifespan=lifespan)
app.middleware("http")(csrf_guard)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp


for r in (auth.router, market.router, portfolio.router, performance.router, admin.router, ctrade.router, edge.router, ops.router, alerts.router, nostop.router, v2.router):
    app.include_router(r)


def _code_build(app_dir: Path) -> str:
    """Impressão digital do código (datas e tamanhos dos .py): o arranque reinicia a app se o código mudou."""
    import hashlib

    h = hashlib.sha1()
    for f in sorted(app_dir.rglob("*.py")):
        st = f.stat()
        h.update(f"{f.relative_to(app_dir).as_posix()}:{int(st.st_mtime)}:{st.st_size};".encode())
    return h.hexdigest()[:12]


BUILD = _code_build(Path(__file__).resolve().parent)


@app.get("/api/health")
def health():
    # root: a pasta de onde a app está a correr (o arranque usa-a para detetar uma app antiga a correr noutra pasta)
    return {"ok": True, "root": str(Path(__file__).resolve().parents[2]), "build": BUILD}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("erro não tratado em %s", request.url.path)
    return JSONResponse({"detail": "Erro interno. Consulte os registos do servidor."}, status_code=500)


dist = Path(get_settings().frontend_dist).resolve()
if dist.exists():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="static")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        f = dist / path
        if path and f.is_file() and dist in f.resolve().parents:
            return FileResponse(f)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
