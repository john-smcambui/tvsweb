# Uma imagem para os dois serviços (tvsweb-api e tvsweb-streamer).
FROM python:3.11-slim

WORKDIR /code

# ffmpeg: mosaico HLS; i965-va-driver: VAAPI da GPU Intel (Bay Trail) do servidor;
# fonts-dejavu-core: fonte dos rótulos desenhados no mosaico.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg i965-va-driver fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /code/backend/requirements.txt
RUN pip install --no-cache-dir -r /code/backend/requirements.txt

COPY backend /code/backend
COPY streamer /code/streamer
COPY frontend /code/frontend
# Tema do painel: "rack" (staging, styles.css) ou "producao" (styles.producao.css, o
# visual do DVRweb da produção). Vem de TVSWEB_TEMA no .env (build arg do compose).
ARG TVSWEB_TEMA=rack
RUN if [ "$TVSWEB_TEMA" = "producao" ]; then cp /code/frontend/styles.producao.css /code/frontend/styles.css; \
    elif [ "$TVSWEB_TEMA" != "rack" ]; then echo "TVSWEB_TEMA inválido: $TVSWEB_TEMA (use rack ou producao)" >&2; exit 1; fi
COPY VERSION /code/VERSION

WORKDIR /code/backend
ENV PYTHONPATH=/code/backend:/code PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000
# 1 worker: as tarefas periódicas (catálogo do DVRweb, limpeza) rodam no próprio processo
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
