import enum

from sqlalchemy import Boolean, Column, DateTime, Integer, String, func
from sqlalchemy.orm import relationship

from app.db.base_class import Base
from app.models.loja import LojaCodigo


class TvModo(str, enum.Enum):
    MOSAICO = "mosaico"  # 4 câmeras dos DVRs (TvMosaicoTile)
    MEDIAWEB = "mediaweb"  # carrossel de imagens e vídeos (TvMidiaItem)


# nome antigo do modo MediaWeb: aceito na entrada e trocado no banco (migrate.py)
MODO_LEGADO = {"propaganda": TvModo.MEDIAWEB.value}


class TvOrientacao(str, enum.Enum):
    """Como a TV está montada. O servidor já entrega a mídia girada (a Roku não gira vídeo)."""

    HORIZONTAL = "horizontal"
    HORIZONTAL_INVERTIDA = "horizontal_invertida"  # 180°
    VERTICAL = "vertical"  # TV girada 90° no sentido horário
    VERTICAL_INVERTIDA = "vertical_invertida"  # TV girada 90° no sentido anti-horário (270°)


class TvFormato(str, enum.Enum):
    AJUSTAR = "ajustar"  # mostra inteiro; a sobra vira fundo desfocado da própria mídia
    PREENCHER = "preencher"  # ocupa a tela toda cortando as bordas


class TvQualidade(str, enum.Enum):
    MAIN = "main"
    SUB = "sub"


class TvPerfilLatencia(str, enum.Enum):
    """Quanto o mosaico fica atrás do ao vivo (ver PERFIS no tv-streamer)."""

    NORMAL = "normal"  # segmentos de 1 s: mais folga contra rede ruim
    BAIXA = "baixa"  # segmentos de 0,5 s: ~1 s a menos de atraso


# estado mandado pelo app no heartbeat quando desistiu do perfil "baixa"
# (rebuffer demais) e passou a pedir o "normal" até a próxima configuração
ESTADO_FALLBACK_LATENCIA = "fallback_latencia"


class Tv(Base):
    """TV Roku pareada com a plataforma (aba "TVs").

    O app da TV se autentica com um token fixo entregue uma única vez no
    pareamento (ver `TvPareamento`); aqui fica só o sha256 dele — o token
    puro nunca é guardado. `token_hash` nulo = token revogado: a TV volta
    para a tela de pareamento.

    `config_version` sobe a cada alteração de configuração (nome, loja,
    modo, mosaico...) e volta no heartbeat, para o app saber quando
    recarregar `GET /tv/me/config`.
    """

    __tablename__ = "tvs"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String(120), nullable=False)
    loja = Column(String(10), nullable=False, server_default=LojaCodigo.MATRIZ.value)
    modo = Column(String(20), nullable=False, default=TvModo.MOSAICO.value)
    qualidade_mosaico = Column(String(10), nullable=False, default=TvQualidade.MAIN.value)
    perfil_latencia = Column(String(20), nullable=False, default=TvPerfilLatencia.BAIXA.value,
                             server_default=TvPerfilLatencia.BAIXA.value)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    config_version = Column(Integer, nullable=False, default=1)
    ip_local = Column(String(45), nullable=True)
    modelo = Column(String(120), nullable=True)
    serial = Column(String(120), nullable=True)
    app_version = Column(String(40), nullable=True)
    estado = Column(String(40), nullable=True)  # último "estado" do heartbeat
    # MediaWeb
    orientacao = Column(String(30), nullable=False, default=TvOrientacao.HORIZONTAL.value,
                        server_default=TvOrientacao.HORIZONTAL.value)
    formato_padrao = Column(String(20), nullable=False, default=TvFormato.AJUSTAR.value,
                            server_default=TvFormato.AJUSTAR.value)
    playlist_version = Column(Integer, nullable=False, default=0, server_default="0")
    playlist_confirmada = Column(Integer, nullable=True)  # a que a TV disse ter no heartbeat
    tocando_agora = Column(Integer, nullable=True)        # id do TvMidiaItem na tela
    resolucao = Column(String(20), nullable=True)         # "1920x1080", informado pela TV
    ultimo_contato = Column(DateTime(timezone=True), nullable=True)
    ativo = Column(Boolean, nullable=False, default=True)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    atualizado_em = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    midia_itens = relationship(
        "TvMidiaItem",
        back_populates="tv",
        cascade="all, delete-orphan",
        order_by="TvMidiaItem.ordem",
    )
    tiles = relationship(
        "TvMosaicoTile",
        back_populates="tv",
        cascade="all, delete-orphan",
        order_by="TvMosaicoTile.posicao",
    )
