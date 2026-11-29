"""Endpoints chamados pelo app Roku (não pelo navegador).

Pareamento sem autenticação (a TV ainda não tem token); o resto exige o
token fixo no cabeçalho X-TV-Token. O mesmo router atende em `/api/v1/app`
(caminho do TV'sWEB) e em `/api/v1/tv` (caminho antigo do DVRweb, para TVs
com o app antigo durante a transição). Ver docs/OPERACAO.md.
"""
import re
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.midia import Rendition
from app.models.tv import Tv, TvModo, TvPerfilLatencia
from app.models.tv_pareamento import TvPareamento
from app.schemas.tv import (
    TvConfig,
    TvConfigMosaico,
    TvConfigTile,
    TvHeartbeat,
    TvHeartbeatRead,
    TvPairStart,
    TvPairStartRead,
    TvPairStatus,
    TvStream,
)
from app.services import midia as mw
from app.services.dvrweb import catalogo
from app.services.tvs import PAIRING_TTL, as_utc, generate_code, hash_token, streamer_request, utcnow

router = APIRouter(tags=["App da TV (Roku)"])
LEGACY_PREFIX = "/tv"  # rotas antigas do DVRweb: a URL do vídeo segue o mesmo caminho


def get_current_tv(x_tv_token: Optional[str] = Header(default=None), db: Session = Depends(get_db)) -> Tv:
    tv = db.query(Tv).filter(Tv.token_hash == hash_token(x_tv_token)).first() if x_tv_token else None
    if not tv or not tv.ativo:
        raise HTTPException(status_code=401, detail="Token de TV inválido ou TV desativada")
    return tv


@router.post("/pair/start", response_model=TvPairStartRead, status_code=201)
def pair_start(payload: TvPairStart, db: Session = Depends(get_db)):
    now = utcnow()
    # o código só precisa ser único entre os pedidos ainda pendentes
    for _ in range(10):
        codigo = generate_code()
        taken = (
            db.query(TvPareamento.id)
            .filter(TvPareamento.codigo == codigo, TvPareamento.tv_id.is_(None), TvPareamento.expira_em > now)
            .first()
        )
        if not taken:
            break
    else:
        raise HTTPException(status_code=503, detail="Não foi possível gerar um código de pareamento, tente de novo")

    pareamento = TvPareamento(
        codigo=codigo,
        pair_id=str(uuid.uuid4()),
        device_id=payload.device_id,
        modelo=payload.modelo,
        serial=payload.serial,
        expira_em=now + PAIRING_TTL,
    )
    db.add(pareamento)
    db.commit()
    return TvPairStartRead(pair_id=pareamento.pair_id, codigo=codigo, expira_em=pareamento.expira_em)


@router.get("/pair/status", response_model=TvPairStatus)
def pair_status(pair_id: str, db: Session = Depends(get_db)):
    pareamento = db.query(TvPareamento).filter(TvPareamento.pair_id == pair_id).first()
    if not pareamento:
        # já removido pela limpeza de vencidos
        return TvPairStatus(status="expirado")
    if pareamento.tv_id is not None:
        token = pareamento.token_temporario
        if token:
            # entregue uma única vez
            pareamento.token_temporario = None
            db.commit()
        return TvPairStatus(status="pareado", token=token)
    if as_utc(pareamento.expira_em) <= utcnow():
        return TvPairStatus(status="expirado")
    return TvPairStatus(status="aguardando")


def _itens_mediaweb(db: Session, tv: Tv, prefix: str) -> tuple[list[dict], bool]:
    """Itens prontos da playlist, na ordem. Item com erro de conversão fica de fora
    (o erro aparece no painel); `pronta` é falso enquanto algum ainda converte."""
    situacao = mw.situacao_playlist(db, tv)
    itens = []
    for item in tv.midia_itens:
        r = mw.rendition_do_item(db, tv, item)
        if r is None or r.status != "pronta":
            continue
        m = item.midia
        alvo = mw.alvo_do_item(tv, item, m)
        itens.append({
            "id": item.id, "tipo": m.tipo, "url": f"{prefix}/api/v1/app/midia/{r.sha256}.{r.ext}", "sha256": r.sha256,
            "duracao_s": item.duracao_s if m.tipo == "imagem" else m.duracao_s,
            "formato": alvo.formato, "com_audio": alvo.com_audio,
        })
    return itens, situacao["pronta"]


@router.get("/me/config", response_model=TvConfig)
def me_config(request: Request, tv: Tv = Depends(get_current_tv), db: Session = Depends(get_db)):
    itens, pronta = [], True
    if tv.modo == TvModo.MEDIAWEB.value:
        # rotas antigas (/dvr) não servem mídia: o app antigo nem tem o player
        prefix = request.headers.get("x-forwarded-prefix", "")
        itens, pronta = _itens_mediaweb(db, tv, "" if prefix == "/dvr" else prefix)
    return TvConfig(
        playlist_version=tv.playlist_version, orientacao=tv.orientacao, pronta=pronta, itens=itens,
        tv_id=tv.id,
        nome=tv.nome,
        loja=tv.loja,
        modo=tv.modo,
        qualidade_mosaico=tv.qualidade_mosaico,
        perfil_latencia=tv.perfil_latencia,
        config_version=tv.config_version,
        mosaico=TvConfigMosaico(
            tiles=[
                TvConfigTile(posicao=t.posicao, dvr_id=t.dvr_id, canal=t.canal, dvr_nome=catalogo.nome(t.dvr_id))
                for t in tv.tiles
            ]
        ),
    )


@router.post("/me/heartbeat", response_model=TvHeartbeatRead)
def me_heartbeat(payload: TvHeartbeat, tv: Tv = Depends(get_current_tv), db: Session = Depends(get_db)):
    tv.ultimo_contato = utcnow()
    if payload.ip_local is not None:
        tv.ip_local = payload.ip_local
    if payload.app_version is not None:
        tv.app_version = payload.app_version
    if payload.estado is not None:
        tv.estado = payload.estado
    if payload.playlist_version is not None:
        tv.playlist_confirmada = payload.playlist_version
    if payload.tocando_agora is not None or tv.modo != TvModo.MEDIAWEB.value:
        tv.tocando_agora = payload.tocando_agora
    if payload.resolucao is not None and payload.resolucao != tv.resolucao:
        tv.resolucao = payload.resolucao
        mw.garantir_renditions(db, tv)   # tela de outro tamanho: converte para ela
    db.commit()
    return TvHeartbeatRead(config_version=tv.config_version, playlist_version=tv.playlist_version)


@router.get("/me/stream", response_model=TvStream)
async def me_stream(request: Request, perfil: Optional[TvPerfilLatencia] = None, tv: Tv = Depends(get_current_tv)):
    """Inicia ou reaproveita a sessão de mosaico da TV no tv-streamer. 409 =
    nada para tocar (modo propaganda ou mosaico vazio); 503 = streamer fora do
    ar ou no limite de sessões: a TV tenta de novo depois.

    `perfil` sobrepõe o da TV só neste pedido: o app manda `?perfil=normal`
    quando desiste do "baixa" por excesso de rebuffer (fallback)."""
    if tv.modo != TvModo.MOSAICO.value:
        raise HTTPException(status_code=409, detail="A TV está em modo MediaWeb")
    tiles = [{"posicao": t.posicao, "dvr_id": t.dvr_id, "canal": t.canal} for t in tv.tiles]
    if not tiles:
        raise HTTPException(status_code=409, detail="Nenhuma câmera configurada no mosaico desta TV")
    perfil_pedido = perfil.value if perfil else tv.perfil_latencia
    data = await streamer_request(
        "POST",
        "/internal/sessions",
        {"tv_id": tv.id, "qualidade": tv.qualidade_mosaico, "perfil": perfil_pedido, "tiles": tiles},
    )
    # atrás do gateway: /tv (TV'sWEB) ou /dvr (rotas antigas), vindo do X-Forwarded-Prefix
    prefix = request.headers.get("x-forwarded-prefix", "")
    base = "/api/v1/tv" if request.url.path.startswith(f"/api/v1{LEGACY_PREFIX}/") else "/api/v1/app"
    return TvStream(sid=data["sid"], url=f"{prefix}{base}/hls/{data['sid']}/index.m3u8",
                    qualidade_efetiva=data["qualidade_efetiva"], perfil_efetivo=data.get("perfil", perfil_pedido))


# ----------------------------------------------------------------- arquivos da MediaWeb

MIDIA_RE = re.compile(r"^([a-f0-9]{64})\.(jpg|png|mp4)$")
MIDIA_TIPO = {"jpg": "image/jpeg", "png": "image/png", "mp4": "video/mp4"}
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
CHUNK = 256 * 1024


@router.api_route("/midia/{nome}", methods=["GET", "HEAD"])
def midia_arquivo(nome: str, request: Request, db: Session = Depends(get_db)):
    """Arquivo final (rendition) pelo sha256 do conteúdo: sem login (o nome é
    imprevisível e não há listagem), só as renditions prontas, cache longo (o
    conteúdo de um hash nunca muda) e Range para o player de vídeo da Roku."""
    m = MIDIA_RE.fullmatch(nome)
    if not m:
        raise HTTPException(status_code=404)
    sha, ext = m.groups()
    pronta = db.query(Rendition.id).filter(Rendition.sha256 == sha, Rendition.ext == ext, Rendition.status == "pronta").first()
    path = mw.rendition_path(sha, ext)
    if not pronta or not path.is_file():
        raise HTTPException(status_code=404)
    tamanho = path.stat().st_size
    headers = {"Cache-Control": "public, max-age=31536000, immutable", "Accept-Ranges": "bytes", "ETag": f'"{sha}"'}
    inicio, fim, status = 0, tamanho - 1, 200
    pedido = request.headers.get("range")
    if pedido:
        r = RANGE_RE.fullmatch(pedido.strip())
        if not r or (not r.group(1) and not r.group(2)):
            return Response(status_code=416, headers={"Content-Range": f"bytes */{tamanho}"})
        if r.group(1):
            inicio = int(r.group(1))
            fim = min(int(r.group(2)), tamanho - 1) if r.group(2) else tamanho - 1
        else:   # "bytes=-N": os últimos N bytes
            inicio = max(0, tamanho - int(r.group(2)))
        if inicio > fim or inicio >= tamanho:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{tamanho}"})
        status = 206
        headers["Content-Range"] = f"bytes {inicio}-{fim}/{tamanho}"
    headers["Content-Length"] = str(fim - inicio + 1)
    if request.method == "HEAD":
        return Response(status_code=status, headers=headers, media_type=MIDIA_TIPO[ext])

    def ler():
        with path.open("rb") as f:
            f.seek(inicio)
            falta = fim - inicio + 1
            while falta > 0:
                bloco = f.read(min(CHUNK, falta))
                if not bloco:
                    return
                falta -= len(bloco)
                yield bloco

    return StreamingResponse(ler(), status_code=status, headers=headers, media_type=MIDIA_TIPO[ext])
