"""Cliente da API interna do DVRweb v2 (rede Docker, nunca pelo gateway).

Usado pelos quiosques que mostram um MOSAICO DO DVRweb v2 (tela de inibição):
- lista de mosaicos para o painel escolher;
- o mosaico com as URLs RTSP de cada posição (usuário só de visualização do DVR);
- eventos do player (câmera caiu/voltou), repassados ao v2 que abre/fecha incidente.

Sem DVRWEB2_INTERNAL_URL/TOKEN no .env, tudo isto fica desligado e os quiosques
seguem com o mosaico próprio do TV'sWEB (DVRweb v1), como antes.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("tvsweb.dvrweb2")
_VERSOES: dict[int, tuple[float, int]] = {}   # mosaico_id -> (quando, versão), cache curto


class Dvrweb2Error(Exception):
    pass


def ligado() -> bool:
    return bool(settings.DVRWEB2_INTERNAL_URL and settings.DVRWEB2_INTERNAL_TOKEN)


async def _chamar(metodo: str, caminho: str, json: Optional[dict] = None, timeout: float = 8.0):
    if not ligado():
        raise Dvrweb2Error("integração com o DVRweb v2 desligada")
    try:
        async with httpx.AsyncClient(base_url=settings.DVRWEB2_INTERNAL_URL, timeout=timeout) as c:
            r = await c.request(metodo, caminho, json=json, headers={"X-Internal-Token": settings.DVRWEB2_INTERNAL_TOKEN})
    except httpx.HTTPError as exc:
        raise Dvrweb2Error(f"DVRweb v2 fora do ar ({exc.__class__.__name__})") from None
    if r.status_code == 404:
        raise Dvrweb2Error("mosaico não encontrado no DVRweb v2")
    if r.status_code >= 400:
        raise Dvrweb2Error(f"DVRweb v2 respondeu {r.status_code}")
    return r.json()


async def mosaicos() -> list[dict]:
    return await _chamar("GET", "/internal/v1/mosaicos")


async def mosaico(mosaico_id: int) -> dict:
    """Mosaico com as URLs RTSP. Nunca logar o resultado (tem senha)."""
    dados = await _chamar("GET", f"/internal/v1/mosaicos/{mosaico_id}")
    _VERSOES[mosaico_id] = (time.monotonic(), int(dados.get("versao") or 1))
    return dados


async def versao(mosaico_id: int) -> int:
    """Versão do mosaico (sobe a cada edição no v2), com cache de 20 s: o player
    consulta /kiosk/me/config a cada 30 s e compara para saber se recarrega."""
    quando, v = _VERSOES.get(mosaico_id, (0.0, 0))
    if time.monotonic() - quando < 20:
        return v
    try:
        for m in await mosaicos():
            _VERSOES[m["id"]] = (time.monotonic(), int(m.get("versao") or 1))
    except Dvrweb2Error as exc:
        logger.warning("versão do mosaico %s não atualizada: %s", mosaico_id, exc)
    return _VERSOES.get(mosaico_id, (0.0, v))[1]


async def enviar_evento(origem: str, camera_id: int, evento: str, detalhe: Optional[str]) -> None:
    await _chamar("POST", "/internal/v1/stream-eventos",
                  json={"origem": origem[:80], "camera_id": camera_id, "evento": evento,
                        "detalhe": (detalhe or None) and detalhe[:500]})
