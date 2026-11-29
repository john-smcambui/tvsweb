from sqlalchemy import Column, DateTime, ForeignKey, Integer, String

from app.core.security import EncryptedText
from app.db.base_class import Base


class TvPareamento(Base):
    """Pedido de pareamento aberto por uma TV (`POST /app/pair/start`).

    A TV mostra `codigo` na tela e consulta `GET /app/pair/status` com o
    `pair_id`. Quando alguém digita o código na aba "TVs" (`POST
    /tvs/claim`), a TV é criada, `tv_id` é preenchido e o token puro fica
    em `token_temporario` só até a primeira leitura do status — depois é
    apagado. Pedidos vencidos (`expira_em`) são removidos no startup e por
    uma tarefa em background da própria API (ver `app.services.tvs.purge_expired_pairings`).
    """

    __tablename__ = "tv_pareamentos"

    id = Column(Integer, primary_key=True, index=True)
    codigo = Column(String(6), nullable=False, index=True)
    pair_id = Column(String(36), nullable=False, unique=True, index=True)
    device_id = Column(String(120), nullable=True)
    modelo = Column(String(120), nullable=True)
    serial = Column(String(120), nullable=True)
    expira_em = Column(DateTime(timezone=True), nullable=False)
    tv_id = Column(Integer, ForeignKey("tvs.id", ondelete="CASCADE"), nullable=True)
    token_temporario = Column(EncryptedText, nullable=True)  # Fernet: nem um dump do banco mostra o token
