"""Endpoints chamados pelo agente do quiosque (não pelo navegador).

Mesmo esquema do app da TV (`app_tv.py`): pareamento sem autenticação (o PC
ainda não tem token); o resto exige o token fixo em X-Kiosk-Token.
"""
import asyncio
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.quiosque import MOSAICO_LAYOUTS, Quiosque, QuiosquePareamento
from app.schemas.quiosque import (
    KioskConfig,
    KioskConfigAplicacao,
    KioskHeartbeat,
    KioskHeartbeatRead,
    KioskMosaico,
    KioskMosaicoTile,
    KioskPairStart,
    KioskPairStartRead,
    KioskPairStatus,
    KioskStreamEvento,
)
from app.services import dvrweb, dvrweb2
from app.services.tvs import PAIRING_TTL, as_utc, generate_code, hash_token, utcnow

router = APIRouter(prefix="/kiosk", tags=["Agente do quiosque"])


def get_current_kiosk(x_kiosk_token: Optional[str] = Header(default=None), db: Session = Depends(get_db)) -> Quiosque:
    q = db.query(Quiosque).filter(Quiosque.token_hash == hash_token(x_kiosk_token)).first() if x_kiosk_token else None
    if not q or not q.ativo:
        raise HTTPException(status_code=401, detail="Token de quiosque inválido ou quiosque desativado")
    return q


@router.post("/pair/start", response_model=KioskPairStartRead, status_code=201)
def pair_start(payload: KioskPairStart, db: Session = Depends(get_db)):
    now = utcnow()
    # o código só precisa ser único entre os pedidos ainda pendentes
    for _ in range(10):
        codigo = generate_code()
        taken = (
            db.query(QuiosquePareamento.id)
            .filter(QuiosquePareamento.codigo == codigo, QuiosquePareamento.quiosque_id.is_(None),
                    QuiosquePareamento.expira_em > now)
            .first()
        )
        if not taken:
            break
    else:
        raise HTTPException(status_code=503, detail="Não foi possível gerar um código de pareamento, tente de novo")

    pareamento = QuiosquePareamento(
        codigo=codigo,
        pair_id=str(uuid.uuid4()),
        device_id=payload.device_id,
        hostname=payload.hostname,
        so_versao=payload.so_versao,
        hw_resumo=payload.hw_resumo,
        expira_em=now + PAIRING_TTL,
    )
    db.add(pareamento)
    db.commit()
    return KioskPairStartRead(pair_id=pareamento.pair_id, codigo=codigo, expira_em=pareamento.expira_em)


@router.get("/pair/status", response_model=KioskPairStatus)
def pair_status(pair_id: str, db: Session = Depends(get_db)):
    pareamento = db.query(QuiosquePareamento).filter(QuiosquePareamento.pair_id == pair_id).first()
    if not pareamento:
        return KioskPairStatus(status="expirado")  # já removido pela limpeza de vencidos
    if pareamento.quiosque_id is not None:
        token = pareamento.token_temporario
        if token:
            pareamento.token_temporario = None  # entregue uma única vez
            db.commit()
        return KioskPairStatus(status="pareado", token=token)
    if as_utc(pareamento.expira_em) <= utcnow():
        return KioskPairStatus(status="expirado")
    return KioskPairStatus(status="aguardando")


async def versao_efetiva(q: Quiosque) -> int:
    """Com mosaico do DVRweb v2, editar o mosaico lá também precisa recarregar o player:
    a versão vira config_version*1000 + versão do mosaico (o player só compara igualdade)."""
    if q.dvrweb2_mosaico_id and dvrweb2.ligado():
        return q.config_version * 1000 + await dvrweb2.versao(q.dvrweb2_mosaico_id)
    return q.config_version


@router.get("/me/config", response_model=KioskConfig)
async def me_config(q: Quiosque = Depends(get_current_kiosk)):
    app = q.aplicacao if q.aplicacao is not None and q.aplicacao.ativo else None
    return KioskConfig(
        quiosque_id=q.id,
        nome=q.nome,
        config_version=await versao_efetiva(q),
        aplicacao=KioskConfigAplicacao(tipo=app.tipo, alvo=app.alvo, opcoes=app.opcoes or {}) if app else None,
    )


@router.post("/me/heartbeat", response_model=KioskHeartbeatRead)
def me_heartbeat(payload: KioskHeartbeat, q: Quiosque = Depends(get_current_kiosk), db: Session = Depends(get_db)):
    q.ultimo_contato = utcnow()
    for campo, valor in payload.model_dump(exclude_none=True).items():
        setattr(q, campo, valor)
    db.commit()
    return KioskHeartbeatRead(config_version=q.config_version)


@router.get("/me/mosaico", response_model=KioskMosaico)
async def me_mosaico(q: Quiosque = Depends(get_current_kiosk)):
    """Grade de câmeras do visualizador nativo (kiosk-mosaic). As URLs RTSP (com o
    usuário e a senha do DVR) são pedidas ao DVRweb na hora, com cache de segundos,
    e só saem para o quiosque cuja carga atual é o próprio visualizador de mosaico:
    o PC não guarda senha nenhuma, recebe a URL só para abrir a câmera."""
    app = q.aplicacao
    if app is None or not app.ativo or not (app.opcoes or {}).get("mosaico"):
        raise HTTPException(status_code=409, detail="A carga deste quiosque não é o mosaico de câmeras")
    if q.dvrweb2_mosaico_id and dvrweb2.ligado():
        return await _mosaico_dvrweb2(q)
    qualidade = q.mosaico_qualidade if q.mosaico_qualidade in ("main", "sub") else "sub"

    async def tile(t) -> KioskMosaicoTile:
        base = {"posicao": t.posicao, "canal": t.canal, "dvr_nome": dvrweb.catalogo.nome(t.dvr_id)}
        if not dvrweb.catalogo.existe(t.dvr_id):
            return KioskMosaicoTile(**base, erro="DVR fora do catálogo do DVRweb")
        try:
            data = await dvrweb.rtsp_cacheado(t.dvr_id, t.canal, qualidade)
        except dvrweb.DvrwebError as exc:   # mensagens do cliente nunca trazem a URL
            return KioskMosaicoTile(**base, erro=str(exc))
        return KioskMosaicoTile(**base | {"dvr_nome": data.get("dvr_nome") or base["dvr_nome"]}, rtsp=data["url"])

    layout = q.mosaico_layout if q.mosaico_layout in MOSAICO_LAYOUTS else "2x2"
    lado = MOSAICO_LAYOUTS[layout]
    tiles = [t for t in q.tiles if t.posicao < lado * lado]
    return KioskMosaico(
        layout=layout,
        qualidade=qualidade,
        config_version=q.config_version,
        tiles=list(await asyncio.gather(*(tile(t) for t in tiles))),
    )


async def _mosaico_dvrweb2(q: Quiosque) -> KioskMosaico:
    """Mosaico definido no DVRweb v2. As URLs já vêm com o usuário SÓ DE VISUALIZAÇÃO do
    DVR (quando cadastrado lá); como no mosaico próprio, nada disso é gravado ou logado."""
    try:
        m = await dvrweb2.mosaico(q.dvrweb2_mosaico_id)
    except dvrweb2.Dvrweb2Error as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    tiles = [KioskMosaicoTile(posicao=t["posicao"], dvr_nome=t["dvr_nome"], canal=t["canal"], rtsp=t.get("rtsp"),
                              erro=t.get("erro"), camera_id=t["camera_id"], camera_nome=t.get("camera_nome"))
             for t in m["tiles"]]
    return KioskMosaico(layout=m["grade"], qualidade=m["qualidade"],
                        config_version=q.config_version * 1000 + int(m["versao"]), tiles=tiles)


@router.post("/me/stream-evento", status_code=202)
async def me_stream_evento(ev: KioskStreamEvento, q: Quiosque = Depends(get_current_kiosk)):
    """O player avisa que uma câmera do mosaico caiu/voltou; repassa ao DVRweb v2."""
    if not (q.dvrweb2_mosaico_id and dvrweb2.ligado()):
        return {"ok": False, "motivo": "quiosque sem mosaico do DVRweb v2"}
    try:
        await dvrweb2.enviar_evento(f"quiosque:{q.id} {q.nome}", ev.camera_id, ev.evento, ev.detalhe)
    except dvrweb2.Dvrweb2Error as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"ok": True}
