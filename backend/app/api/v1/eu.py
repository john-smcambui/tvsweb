"""Quem está usando o painel (nível vindo do login central) e a versão do TV'sWEB."""
from pathlib import Path

from fastapi import APIRouter, Request

from app.core.access import TV_MANAGERS

router = APIRouter(tags=["Painel"])
_VERSION_FILE = Path(__file__).resolve().parents[4] / "VERSION"


def app_version() -> str:
    try:
        return _VERSION_FILE.read_text().strip()
    except OSError:
        return "dev"


@router.get("/eu")
def eu(request: Request):
    nivel = request.headers.get("x-auth-role", "")
    return {"nivel": nivel or None, "gestor": nivel in TV_MANAGERS, "versao": app_version()}
