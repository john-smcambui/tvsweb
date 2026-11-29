"""Testes do TV'sWEB com SQLite em memória no lugar do Postgres.

Rodar dentro da imagem (ver docs/DESENVOLVEDOR.md). Nenhum segredo fixo: a
chave Fernet e os tokens são gerados na hora, só para o teste. O TestClient é
usado sem `with`, então o lifespan (migrações no Postgres, catálogo do DVRweb)
não roda: as tabelas vêm de create_all no SQLite e o catálogo é preenchido
pela fixture `catalogo_fake`.
"""
import os
import secrets

from cryptography.fernet import Fernet

os.environ.update({
    "POSTGRES_HOST": "nao-usado-nos-testes",
    "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
    "TVSWEB_SECRET_KEY": Fernet.generate_key().decode(),
    "DVRWEB_INTERNAL_URL": "http://dvrweb-falso:8000",
    "DVRWEB_INTERNAL_TOKEN": secrets.token_urlsafe(32),
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db.base import Base  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.dvrweb import catalogo  # noqa: E402


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSession()
    yield session, TestingSession
    session.close()
    engine.dispose()


@pytest.fixture(autouse=True)
def catalogo_fake(monkeypatch):
    """Catálogo de DVRs como se tivesse vindo do DVRweb (sem rede)."""
    monkeypatch.setattr(catalogo, "dvrs", {})
    monkeypatch.setattr(catalogo, "erro", "")
    return catalogo


@pytest.fixture()
def client(db_session):
    _, TestingSession = db_session

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()
