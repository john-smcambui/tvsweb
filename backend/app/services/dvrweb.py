"""Cliente da API interna do DVRweb (rede interna do Docker, nunca pelo gateway).

- Catálogo de DVRs (id, nome, loja, canais cadastrados): fica em memória e é
  atualizado a cada DVR_CATALOGO_SEGUNDOS por uma tarefa em background da API.
- URL RTSP (com usuário e senha do DVR): pedida só quando o streamer inicia uma
  sessão de mosaico. Nunca é gravada no banco do TV'sWEB nem em log (ver
  app.core.security.redact).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("tvsweb.dvrweb")


class DvrwebError(Exception):
    """DVRweb fora do ar ou recusou a chamada interna."""


def _headers() -> dict:
    return {"X-Internal-Token": settings.DVRWEB_INTERNAL_TOKEN}


async def _get(path: str, params: Optional[dict] = None, timeout: float = 10.0):
    try:
        async with httpx.AsyncClient(base_url=settings.DVRWEB_INTERNAL_URL, timeout=timeout) as client:
            resp = await client.get(path, params=params, headers=_headers())
    except httpx.HTTPError as exc:
        raise DvrwebError(f"DVRweb fora do ar ({exc.__class__.__name__})") from None
    if resp.status_code == 404:
        raise DvrwebError("não encontrado no DVRweb")
    if resp.status_code >= 400:
        raise DvrwebError(f"DVRweb respondeu {resp.status_code}")
    return resp.json()


class Catalogo:
    """Catálogo de DVRs em memória (o painel e a API do app leem daqui)."""

    def __init__(self) -> None:
        self.dvrs: dict[int, dict] = {}
        self.atualizado_em: float = 0.0
        self.erro: str = ""

    async def atualizar(self) -> None:
        try:
            dvrs = await _get("/internal/v1/dvrs")
        except DvrwebError as exc:
            self.erro = str(exc)
            logger.warning("catálogo de DVRs não atualizado: %s (mantendo %d DVR(s) em cache)", exc, len(self.dvrs))
            return
        self.dvrs = {d["id"]: d for d in dvrs}
        self.atualizado_em = time.time()
        self.erro = ""

    def nome(self, dvr_id: int) -> str:
        dvr = self.dvrs.get(dvr_id)
        return dvr["nome"] if dvr else f"DVR #{dvr_id}"

    def existe(self, dvr_id: int) -> bool:
        return dvr_id in self.dvrs

    async def loop(self) -> None:
        while True:
            await self.atualizar()
            await asyncio.sleep(settings.DVR_CATALOGO_SEGUNDOS)


catalogo = Catalogo()


async def canais_ao_vivo(dvr_id: int) -> list[dict]:
    """Nomes reais das câmeras do DVR (consulta ISAPI feita pelo DVRweb)."""
    return await _get(f"/internal/v1/dvrs/{dvr_id}/canais-ao-vivo", timeout=20.0)


async def rtsp(dvr_id: int, canal: int, qualidade: str) -> dict:
    """{"url": "rtsp://usuario:senha@...", "dvr_nome": "..."}. Só o streamer chama."""
    return await _get(f"/internal/v1/dvrs/{dvr_id}/rtsp", params={"canal": canal, "qualidade": qualidade})


# URL RTSP para o visualizador dos quiosques: cache curtíssimo, só em memória, para que
# vários quiosques abrindo o mesmo mosaico ao mesmo tempo não virem N chamadas ao DVRweb.
RTSP_CACHE_SEGUNDOS = 10.0
_rtsp_cache: dict[tuple[int, int, str], tuple[float, dict]] = {}


async def rtsp_cacheado(dvr_id: int, canal: int, qualidade: str) -> dict:
    chave = (dvr_id, canal, qualidade)
    agora = time.monotonic()
    hit = _rtsp_cache.get(chave)
    if hit and agora - hit[0] < RTSP_CACHE_SEGUNDOS:
        return hit[1]
    data = await rtsp(dvr_id, canal, qualidade)
    for k in [k for k, (t, _) in _rtsp_cache.items() if agora - t >= RTSP_CACHE_SEGUNDOS]:
        del _rtsp_cache[k]
    _rtsp_cache[chave] = (agora, data)
    return data
