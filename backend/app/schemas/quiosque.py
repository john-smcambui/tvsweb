from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.loja import LojaCodigo

# --- agente do quiosque (/kiosk) --------------------------------------------


class KioskPairStart(BaseModel):
    device_id: str = Field(max_length=120)
    hostname: Optional[str] = Field(default=None, max_length=120)
    so_versao: Optional[str] = Field(default=None, max_length=120)
    hw_resumo: Optional[str] = Field(default=None, max_length=500)


class KioskPairStartRead(BaseModel):
    pair_id: str
    codigo: str
    expira_em: datetime


class KioskPairStatus(BaseModel):
    status: Literal["aguardando", "pareado", "expirado"]
    token: Optional[str] = None


class KioskConfigAplicacao(BaseModel):
    tipo: str
    alvo: str
    opcoes: dict[str, Any]


class KioskConfig(BaseModel):
    quiosque_id: int
    nome: str
    config_version: int
    aplicacao: Optional[KioskConfigAplicacao]


class KioskMosaicoTile(BaseModel):
    posicao: int
    dvr_nome: str
    canal: int
    rtsp: Optional[str] = None    # nulo = câmera indisponível agora (DVR fora do catálogo/do ar)
    erro: Optional[str] = None
    camera_id: Optional[int] = None    # só no mosaico do DVRweb v2: o player usa para avisar quedas
    camera_nome: Optional[str] = None


class KioskStreamEvento(BaseModel):
    camera_id: int
    evento: Literal["no_ar", "caiu", "reconectou", "erro_autenticacao", "imagem_congelada"]
    detalhe: Optional[str] = None


class QuiosqueMosaicoDvrweb2(BaseModel):
    mosaico_id: Optional[int] = None    # nulo = volta para a grade própria do TV'sWEB


class KioskMosaico(BaseModel):
    layout: Literal["1x1", "2x2", "3x3"]
    qualidade: Literal["main", "sub"]
    config_version: int
    tiles: list[KioskMosaicoTile]


class KioskHeartbeat(BaseModel):
    ip_local: Optional[str] = Field(default=None, max_length=45)
    versao_agente: Optional[str] = Field(default=None, max_length=40)
    app_rodando: Optional[str] = Field(default=None, max_length=500)
    estado: Optional[str] = Field(default=None, max_length=80)   # "ok" ou "erro: <motivo>"


class KioskHeartbeatRead(BaseModel):
    config_version: int


# --- catálogo de Aplicações (/quiosques/aplicacoes) --------------------------


class AplicacaoIn(BaseModel):
    nome: str = Field(min_length=1, max_length=120)
    tipo: Literal["web", "nativo"]
    alvo: str = Field(min_length=1, max_length=1000)
    opcoes: dict[str, Any] = {}
    icone: Optional[str] = Field(default=None, max_length=500)
    ativo: bool = True

    @model_validator(mode="after")
    def _alvo_web_e_url(self):
        self.nome, self.alvo = self.nome.strip(), self.alvo.strip()
        if self.tipo == "web" and not self.alvo.lower().startswith(("http://", "https://")):
            raise ValueError("Aplicação web: o alvo precisa ser uma URL http:// ou https://")
        return self


class AplicacaoRead(AplicacaoIn):
    model_config = ConfigDict(from_attributes=True)

    id: int
    em_uso: int = 0   # quantos quiosques estão com ela
    criado_em: Optional[datetime]
    atualizado_em: Optional[datetime]


# --- administração (/quiosques) ----------------------------------------------


class QuiosqueClaim(BaseModel):
    codigo: str = Field(min_length=6, max_length=6)
    # nome e loja: obrigatórios ao criar; ignorados no re-pareamento (quiosque_id)
    nome: Optional[str] = Field(default=None, max_length=120)
    loja: Optional[LojaCodigo] = None
    quiosque_id: Optional[int] = None


class QuiosqueUpdate(BaseModel):
    nome: Optional[str] = Field(default=None, min_length=1, max_length=120)
    loja: Optional[LojaCodigo] = None
    aplicacao_id: Optional[int] = None   # enviado como null = tirar a carga; ausente = não mexer
    ativo: Optional[bool] = None


class QuiosqueCarga(BaseModel):
    aplicacao_id: Optional[int]   # null = sem carga


class QuiosqueCargaLote(QuiosqueCarga):
    """Um dos dois: lista de quiosques ou todos os de uma loja."""

    quiosque_ids: Optional[list[int]] = Field(default=None, max_length=500)
    loja: Optional[LojaCodigo] = None

    @model_validator(mode="after")
    def _um_alvo(self):
        if (self.quiosque_ids is None) == (self.loja is None):
            raise ValueError("Informe quiosque_ids ou loja (um dos dois)")
        return self


class QuiosqueMosaicoTileIn(BaseModel):
    posicao: int = Field(ge=0, le=8)
    dvr_id: int = Field(ge=1)
    canal: int = Field(ge=1, le=999)


class QuiosqueMosaicoTileRead(QuiosqueMosaicoTileIn):
    model_config = ConfigDict(from_attributes=True)


class QuiosqueMosaicoUpdate(BaseModel):
    layout: Literal["1x1", "2x2", "3x3"]
    qualidade: Literal["main", "sub"]
    tiles: list[QuiosqueMosaicoTileIn] = Field(max_length=9)

    @model_validator(mode="after")
    def _cabe_na_grade(self):
        lado = int(self.layout[0])
        posicoes = [t.posicao for t in self.tiles]
        if len(set(posicoes)) != len(posicoes):
            raise ValueError("Posição repetida no mosaico")
        fora = sorted(p for p in posicoes if p >= lado * lado)
        if fora:
            raise ValueError(f"Posição fora da grade {self.layout}: {', '.join(map(str, fora))}")
        return self


class QuiosqueRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nome: str
    loja: str
    config_version: int
    aplicacao_id: Optional[int]
    aplicacao_nome: Optional[str] = None
    ip_local: Optional[str]
    hostname: Optional[str]
    versao_agente: Optional[str]
    so_versao: Optional[str]
    hw_resumo: Optional[str]
    app_rodando: Optional[str]
    estado: Optional[str]
    ultimo_contato: Optional[datetime]
    ativo: bool
    online: bool = False
    token_ativo: bool = False
    status: Literal["offline", "rodando", "erro", "sem_carga"] = "offline"
    mosaico_layout: str = "2x2"
    mosaico_qualidade: str = "sub"
    dvrweb2_mosaico_id: Optional[int] = None
    tiles: list[QuiosqueMosaicoTileRead] = []
    criado_em: Optional[datetime]
    atualizado_em: Optional[datetime]
