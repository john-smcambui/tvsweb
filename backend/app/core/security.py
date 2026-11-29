"""Segredos do TV'sWEB: criptografia em repouso, tokens derivados e redação de logs."""
from __future__ import annotations

import hashlib
import hmac
import re
from functools import lru_cache
from typing import Iterable, Optional
from urllib.parse import quote, unquote, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.types import Text, TypeDecorator

from app.core.config import settings


@lru_cache
def _fernet() -> Fernet:
    return Fernet(settings.TVSWEB_SECRET_KEY.encode())


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


class EncryptedText(TypeDecorator):
    """Coluna criptografada (Fernet com TVSWEB_SECRET_KEY): quem ler o banco ou um
    dump vê só o texto cifrado. Diferente do DVRweb, não aceita texto puro legado:
    um valor que não descriptografa é tratado como ausente."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else encrypt(value)

    def process_result_value(self, value: Optional[str], dialect) -> Optional[str]:
        if value is None:
            return None
        try:
            return decrypt(value)
        except InvalidToken:
            return None


def derived_token(purpose: str) -> str:
    """Token de uso interno derivado da chave do TV'sWEB (sem variável nova no .env)."""
    return hmac.new(settings.TVSWEB_SECRET_KEY.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def streamer_token() -> str:
    return derived_token("tvsweb-streamer-internal")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# userinfo de qualquer URL rtsp/http, guloso até o último "@" antes da barra/espaço
_URL_USERINFO_RE = re.compile(r"(?i)\b(rtsps?|https?)://[^\s/]*@")


def secrets_from_url(url: str) -> tuple[str, ...]:
    """Senha de uma URL RTSP como pode aparecer num log: url-encoded e pura."""
    try:
        password = urlsplit(url).password
    except ValueError:
        return ()
    if not password:
        return ()
    raw = unquote(password)
    return tuple({v for v in (password, raw, quote(raw, safe=""), quote(raw)) if len(v) >= 3})


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Tira credenciais de qualquer texto antes de logar ou devolver em erro."""
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}://***:***@", text)
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            text = text.replace(secret, "***")
    return text
