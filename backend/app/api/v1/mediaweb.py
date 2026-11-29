"""MediaWeb no painel (aba MediaWeb): lista por TV, forçar atualização, editar a
playlist/orientação e enviar arquivos. Leitura para quem está logado; escrita só
para Administrador/Diretor (como o resto do TV'sWEB, ver app.core.access)."""
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.tvs import _bump_version, _get_tv
from app.core.access import require_tv_manager
from app.db.session import get_db
from app.models.midia import Midia, TvMidiaItem
from app.models.tv import Tv, TvFormato, TvModo, TvOrientacao
from app.services import midia as mw
from app.services.tvs import is_online

router = APIRouter(prefix="/mediaweb", tags=["MediaWeb"])
manager_only = [Depends(require_tv_manager)]


def _codigo(tv: Tv) -> str:
    return f"TV-{tv.id:03d}"


def _item_read(db: Session, tv: Tv, item: TvMidiaItem) -> dict:
    m = item.midia
    r = mw.rendition_do_item(db, tv, item)
    return {
        "id": item.id, "midia_id": m.id, "ordem": item.ordem, "tipo": m.tipo, "nome": m.nome_original,
        "thumb_url": f"api/v1/mediaweb/midias/{m.id}/thumb",
        "duracao_s": item.duracao_s if m.tipo == "imagem" else m.duracao_s,
        "formato": item.formato, "com_audio": item.com_audio, "tem_audio": m.tem_audio,
        "largura": m.largura, "altura": m.altura,
        "rendition": {"status": r.status, "progresso": r.progresso, "erro": r.erro} if r else {"status": "pendente", "progresso": 0, "erro": None},
    }


def _tv_read(db: Session, tv: Tv) -> dict:
    online = is_online(tv)
    situacao = mw.situacao_playlist(db, tv)
    return {
        "id": tv.id, "codigo": _codigo(tv), "nome": tv.nome, "loja": tv.loja, "modo": tv.modo, "online": online,
        "status": mw.status_mediaweb(online, tv.playlist_version, tv.playlist_confirmada),
        "playlist_version": tv.playlist_version, "playlist_confirmada": tv.playlist_confirmada,
        "tocando_agora": tv.tocando_agora, "orientacao": tv.orientacao, "formato_padrao": tv.formato_padrao,
        "resolucao": "x".join(map(str, mw.resolucao_da_tv(tv))), "resolucao_informada": tv.resolucao is not None,
        "app_version": tv.app_version, "situacao": situacao,
        "itens": [_item_read(db, tv, i) for i in tv.midia_itens],
    }


@router.get("/tvs")
def list_tvs(db: Session = Depends(get_db)):
    tvs = db.query(Tv).order_by(Tv.loja, Tv.nome).all()
    return {"tvs": [_tv_read(db, tv) for tv in tvs], "disco": mw.disco(), "encoder": mw.fila.hw}


@router.post("/tvs/{tv_id}/forcar", dependencies=manager_only)
def forcar(tv_id: int, db: Session = Depends(get_db)):
    """Nova playlist_version: a TV baixa de novo no próximo heartbeat e confirma.
    Renditions com erro voltam para a fila."""
    tv = _get_tv(db, tv_id)
    tv.playlist_version += 1
    mw.garantir_renditions(db, tv, resetar_erros=True)
    db.commit()
    db.refresh(tv)
    return _tv_read(db, tv)


class ItemIn(BaseModel):
    midia_id: int
    duracao_s: int = Field(default=10, ge=1, le=3600)
    formato: Optional[TvFormato] = None      # None = padrão da TV
    com_audio: bool = False


class MediawebIn(BaseModel):
    orientacao: TvOrientacao
    formato_padrao: TvFormato = TvFormato.AJUSTAR
    itens: list[ItemIn] = Field(max_length=200)
    ativar_mediaweb: bool = False             # True: a TV passa para o modo MediaWeb


@router.put("/tvs/{tv_id}", dependencies=manager_only)
def salvar(tv_id: int, payload: MediawebIn, db: Session = Depends(get_db)):
    tv = _get_tv(db, tv_id)
    ids = {i.midia_id for i in payload.itens}
    midias = {m.id: m for m in db.query(Midia).filter(Midia.id.in_(ids))} if ids else {}
    faltando = sorted(ids - set(midias))
    if faltando:
        raise HTTPException(status_code=422, detail=f"Arquivo não encontrado: {', '.join(map(str, faltando))}")
    tv.orientacao = payload.orientacao.value
    tv.formato_padrao = payload.formato_padrao.value
    tv.midia_itens.clear()
    db.flush()
    for ordem, i in enumerate(payload.itens):
        m = midias[i.midia_id]
        tv.midia_itens.append(TvMidiaItem(
            midia_id=m.id, ordem=ordem, duracao_s=i.duracao_s,
            formato=i.formato.value if i.formato else None,
            com_audio=bool(i.com_audio and m.tipo == "video" and m.tem_audio),
        ))
    if payload.ativar_mediaweb:
        tv.modo = TvModo.MEDIAWEB.value
    tv.playlist_version += 1
    _bump_version(tv)
    db.flush()
    db.refresh(tv)
    mw.garantir_renditions(db, tv)
    db.commit()
    db.refresh(tv)
    return _tv_read(db, tv)


@router.post("/midias", status_code=201, dependencies=manager_only)
async def enviar(request: Request, arquivo: UploadFile = File(...), db: Session = Depends(get_db)):
    async def chunks():
        while True:
            bloco = await arquivo.read(1024 * 1024)
            if not bloco:
                return
            yield bloco

    try:
        m = await mw.receber(db, arquivo.filename or "arquivo", chunks(), request.headers.get("x-auth-role"))
    except mw.MidiaInvalida as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"id": m.id, "tipo": m.tipo, "nome": m.nome_original, "tem_audio": m.tem_audio,
            "duracao_s": m.duracao_s, "largura": m.largura, "altura": m.altura,
            "thumb_url": f"api/v1/mediaweb/midias/{m.id}/thumb"}


@router.get("/midias/{midia_id}/thumb")
def thumb(midia_id: int, db: Session = Depends(get_db)):
    m = db.get(Midia, midia_id)
    path = mw.thumb_path(m) if m else None
    if path is None or not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/disco")
def disco():
    return mw.disco()


