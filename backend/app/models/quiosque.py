"""Quiosques: PCs em modo quiosque (aba "Quiosques"), no mesmo padrão das TVs Roku.

O agente do PC se pareia como a TV (código de 6 caracteres digitado no painel),
recebe um token fixo uma única vez e passa a perguntar `GET /kiosk/me/config`
qual Aplicação deve manter aberta. Aqui fica só o sha256 do token.
"""
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship

from app.core.security import EncryptedText
from app.db.base_class import Base
from app.models.loja import LojaCodigo


class Aplicacao(Base):
    """Catálogo do que um quiosque pode abrir. `tipo` "web": `alvo` é a URL (o
    agente abre o navegador em modo quiosque); "nativo": `alvo` é o comando ou
    pacote. `opcoes` é livre (ex.: {"flags": [...], "args": [...]})."""

    __tablename__ = "aplicacoes"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String(120), nullable=False)
    tipo = Column(String(10), nullable=False)
    alvo = Column(String(1000), nullable=False)
    opcoes = Column(JSON, nullable=False, default=dict)
    icone = Column(String(500), nullable=True)
    ativo = Column(Boolean, nullable=False, default=True)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    atualizado_em = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Quiosque(Base):
    """PC pareado. `token_hash` nulo = token revogado (o agente volta a parear).
    `config_version` sobe a cada mudança que o agente precisa aplicar (carga,
    nome, a Aplicação atribuída foi editada...) e volta no heartbeat."""

    __tablename__ = "quiosques"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String(120), nullable=False)
    loja = Column(String(10), nullable=False, server_default=LojaCodigo.MATRIZ.value)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    config_version = Column(Integer, nullable=False, default=1)
    aplicacao_id = Column(Integer, ForeignKey("aplicacoes.id"), nullable=True)  # nulo = sem carga
    # mosaico de câmeras ao vivo (visualizador nativo kiosk-mosaic): grade e stream pedidos
    mosaico_layout = Column(String(5), nullable=False, default="2x2", server_default="2x2")
    mosaico_qualidade = Column(String(10), nullable=False, default="sub", server_default="sub")
    # mosaico do DVRweb v2 (tela de inibição): quando preenchido, substitui a grade acima
    dvrweb2_mosaico_id = Column(Integer, nullable=True)
    ip_local = Column(String(45), nullable=True)
    hostname = Column(String(120), nullable=True)
    versao_agente = Column(String(40), nullable=True)
    so_versao = Column(String(120), nullable=True)
    hw_resumo = Column(Text, nullable=True)        # CPU/RAM, como o agente reportou
    app_rodando = Column(Text, nullable=True)      # o que o agente diz ter na tela
    estado = Column(String(80), nullable=True)     # "ok", "erro: ..." etc., do heartbeat
    ultimo_contato = Column(DateTime(timezone=True), nullable=True)
    ativo = Column(Boolean, nullable=False, default=True)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    atualizado_em = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    aplicacao = relationship("Aplicacao")
    tiles = relationship(
        "QuiosqueMosaicoTile",
        back_populates="quiosque",
        cascade="all, delete-orphan",
        order_by="QuiosqueMosaicoTile.posicao",
    )


MOSAICO_LAYOUTS = {"1x1": 1, "2x2": 2, "3x3": 3}   # layout -> lado da grade


class QuiosqueMosaicoTile(Base):
    """Uma posição (0 a lado²-1, da esquerda para a direita, de cima para baixo) do
    mosaico de um quiosque. Como em `TvMosaicoTile`, `dvr_id` é o id no DVRweb (sem FK)."""

    __tablename__ = "quiosque_mosaico_tiles"
    __table_args__ = (UniqueConstraint("quiosque_id", "posicao", name="uq_quiosque_mosaico_tile_posicao"),)

    id = Column(Integer, primary_key=True, index=True)
    quiosque_id = Column(Integer, ForeignKey("quiosques.id", ondelete="CASCADE"), nullable=False)
    posicao = Column(Integer, nullable=False)
    dvr_id = Column(Integer, nullable=False)
    canal = Column(Integer, nullable=False)

    quiosque = relationship("Quiosque", back_populates="tiles")


class QuiosquePareamento(Base):
    """Pedido de pareamento aberto pelo agente (igual a `TvPareamento`): o token
    puro fica criptografado em `token_temporario` só até a 1ª leitura do status."""

    __tablename__ = "quiosque_pareamentos"

    id = Column(Integer, primary_key=True, index=True)
    codigo = Column(String(6), nullable=False, index=True)
    pair_id = Column(String(36), nullable=False, unique=True, index=True)
    device_id = Column(String(120), nullable=True)
    hostname = Column(String(120), nullable=True)
    so_versao = Column(String(120), nullable=True)
    hw_resumo = Column(Text, nullable=True)
    expira_em = Column(DateTime(timezone=True), nullable=False)
    quiosque_id = Column(Integer, ForeignKey("quiosques.id", ondelete="CASCADE"), nullable=True)
    token_temporario = Column(EncryptedText, nullable=True)
