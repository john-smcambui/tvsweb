from sqlalchemy import Column, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import relationship

from app.db.base_class import Base


class TvMosaicoTile(Base):
    """Uma posição (0-3) do mosaico 2x2 de uma TV. `dvr_id` é o id do DVR no
    DVRweb (catálogo pela API interna): sem FK, porque os DVRs moram em outro
    banco. DVR que sumiu do catálogo aparece como "DVR #id" e o streamer o trata
    como câmera indisponível."""

    __tablename__ = "tv_mosaico_tiles"
    __table_args__ = (UniqueConstraint("tv_id", "posicao", name="uq_tv_mosaico_tile_tv_posicao"),)

    id = Column(Integer, primary_key=True, index=True)
    tv_id = Column(Integer, ForeignKey("tvs.id", ondelete="CASCADE"), nullable=False)
    posicao = Column(Integer, nullable=False)
    dvr_id = Column(Integer, nullable=False)
    canal = Column(Integer, nullable=False)

    tv = relationship("Tv", back_populates="tiles")
