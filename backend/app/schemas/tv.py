from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.loja import LojaCodigo
from app.models.tv import MODO_LEGADO, TvModo, TvPerfilLatencia, TvQualidade

# --- app da TV (/app) --------------------------------------------------------


class TvPairStart(BaseModel):
    device_id: str = Field(max_length=120)
    modelo: Optional[str] = Field(default=None, max_length=120)
    serial: Optional[str] = Field(default=None, max_length=120)


class TvPairStartRead(BaseModel):
    pair_id: str
    codigo: str
    expira_em: datetime


class TvPairStatus(BaseModel):
    status: Literal["aguardando", "pareado", "expirado"]
    token: Optional[str] = None


class TvHeartbeat(BaseModel):
    ip_local: Optional[str] = Field(default=None, max_length=45)
    app_version: Optional[str] = Field(default=None, max_length=40)
    # ex.: "mosaico:playing"; "fallback_latencia" = o app desistiu do perfil baixa
    estado: Optional[str] = Field(default=None, max_length=40)
    # MediaWeb: a playlist que a TV tem na tela, o item tocando e a resolução da tela
    playlist_version: Optional[int] = None
    tocando_agora: Optional[int] = None
    resolucao: Optional[str] = Field(default=None, pattern=r"^\d{3,4}x\d{3,4}$")


class TvHeartbeatRead(BaseModel):
    config_version: int
    playlist_version: int = 0


class TvStream(BaseModel):
    sid: str
    url: str  # playlist HLS, relativo ao servidor (o token da TV nunca vai nela)
    qualidade_efetiva: str
    perfil_efetivo: str


class TvConfigTile(BaseModel):
    posicao: int
    dvr_id: int
    canal: int
    dvr_nome: str


class TvConfigMosaico(BaseModel):
    layout: Literal["2x2"] = "2x2"
    tiles: list[TvConfigTile]


class TvConfig(BaseModel):
    tv_id: int
    nome: str
    loja: str
    modo: str
    qualidade_mosaico: str
    perfil_latencia: str
    config_version: int
    mosaico: TvConfigMosaico
    propaganda: None = None
    # MediaWeb (itens vazios fora desse modo). `pronta` falso = ainda convertendo:
    # a TV continua com a playlist que tem e pergunta de novo no próximo heartbeat.
    playlist_version: int = 0
    orientacao: str = "horizontal"
    pronta: bool = True
    itens: list[dict] = []


# --- administração (/tvs) ----------------------------------------------------


class TvClaim(BaseModel):
    codigo: str = Field(min_length=6, max_length=6)
    # nome e loja: obrigatórios ao criar; ignorados no re-pareamento (tv_id)
    nome: Optional[str] = Field(default=None, max_length=120)
    loja: Optional[LojaCodigo] = None
    tv_id: Optional[int] = None


class TvUpdate(BaseModel):
    nome: Optional[str] = Field(default=None, min_length=1, max_length=120)
    loja: Optional[LojaCodigo] = None
    modo: Optional[TvModo] = None

    @field_validator("modo", mode="before")
    @classmethod
    def _modo_legado(cls, v):
        return MODO_LEGADO.get(v, v)
    qualidade_mosaico: Optional[TvQualidade] = None
    perfil_latencia: Optional[TvPerfilLatencia] = None
    ativo: Optional[bool] = None


class TvMosaicoTileIn(BaseModel):
    posicao: int = Field(ge=0, le=3)
    dvr_id: int
    canal: int = Field(ge=1)


class TvMosaicoUpdate(BaseModel):
    tiles: list[TvMosaicoTileIn] = Field(max_length=4)


class TvMosaicoTileRead(TvMosaicoTileIn):
    model_config = ConfigDict(from_attributes=True)


class TvRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nome: str
    loja: str
    modo: str
    qualidade_mosaico: str
    perfil_latencia: str
    config_version: int
    ip_local: Optional[str]
    modelo: Optional[str]
    serial: Optional[str]
    app_version: Optional[str]
    estado: Optional[str] = None
    ultimo_contato: Optional[datetime]
    ativo: bool
    online: bool = False
    token_ativo: bool = False  # False depois de "Revogar": a TV está na tela de pareamento
    fallback_latencia: bool = False  # online e tocando o perfil normal por excesso de rebuffer
    criado_em: Optional[datetime]
    atualizado_em: Optional[datetime]
    tiles: list[TvMosaicoTileRead] = []
