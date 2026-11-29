"""API do TV'sWEB: painel (frontend estático), administração das TVs e rotas do app.

Um processo só (1 worker uvicorn): as tarefas periódicas rodam em background
aqui mesmo, sem container de worker (o servidor tem pouca RAM):
  - catálogo de DVRs vindo do DVRweb (a cada DVR_CATALOGO_SEGUNDOS);
  - limpeza dos pareamentos vencidos (a cada 5 min);
  - fila de conversão da MediaWeb (uma rendition por vez, ffmpeg com nice).
"""
import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.v1.api import api_router
from app.core.config import settings
from app.db.migrate import run_startup_migrations
from app.db.session import SessionLocal, engine
from app.services.dvrweb import catalogo
from app.services.midia import fila
from app.services.tvs import purge_expired_pairings

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("tvsweb")
logging.getLogger("httpx").setLevel(logging.WARNING)  # sem uma linha por consulta ao DVRweb
PURGE_SECONDS = 300


def _purge() -> None:
    db = SessionLocal()
    try:
        removed = purge_expired_pairings(db)
        if removed:
            logger.info("%d pareamento(s) vencido(s) removido(s)", removed)
    finally:
        db.close()


async def _purge_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_purge)
        except Exception:  # noqa: BLE001 — uma falha de banco não pode matar a tarefa
            logger.exception("limpeza de pareamentos falhou")
        await asyncio.sleep(PURGE_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    run_startup_migrations(engine)
    tasks = [asyncio.create_task(catalogo.loop()), asyncio.create_task(_purge_loop()),
             asyncio.create_task(fila.loop(SessionLocal))]
    yield
    for task in tasks:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title=settings.PROJECT_NAME, lifespan=lifespan)
app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.middleware("http")
async def no_cache_for_frontend(request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/health")
def health_check(response: Response):
    """200 só com o banco respondendo. O catálogo do DVRweb é informativo: sem ele
    as TVs continuam tocando (o streamer pede o RTSP direto), só o editor fica sem lista."""
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        response.status_code = 503
        return {"status": "degraded", "db": "error"}
    return {"status": "ok", "db": "ok", "dvrs_no_catalogo": len(catalogo.dvrs), "catalogo_erro": catalogo.erro or None}


FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
