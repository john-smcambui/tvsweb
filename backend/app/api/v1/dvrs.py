"""Catálogo de DVRs para o editor de mosaico (vem do DVRweb pela API interna).

Só leitura e sem segredos: id, nome, loja e canais. A URL RTSP com a senha
nunca passa por aqui (só o streamer a pede, direto ao DVRweb).
"""
from fastapi import APIRouter, HTTPException

from app.services import dvrweb
from app.services.dvrweb import DvrwebError, catalogo

router = APIRouter(prefix="/dvrs", tags=["DVRs (catálogo do DVRweb)"])


@router.get("")
def list_dvrs():
    return [
        {"id": d["id"], "nome": d["nome"], "loja": d["loja"], "ativo": d.get("ativo", True)}
        for d in sorted(catalogo.dvrs.values(), key=lambda d: (d["loja"], d["nome"]))
    ]


@router.get("/{dvr_id}/canais")
async def list_canais(dvr_id: int):
    """Câmeras do DVR com o nome real (ISAPI, pelo DVRweb). Se o DVR não responder,
    cai para os canais cadastrados no DVRweb."""
    dvr = catalogo.dvrs.get(dvr_id)
    if dvr is None:
        raise HTTPException(status_code=404, detail="DVR não encontrado no catálogo do DVRweb")
    try:
        return await dvrweb.canais_ao_vivo(dvr_id)
    except DvrwebError:
        return [{"channel_number": c["numero"], "name": c.get("nome") or f"Canal {c['numero']}"} for c in dvr.get("canais", [])]
