"""Regras compartilhadas do módulo de TVs Roku: token, código de
pareamento, status online, limpeza de pareamentos vencidos e chamada às
rotas internas do tvsweb-streamer."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_token, streamer_token  # noqa: F401  (reexportados)
from app.models.quiosque import QuiosquePareamento
from app.models.tv import Tv
from app.models.tv_pareamento import TvPareamento

PAIRING_TTL = timedelta(minutes=10)
ONLINE_WINDOW = timedelta(minutes=2)
# sem 0/O e 1/I: o código é lido na TV e digitado à mão na aba "TVs"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Postgres devolve `DateTime(timezone=True)` com fuso; SQLite (testes)
    devolve sem — trata o valor sem fuso como UTC para poder comparar."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def generate_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def new_token() -> str:
    return secrets.token_urlsafe(32)


async def streamer_request(method: str, path: str, json: Optional[dict] = None) -> dict:
    """Chama uma rota interna do tvsweb-streamer. Fora do ar vira 503; o 503 de
    capacidade do streamer passa adiante com a mesma mensagem."""
    try:
        async with httpx.AsyncClient(base_url=settings.TV_STREAMER_URL, timeout=35.0) as client:
            resp = await client.request(method, path, json=json, headers={"X-Internal-Token": streamer_token()})
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail=f"Servidor de vídeo fora do ar ({exc.__class__.__name__}).")
    if resp.status_code >= 400:
        detail = resp.json().get("detail") if resp.headers.get("content-type", "").startswith("application/json") else resp.text
        raise HTTPException(status_code=503 if resp.status_code >= 500 else resp.status_code, detail=detail)
    return resp.json()


def is_online(tv: Tv) -> bool:
    last = as_utc(tv.ultimo_contato)
    return last is not None and utcnow() - last < ONLINE_WINDOW


def purge_expired_pairings(db: Session) -> int:
    """Apaga pedidos de pareamento vencidos (TVs e quiosques) — reivindicados ou
    não (o token temporário de um pedido reivindicado também não deve sobrar no banco)."""
    removed = sum(
        db.query(model).filter(model.expira_em < utcnow()).delete(synchronize_session=False)
        for model in (TvPareamento, QuiosquePareamento)
    )
    db.commit()
    return removed
