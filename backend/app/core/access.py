"""Nível de acesso vindo do login central (gateway Nginx).

O TV'sWEB não tem login próprio: o gateway valida a sessão (auth_request) e
repassa o nível em X-Auth-Role, sobrescrevendo o que vier do navegador. A API
só escuta em 127.0.0.1, então o cabeçalho só chega pelo gateway.
"""
from fastapi import HTTPException, Request

TV_MANAGERS = ("administrador", "diretor")


def require_tv_manager(request: Request) -> None:
    """Parear, configurar, revogar e excluir TVs e mexer no mosaico: Administrador e Diretor."""
    if request.headers.get("x-auth-role", "") not in TV_MANAGERS:
        raise HTTPException(status_code=403, detail="Seu nível de acesso não permite gerenciar TVs (só Administrador ou Diretor).")


def require_kiosk_manager(request: Request) -> None:
    """Parear, configurar, enviar carga e mexer no catálogo de Aplicações: mesmos níveis das TVs."""
    if request.headers.get("x-auth-role", "") not in TV_MANAGERS:
        raise HTTPException(status_code=403, detail="Seu nível de acesso não permite gerenciar quiosques (só Administrador ou Diretor).")
