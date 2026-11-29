"""Configuração do TV'sWEB: tudo vem do ambiente (.env ao lado do docker-compose).

Senhas e chaves NÃO têm valor padrão: sem elas a aplicação não sobe (erro claro
no log), em vez de rodar com um segredo conhecido escrito no código.
"""
from typing import Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "TV'sWEB"
    API_V1_PREFIX: str = "/api/v1"
    LOG_LEVEL: str = "INFO"

    # banco próprio (tvsweb) dentro do Postgres que já existe no servidor
    POSTGRES_HOST: str
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "tvsweb"
    POSTGRES_USER: str = "tvsweb"
    POSTGRES_PASSWORD: str

    # chave Fernet do TV'sWEB: criptografa segredos guardados no banco (token
    # temporário do pareamento; depois, a senha de desenvolvedor das TVs) e
    # deriva o token das rotas internas do streamer. Gere com:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    TVSWEB_SECRET_KEY: str

    # API interna do DVRweb (catálogo de DVRs e URL RTSP), só pela rede do Docker
    DVRWEB_INTERNAL_URL: str
    DVRWEB_INTERNAL_TOKEN: str
    DVR_CATALOGO_SEGUNDOS: int = 300          # de quanto em quanto tempo o catálogo de DVRs é atualizado
    # DVRweb v2 (mosaicos das telas de inibição). Vazio = integração desligada.
    DVRWEB2_INTERNAL_URL: Optional[str] = None
    DVRWEB2_INTERNAL_TOKEN: Optional[str] = None

    # mosaico ao vivo (serviço tvsweb-streamer)
    TV_STREAMER_URL: str = "http://tvsweb-streamer:8001"
    TV_STREAM_HWACCEL: str = "auto"           # auto | none | vaapi | qsv | nvenc
    TV_MOSAICO_FPS: int = 15
    TV_MOSAICO_BITRATE: str = "2500k"
    TV_MOSAICO_ROTULOS: bool = True
    TV_MOSAICO_MAX_SESSOES: int = 2
    TV_MOSAICO_QUALIDADE_MAX: str = "main"     # "sub" força todo mosaico para o sub-stream
    TV_HLS_DIR: str = "/hls"
    TV_MOSAICO_RECHECK_SECONDS: int = 600
    TV_MOSAICO_HW_DECODE: int = 2              # main: câmeras decodificadas na GPU (o resto na CPU)
    TV_MOSAICO_SEGMENTO_S: float = 1.0         # segmento do perfil "normal" (o "baixa" usa 0,5 s)
    RTSP_PORT: int = 554

    # MediaWeb: arquivos (originais, miniaturas e versões finais) num volume próprio
    MEDIAWEB_DIR: str = "/data/tvsweb/midia"
    MEDIAWEB_MAX_UPLOAD_MB: int = 500
    MEDIAWEB_DISCO_ALERTA_PCT: int = 80        # aviso no painel acima disso
    MEDIAWEB_MAX_ALTURA: int = 1080            # vídeos: nunca acima de 1080p (e nunca acima do original)
    MEDIAWEB_HWACCEL: str = "auto"             # auto | none | vaapi (encode dos vídeos)
    MEDIAWEB_DURACAO_IMAGEM_S: int = 10

    CORS_ORIGINS: list[str] = []

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("POSTGRES_PASSWORD", "TVSWEB_SECRET_KEY", "DVRWEB_INTERNAL_TOKEN")
    @classmethod
    def _segredo_forte(cls, value: str, info) -> str:
        if len(value) < 16:
            raise ValueError(f"{info.field_name} curto demais (mínimo 16 caracteres); defina no .env")
        return value

    @property
    def sqlalchemy_database_uri(self) -> str:
        from urllib.parse import quote

        return (
            f"postgresql+psycopg2://{quote(self.POSTGRES_USER, safe='')}:{quote(self.POSTGRES_PASSWORD, safe='')}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


settings = Settings()
