"""MediaWeb: arquivos enviados (Midia), a playlist de cada TV (TvMidiaItem) e as
versões finais prontas para a tela de cada TV (Rendition).

Os arquivos ficam em MEDIAWEB_DIR com o nome = sha256 do conteúdo:
  originais/<sha>.<ext>   o que foi enviado (nunca muda)
  thumbs/<sha>.jpg        miniatura para o painel
  <sha>.<jpg|png|mp4>     renditions (o que a TV baixa)
"""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship

from app.db.base_class import Base


class Midia(Base):
    __tablename__ = "midias"

    id = Column(Integer, primary_key=True, index=True)
    sha256 = Column(String(64), nullable=False, unique=True, index=True)
    nome_original = Column(String(255), nullable=False)
    tipo = Column(String(10), nullable=False)          # imagem | video
    ext = Column(String(5), nullable=False)            # extensão do original (jpg, png, webp, mp4, mov)
    tamanho_bytes = Column(BigInteger, nullable=False)
    largura = Column(Integer, nullable=True)
    altura = Column(Integer, nullable=True)
    duracao_s = Column(Float, nullable=True)           # vídeos
    tem_audio = Column(Boolean, nullable=False, default=False)
    tem_alfa = Column(Boolean, nullable=False, default=False)   # imagem com transparência (sai em PNG)
    enviado_por = Column(String(60), nullable=True)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())


class TvMidiaItem(Base):
    """Um item da playlist de uma TV, na ordem de reprodução."""

    __tablename__ = "tv_midia_itens"

    id = Column(Integer, primary_key=True, index=True)
    tv_id = Column(Integer, ForeignKey("tvs.id", ondelete="CASCADE"), nullable=False, index=True)
    midia_id = Column(Integer, ForeignKey("midias.id", ondelete="CASCADE"), nullable=False)
    ordem = Column(Integer, nullable=False)
    duracao_s = Column(Integer, nullable=False, default=10)     # imagens (vídeo toca até o fim)
    formato = Column(String(20), nullable=True)                 # ajustar | preencher | None = padrão da TV
    com_audio = Column(Boolean, nullable=False, default=False)  # vídeos: silenciado gera a versão sem trilha

    tv = relationship("Tv", back_populates="midia_itens")
    midia = relationship("Midia")


class Rendition(Base):
    """Versão final de uma mídia para uma tela: (mídia, largura x altura da tela,
    orientação, formato, áudio). Gerada uma vez pela fila e reaproveitada por
    qualquer TV com a mesma combinação."""

    __tablename__ = "renditions"
    __table_args__ = (UniqueConstraint("midia_id", "chave", name="uq_rendition_midia_chave"),)

    id = Column(Integer, primary_key=True, index=True)
    midia_id = Column(Integer, ForeignKey("midias.id", ondelete="CASCADE"), nullable=False, index=True)
    chave = Column(String(80), nullable=False)          # "1920x1080|vertical|ajustar|mudo"
    status = Column(String(15), nullable=False, default="pendente", index=True)   # pendente | processando | pronta | erro
    progresso = Column(Integer, nullable=False, default=0)
    erro = Column(Text, nullable=True)
    sha256 = Column(String(64), nullable=True)
    ext = Column(String(5), nullable=True)
    tamanho_bytes = Column(BigInteger, nullable=True)
    segundos_conversao = Column(Float, nullable=True)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    atualizado_em = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    midia = relationship("Midia")
