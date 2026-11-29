"""Migrações leves no startup, sem Alembic (mesmo padrão do DVRweb).

create_all cria o que falta; alterações de colunas entram aqui como
`ADD COLUMN IF NOT EXISTS`, seguras de rodar a cada subida. A trava do
Postgres impede duas subidas simultâneas (API + streamer, por exemplo) de
criarem a mesma tabela ao mesmo tempo.
"""
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.db.base import Base

# visualizador de câmeras do quiosque (kiosk-mosaic): entra sozinho no catálogo de Aplicações
MOSAICO_APP_NOME = "Mosaico de câmeras (ao vivo)"
MOSAICO_APP_ALVO = "/usr/local/bin/inovatech-mosaico"


def run_startup_migrations(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('tvsweb_startup_migrations'))"))
        Base.metadata.create_all(bind=conn)
        # MediaWeb (2026-11): colunas novas em tvs e o modo "propaganda" vira "mediaweb"
        for ddl in (
            "ADD COLUMN IF NOT EXISTS orientacao VARCHAR(30) NOT NULL DEFAULT 'horizontal'",
            "ADD COLUMN IF NOT EXISTS formato_padrao VARCHAR(20) NOT NULL DEFAULT 'ajustar'",
            "ADD COLUMN IF NOT EXISTS playlist_version INTEGER NOT NULL DEFAULT 0",
            "ADD COLUMN IF NOT EXISTS playlist_confirmada INTEGER",
            "ADD COLUMN IF NOT EXISTS tocando_agora INTEGER",
            "ADD COLUMN IF NOT EXISTS resolucao VARCHAR(20)",
        ):
            conn.execute(text(f"ALTER TABLE tvs {ddl}"))
        conn.execute(text("UPDATE tvs SET modo = 'mediaweb' WHERE modo = 'propaganda'"))
        # Mosaico dos quiosques (2026-11): grade/qualidade por quiosque + o visualizador no catálogo
        for ddl in (
            "ADD COLUMN IF NOT EXISTS mosaico_layout VARCHAR(5) NOT NULL DEFAULT '2x2'",
            "ADD COLUMN IF NOT EXISTS mosaico_qualidade VARCHAR(10) NOT NULL DEFAULT 'sub'",
            "ADD COLUMN IF NOT EXISTS dvrweb2_mosaico_id INTEGER",   # mosaico do DVRweb v2 (2026-11-28)
        ):
            conn.execute(text(f"ALTER TABLE quiosques {ddl}"))
        conn.execute(
            text(
                "INSERT INTO aplicacoes (nome, tipo, alvo, opcoes, ativo) "
                "SELECT :nome, 'nativo', :alvo, CAST(:opcoes AS JSON), true "
                "WHERE NOT EXISTS (SELECT 1 FROM aplicacoes WHERE alvo = :alvo)"
            ),
            {"nome": MOSAICO_APP_NOME, "alvo": MOSAICO_APP_ALVO, "opcoes": '{"mosaico": true, "recarga_propria": true}'},
        )
        # renditions que ficaram "processando" quando a API caiu voltam para a fila
        conn.execute(text("UPDATE renditions SET status = 'pendente', progresso = 0 WHERE status = 'processando'"))
