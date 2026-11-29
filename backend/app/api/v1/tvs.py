"""Administração das TVs Roku (aba "TVs" do TV'sWEB). Leitura para qualquer
usuário logado no login central; escrita só para Administrador/Diretor (X-Auth-Role, ver
`app.core.access`). Toda alteração de configuração sobe `config_version`."""
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.access import require_tv_manager
from app.db.session import get_db
from app.models.tv import ESTADO_FALLBACK_LATENCIA, Tv
from app.models.tv_mosaico_tile import TvMosaicoTile
from app.models.tv_pareamento import TvPareamento
from app.schemas.tv import TvClaim, TvMosaicoUpdate, TvRead, TvUpdate
from app.services.dvrweb import catalogo
from app.services.tvs import hash_token, is_online, new_token, streamer_request, utcnow

router = APIRouter(prefix="/tvs", tags=["TVs"])
manager_only = [Depends(require_tv_manager)]

MOSAICO_MAX_TILES = 4


def _read(tv: Tv) -> TvRead:
    online = is_online(tv)
    return TvRead.model_validate(tv).model_copy(
        update={
            "online": online,
            "token_ativo": tv.token_hash is not None,
            "fallback_latencia": online and tv.estado == ESTADO_FALLBACK_LATENCIA,
        }
    )


def _require_catalogo() -> None:
    """Sem catálogo (DVRweb fora do ar desde a subida) não dá para validar DVRs."""
    if not catalogo.dvrs:
        raise HTTPException(status_code=503, detail=f"Catálogo de DVRs indisponível ({catalogo.erro or 'carregando'}). Tente de novo em instantes.")


def _get_tv(db: Session, tv_id: int) -> Tv:
    tv = db.get(Tv, tv_id)
    if not tv:
        raise HTTPException(status_code=404, detail="TV não encontrada")
    return tv


def _bump_version(tv: Tv) -> None:
    """Configuração mudou: a TV recarrega no próximo heartbeat. O fallback de
    latência vale "até a próxima troca de configuração", então o aviso do
    painel some já aqui (o app zera o fallback ao receber a versão nova)."""
    tv.config_version += 1
    if tv.estado == ESTADO_FALLBACK_LATENCIA:
        tv.estado = None


def _replace_tiles(db: Session, tv: Tv, tiles: list[tuple[int, int, int]]) -> None:
    """Troca o mosaico inteiro por `(posicao, dvr_id, canal)` e sobe a versão."""
    tv.tiles.clear()
    # apaga antes de inserir: senão o unique (tv_id, posicao) colide no flush
    db.flush()
    for posicao, dvr_id, canal in tiles:
        tv.tiles.append(TvMosaicoTile(posicao=posicao, dvr_id=dvr_id, canal=canal))
    _bump_version(tv)


@router.get("", response_model=list[TvRead])
def list_tvs(db: Session = Depends(get_db)):
    return [_read(tv) for tv in db.query(Tv).order_by(Tv.loja, Tv.nome).all()]


@router.get("/streams")
async def list_streams(db: Session = Depends(get_db)):
    """Mosaicos ao vivo no tv-streamer, com o nome das TVs que pediram cada um."""
    data = await streamer_request("GET", "/internal/sessions")
    names = {tv.id: tv.nome for tv in db.query(Tv.id, Tv.nome)}
    for s in data["sessoes"]:
        s["tvs"] = [names.get(tv_id, f"TV #{tv_id}") for tv_id in s.pop("tv_ids")]
    return data


@router.get("/{tv_id}", response_model=TvRead)
def get_tv(tv_id: int, db: Session = Depends(get_db)):
    return _read(_get_tv(db, tv_id))


@router.post("/claim", response_model=TvRead, status_code=201, dependencies=manager_only)
def claim_tv(payload: TvClaim, response: Response, db: Session = Depends(get_db)):
    """Sem `tv_id`: cria a TV (nome e loja obrigatórios). Com `tv_id`:
    re-pareamento — a TV existente fica com nome, loja, modo e mosaico, só
    troca o token (o anterior deixa de valer) e o aparelho (modelo/serial)."""
    tv = _get_tv(db, payload.tv_id) if payload.tv_id is not None else None
    if tv is None and (not payload.nome or not payload.nome.strip() or payload.loja is None):
        raise HTTPException(status_code=422, detail="Informe o nome e a loja da TV.")
    pareamento = (
        db.query(TvPareamento)
        .filter(
            TvPareamento.codigo == payload.codigo.strip().upper(),
            TvPareamento.tv_id.is_(None),
            TvPareamento.expira_em > utcnow(),
        )
        .first()
    )
    if not pareamento:
        raise HTTPException(status_code=404, detail="Código não encontrado ou expirado. Confira o código exibido na TV.")

    token = new_token()
    if tv is None:
        tv = Tv(nome=payload.nome.strip(), loja=payload.loja.value)
        db.add(tv)
    else:
        _bump_version(tv)
        response.status_code = 200
    tv.modelo = pareamento.modelo
    tv.serial = pareamento.serial
    tv.token_hash = hash_token(token)
    db.flush()
    pareamento.tv_id = tv.id
    pareamento.token_temporario = token
    db.commit()
    db.refresh(tv)
    return _read(tv)


@router.put("/{tv_id}", response_model=TvRead, dependencies=manager_only)
def update_tv(tv_id: int, payload: TvUpdate, db: Session = Depends(get_db)):
    tv = _get_tv(db, tv_id)
    changes = payload.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    changes = {f: v for f, v in changes.items() if getattr(tv, f) != v}
    if changes:
        for field, value in changes.items():
            setattr(tv, field, value)
        _bump_version(tv)
        db.commit()
        db.refresh(tv)
    return _read(tv)


@router.delete("/{tv_id}", status_code=204, dependencies=manager_only)
def delete_tv(tv_id: int, db: Session = Depends(get_db)):
    db.delete(_get_tv(db, tv_id))
    db.commit()
    return None


@router.put("/{tv_id}/mosaico", response_model=TvRead, dependencies=manager_only)
def update_mosaico(tv_id: int, payload: TvMosaicoUpdate, db: Session = Depends(get_db)):
    tv = _get_tv(db, tv_id)
    posicoes = [t.posicao for t in payload.tiles]
    if len(set(posicoes)) != len(posicoes):
        raise HTTPException(status_code=422, detail="Posição repetida no mosaico")
    dvr_ids = {t.dvr_id for t in payload.tiles}
    if dvr_ids:  # esvaziar o mosaico não depende do DVRweb
        _require_catalogo()
    missing = sorted(d for d in dvr_ids if not catalogo.existe(d))
    if missing:
        raise HTTPException(status_code=422, detail=f"DVR não encontrado: {', '.join(map(str, missing))}")
    _replace_tiles(db, tv, [(t.posicao, t.dvr_id, t.canal) for t in payload.tiles])
    db.commit()
    db.refresh(tv)
    return _read(tv)


@router.post("/{tv_id}/mosaico/importar", response_model=TvRead, dependencies=manager_only)
def import_mosaico(tv_id: int, plan: dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """Aceita o .json da aba "Exportar/Importar Planos" (`tiles: [{index,
    dvrId, channel, ...}]`, já em ordem de posição) e usa as 4 primeiras
    câmeras válidas como posições 0-3 do mosaico."""
    tv = _get_tv(db, tv_id)
    entries = plan.get("tiles")
    if not isinstance(entries, list):
        raise HTTPException(status_code=422, detail="Arquivo inválido: campo 'tiles' ausente ou não é uma lista.")

    _require_catalogo()
    existing = set(catalogo.dvrs)
    picked: list[tuple[int, int]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            dvr_id, canal = int(entry.get("dvrId")), int(entry.get("channel"))
        except (TypeError, ValueError):
            continue
        if dvr_id in existing and canal >= 1:
            picked.append((dvr_id, canal))
        if len(picked) == MOSAICO_MAX_TILES:
            break
    if not picked:
        raise HTTPException(status_code=422, detail="Nenhuma câmera válida no plano (DVR inexistente nesta base ou sem canal).")

    _replace_tiles(db, tv, [(posicao, dvr_id, canal) for posicao, (dvr_id, canal) in enumerate(picked)])
    db.commit()
    db.refresh(tv)
    return _read(tv)


@router.post("/{tv_id}/revogar-token", response_model=TvRead, dependencies=manager_only)
def revoke_token(tv_id: int, db: Session = Depends(get_db)):
    tv = _get_tv(db, tv_id)
    tv.token_hash = None
    db.commit()
    db.refresh(tv)
    return _read(tv)
