"""Administração dos quiosques e do catálogo de Aplicações (aba "Quiosques").
Leitura para qualquer usuário logado no login central; escrita só para
Administrador/Diretor (X-Auth-Role, ver `app.core.access`), como nas TVs.
Toda mudança que o agente precisa aplicar sobe `config_version`."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.access import require_kiosk_manager
from app.db.session import get_db
from app.models.quiosque import Aplicacao, Quiosque, QuiosqueMosaicoTile, QuiosquePareamento
from app.schemas.quiosque import (
    AplicacaoIn,
    AplicacaoRead,
    QuiosqueCarga,
    QuiosqueCargaLote,
    QuiosqueClaim,
    QuiosqueMosaicoDvrweb2,
    QuiosqueMosaicoUpdate,
    QuiosqueRead,
    QuiosqueUpdate,
)
from app.services import dvrweb2
from app.services.dvrweb import catalogo
from app.services.tvs import hash_token, is_online, new_token, utcnow

router = APIRouter(prefix="/quiosques", tags=["Quiosques"])
manager_only = [Depends(require_kiosk_manager)]


def _status(q: Quiosque, online: bool) -> str:
    if not online:
        return "offline"
    if (q.estado or "").lower().startswith("erro"):
        return "erro"
    return "rodando" if q.aplicacao_id is not None else "sem_carga"


def _read(q: Quiosque) -> QuiosqueRead:
    online = is_online(q)
    return QuiosqueRead.model_validate(q).model_copy(update={
        "online": online,
        "token_ativo": q.token_hash is not None,
        "status": _status(q, online),
        "aplicacao_nome": q.aplicacao.nome if q.aplicacao else None,
    })


def _get(db: Session, quiosque_id: int) -> Quiosque:
    q = db.get(Quiosque, quiosque_id)
    if not q:
        raise HTTPException(status_code=404, detail="Quiosque não encontrado")
    return q


def _get_app(db: Session, aplicacao_id: int) -> Aplicacao:
    app = db.get(Aplicacao, aplicacao_id)
    if not app:
        raise HTTPException(status_code=404, detail="Aplicação não encontrada")
    return app


def _check_app(db: Session, aplicacao_id: Optional[int]) -> None:
    """Carga nova precisa apontar para uma Aplicação existente e ativa (null = sem carga)."""
    if aplicacao_id is not None and not _get_app(db, aplicacao_id).ativo:
        raise HTTPException(status_code=422, detail="Aplicação desativada: ative-a no catálogo antes de enviar.")


def _set_carga(q: Quiosque, aplicacao_id: Optional[int]) -> None:
    q.aplicacao_id = aplicacao_id
    q.config_version += 1   # mesmo app de novo também conta: serve para "reenviar" a carga


# ----------------------------------------------------------------- catálogo de Aplicações
# (antes de /{quiosque_id} para "aplicacoes" não ser lido como id)


def _app_read(db: Session, app: Aplicacao) -> AplicacaoRead:
    em_uso = db.query(func.count(Quiosque.id)).filter(Quiosque.aplicacao_id == app.id).scalar()
    return AplicacaoRead.model_validate(app).model_copy(update={"em_uso": em_uso})


@router.get("/aplicacoes", response_model=list[AplicacaoRead])
def list_aplicacoes(db: Session = Depends(get_db)):
    return [_app_read(db, a) for a in db.query(Aplicacao).order_by(Aplicacao.nome).all()]


@router.post("/aplicacoes", response_model=AplicacaoRead, status_code=201, dependencies=manager_only)
def create_aplicacao(payload: AplicacaoIn, db: Session = Depends(get_db)):
    app = Aplicacao(**payload.model_dump())
    db.add(app)
    db.commit()
    db.refresh(app)
    return _app_read(db, app)


@router.put("/aplicacoes/{aplicacao_id}", response_model=AplicacaoRead, dependencies=manager_only)
def update_aplicacao(aplicacao_id: int, payload: AplicacaoIn, db: Session = Depends(get_db)):
    """Os quiosques com esta Aplicação recarregam (sobe o config_version deles)."""
    app = _get_app(db, aplicacao_id)
    changes = {f: v for f, v in payload.model_dump().items() if getattr(app, f) != v}
    if changes:
        for field, value in changes.items():
            setattr(app, field, value)
        for q in db.query(Quiosque).filter(Quiosque.aplicacao_id == app.id):
            q.config_version += 1
        db.commit()
        db.refresh(app)
    return _app_read(db, app)


@router.delete("/aplicacoes/{aplicacao_id}", status_code=204, dependencies=manager_only)
def delete_aplicacao(aplicacao_id: int, db: Session = Depends(get_db)):
    app = _get_app(db, aplicacao_id)
    em_uso = db.query(func.count(Quiosque.id)).filter(Quiosque.aplicacao_id == app.id).scalar()
    if em_uso:
        raise HTTPException(status_code=409, detail=f"Aplicação em uso por {em_uso} quiosque(s): envie outra carga a eles antes de excluir.")
    db.delete(app)
    db.commit()
    return None


# ----------------------------------------------------------------- quiosques


@router.get("", response_model=list[QuiosqueRead])
def list_quiosques(db: Session = Depends(get_db)):
    return [_read(q) for q in db.query(Quiosque).order_by(Quiosque.loja, Quiosque.nome).all()]


@router.post("/claim", response_model=QuiosqueRead, status_code=201, dependencies=manager_only)
def claim_quiosque(payload: QuiosqueClaim, response: Response, db: Session = Depends(get_db)):
    """Sem `quiosque_id`: cria o quiosque (nome e loja obrigatórios). Com
    `quiosque_id`: re-pareamento — mantém nome, loja e carga, troca o token
    (o anterior deixa de valer) e os dados do PC."""
    q = _get(db, payload.quiosque_id) if payload.quiosque_id is not None else None
    if q is None and (not payload.nome or not payload.nome.strip() or payload.loja is None):
        raise HTTPException(status_code=422, detail="Informe o nome e a loja do quiosque.")
    pareamento = (
        db.query(QuiosquePareamento)
        .filter(
            QuiosquePareamento.codigo == payload.codigo.strip().upper(),
            QuiosquePareamento.quiosque_id.is_(None),
            QuiosquePareamento.expira_em > utcnow(),
        )
        .first()
    )
    if not pareamento:
        raise HTTPException(status_code=404, detail="Código não encontrado ou expirado. Confira o código exibido no quiosque.")

    token = new_token()
    if q is None:
        q = Quiosque(nome=payload.nome.strip(), loja=payload.loja.value)
        db.add(q)
    else:
        q.config_version += 1
        response.status_code = 200
    q.hostname = pareamento.hostname
    q.so_versao = pareamento.so_versao
    q.hw_resumo = pareamento.hw_resumo
    q.token_hash = hash_token(token)
    db.flush()
    pareamento.quiosque_id = q.id
    pareamento.token_temporario = token
    db.commit()
    db.refresh(q)
    return _read(q)


@router.post("/carga", response_model=list[QuiosqueRead], dependencies=manager_only)
def carga_em_lote(payload: QuiosqueCargaLote, db: Session = Depends(get_db)):
    """A mesma carga para uma lista de quiosques ou para todos os de uma loja."""
    _check_app(db, payload.aplicacao_id)
    query = db.query(Quiosque)
    if payload.loja is not None:
        alvos = query.filter(Quiosque.loja == payload.loja.value).all()
    else:
        ids = set(payload.quiosque_ids)
        alvos = query.filter(Quiosque.id.in_(ids)).all()
        faltando = sorted(ids - {q.id for q in alvos})
        if faltando:
            raise HTTPException(status_code=404, detail=f"Quiosque não encontrado: {', '.join(map(str, faltando))}")
    if not alvos:
        raise HTTPException(status_code=404, detail="Nenhum quiosque nesta loja.")
    for q in alvos:
        _set_carga(q, payload.aplicacao_id)
    db.commit()
    return [_read(q) for q in sorted(alvos, key=lambda q: (q.loja, q.nome))]


@router.get("/{quiosque_id}", response_model=QuiosqueRead)
def get_quiosque(quiosque_id: int, db: Session = Depends(get_db)):
    return _read(_get(db, quiosque_id))


@router.put("/{quiosque_id}", response_model=QuiosqueRead, dependencies=manager_only)
def update_quiosque(quiosque_id: int, payload: QuiosqueUpdate, db: Session = Depends(get_db)):
    q = _get(db, quiosque_id)
    changes = payload.model_dump(mode="json", exclude_unset=True)
    changes = {f: v for f, v in changes.items() if v is not None or f == "aplicacao_id"}
    if "aplicacao_id" in changes and changes["aplicacao_id"] != q.aplicacao_id:
        _check_app(db, changes["aplicacao_id"])
    changes = {f: v for f, v in changes.items() if getattr(q, f) != v}
    if changes:
        for field, value in changes.items():
            setattr(q, field, value)
        q.config_version += 1
        db.commit()
        db.refresh(q)
    return _read(q)


@router.delete("/{quiosque_id}", status_code=204, dependencies=manager_only)
def delete_quiosque(quiosque_id: int, db: Session = Depends(get_db)):
    db.query(QuiosquePareamento).filter(QuiosquePareamento.quiosque_id == quiosque_id).delete()
    db.delete(_get(db, quiosque_id))
    db.commit()
    return None


@router.post("/{quiosque_id}/carga", response_model=QuiosqueRead, dependencies=manager_only)
def enviar_carga(quiosque_id: int, payload: QuiosqueCarga, db: Session = Depends(get_db)):
    q = _get(db, quiosque_id)
    _check_app(db, payload.aplicacao_id)
    _set_carga(q, payload.aplicacao_id)
    db.commit()
    db.refresh(q)
    return _read(q)


@router.post("/{quiosque_id}/revogar-token", response_model=QuiosqueRead, dependencies=manager_only)
def revoke_token(quiosque_id: int, db: Session = Depends(get_db)):
    q = _get(db, quiosque_id)
    q.token_hash = None
    db.commit()
    db.refresh(q)
    return _read(q)


@router.get("/dvrweb2/mosaicos")
async def listar_mosaicos_dvrweb2():
    """Mosaicos do DVRweb v2 para o seletor do painel (vazio se a integração estiver desligada)."""
    if not dvrweb2.ligado():
        return []
    try:
        return await dvrweb2.mosaicos()
    except dvrweb2.Dvrweb2Error as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.put("/{quiosque_id}/mosaico-dvrweb2", response_model=QuiosqueRead, dependencies=manager_only)
async def definir_mosaico_dvrweb2(quiosque_id: int, payload: QuiosqueMosaicoDvrweb2, db: Session = Depends(get_db)):
    """Aponta o quiosque para um mosaico do DVRweb v2 (ou volta para a grade própria com null)."""
    q = _get(db, quiosque_id)
    if payload.mosaico_id is not None:
        if not dvrweb2.ligado():
            raise HTTPException(status_code=503, detail="Integração com o DVRweb v2 desligada neste ambiente.")
        try:
            await dvrweb2.mosaico(payload.mosaico_id)
        except dvrweb2.Dvrweb2Error as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    q.dvrweb2_mosaico_id = payload.mosaico_id
    q.config_version += 1
    db.commit()
    db.refresh(q)
    return _read(q)


@router.put("/{quiosque_id}/mosaico", response_model=QuiosqueRead, dependencies=manager_only)
def update_mosaico(quiosque_id: int, payload: QuiosqueMosaicoUpdate, db: Session = Depends(get_db)):
    """Grade (1x1/2x2/3x3), stream (main/sub) e câmeras do visualizador de mosaico.
    Troca tudo de uma vez e sobe o config_version (o visualizador remonta a grade
    sozinho em até 30 s, sem fechar)."""
    q = _get(db, quiosque_id)
    dvr_ids = {t.dvr_id for t in payload.tiles}
    if dvr_ids and not catalogo.dvrs:
        raise HTTPException(status_code=503, detail=f"Catálogo de DVRs indisponível ({catalogo.erro or 'carregando'}). Tente de novo em instantes.")
    faltando = sorted(d for d in dvr_ids if not catalogo.existe(d))
    if faltando:
        raise HTTPException(status_code=422, detail=f"DVR não encontrado: {', '.join(map(str, faltando))}")
    q.mosaico_layout, q.mosaico_qualidade = payload.layout, payload.qualidade
    q.tiles.clear()
    db.flush()   # apaga antes de inserir: senão o unique (quiosque_id, posicao) colide
    for t in sorted(payload.tiles, key=lambda t: t.posicao):
        q.tiles.append(QuiosqueMosaicoTile(posicao=t.posicao, dvr_id=t.dvr_id, canal=t.canal))
    q.config_version += 1
    db.commit()
    db.refresh(q)
    return _read(q)
