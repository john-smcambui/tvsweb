"""Serviço tvsweb-streamer: roda os ffmpeg dos mosaicos e serve o HLS.

Processo separado da API (docker-compose: serviço tvsweb-streamer), para a carga
de vídeo não derrubar o painel. Rotas:
  /internal/...             só para a API do TV'sWEB (cabeçalho X-Internal-Token)
  /api/v1/app/hls/<sid>/... playlist e segmentos, via gateway (sem login: o sid
                            aleatório é a credencial, o token da TV nunca vai na URL)
  /api/v1/tv/hls/<sid>/...  o mesmo, no caminho antigo do DVRweb (app antigo)
"""
import hmac
import logging
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.security import streamer_token
from streamer.sessions import CapacityError, ext_x_start, manager

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

logging.getLogger("httpx").setLevel(logging.WARNING)  # sem uma linha por consulta ao DVRweb


@asynccontextmanager
async def lifespan(_: FastAPI):
    await manager.start()
    yield
    await manager.shutdown()


app = FastAPI(title="tvsweb-streamer", lifespan=lifespan)

SID_RE = re.compile(r"[a-f0-9]{16,64}")
SEGMENT_RE = re.compile(r"seg_[0-9]+\.ts")


def require_internal(x_internal_token: str = Header(default="")) -> None:
    if not hmac.compare_digest(x_internal_token, streamer_token()):
        raise HTTPException(status_code=403, detail="rota interna do tv-streamer")


class TileIn(BaseModel):
    posicao: int = Field(ge=0, le=3)
    dvr_id: int
    canal: int = Field(ge=1)


class SessionRequest(BaseModel):
    tv_id: int
    qualidade: str = Field(pattern="^(main|sub)$")
    perfil: str = Field(default="normal", pattern="^(normal|baixa)$")
    tiles: list[TileIn] = Field(min_length=1, max_length=4)
    qualidade_exata: bool = False  # benchmark: ignora TV_MOSAICO_QUALIDADE_MAX


@app.get("/health")
def health():
    return {"status": "ok", "hw": manager.hw, "sessoes": len(manager.sessions)}


@app.post("/internal/sessions", dependencies=[Depends(require_internal)])
async def acquire_session(req: SessionRequest):
    tiles = [(t.posicao, t.dvr_id, t.canal) for t in req.tiles]
    try:
        s, qualidade = await manager.acquire(req.tv_id, tiles, req.qualidade, req.perfil, exata=req.qualidade_exata)
    except CapacityError as exc:
        raise HTTPException(status_code=503, detail=f"Servidor de vídeo no limite ({exc}). Tente de novo em instantes.")
    return {"sid": s.sid, "qualidade_efetiva": qualidade, "perfil": s.perfil,
            "primeiro_segmento_s": s.first_segment_seconds}


@app.get("/internal/sessions", dependencies=[Depends(require_internal)])
def list_sessions():
    return {"hw": manager.hw, "max_sessoes": settings.TV_MOSAICO_MAX_SESSOES,
            "sessoes": [s.info() for s in manager.sessions.values()]}


@app.delete("/internal/sessions/{sid}", status_code=204, dependencies=[Depends(require_internal)])
async def stop_session(sid: str):
    s = manager.sessions.get(sid)
    if s:
        await manager.stop(s)


@app.get("/api/v1/app/hls/{sid}/{name}")
@app.get("/api/v1/tv/hls/{sid}/{name}", include_in_schema=False)
def hls_file(sid: str, name: str):
    if not SID_RE.fullmatch(sid) or not (name == "index.m3u8" or SEGMENT_RE.fullmatch(name)):
        raise HTTPException(status_code=404)
    s = manager.touch(sid) if name == "index.m3u8" else manager.sessions.get(sid)
    path = s.dir / name if s else None
    if path is None or not path.exists():
        raise HTTPException(status_code=404)
    if name == "index.m3u8":
        lines = path.read_text().splitlines()
        if lines and lines[0] == "#EXTM3U":
            # cada perfil começa a uma distância da borda ao vivo (ver PERFIS)
            lines.insert(1, ext_x_start(s.perfil, settings.TV_MOSAICO_SEGMENTO_S))
        return Response("\n".join(lines) + "\n", media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-cache"})
    return FileResponse(path, media_type="video/mp2t", headers={"Cache-Control": "public, max-age=10"})
