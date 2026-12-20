# MARGATLAS image: API (serves the dashboard at /app) and processing worker. Build context: repository root.
#   docker compose -f deploy/docker-compose.yml --env-file deploy/.env up --build
# Stage 1 builds the dashboard; stage 2 is the Python runtime. No model weights or survey data are baked in.
FROM node:20.18-slim AS dashboard
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npx tsc -b && npx vite build

FROM python:3.12-slim
ARG WITH_VISION=0
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app/processing
COPY processing/pyproject.toml processing/uv.lock ./
COPY processing/src ./src
# WITH_VISION=1 adds the CPU PyTorch stack needed only when a damage / asset model directory is configured
RUN if [ "$WITH_VISION" = "1" ]; then uv sync --locked --no-dev --extra backend --extra reports --extra vision; \
    else uv sync --locked --no-dev --extra backend --extra reports; fi
COPY --from=dashboard /src/frontend/dist /app/dashboard
RUN useradd --create-home --uid 10001 margatlas && mkdir -p /srv/margatlas && chown margatlas /srv/margatlas
USER margatlas
ENV MARGATLAS_STORAGE_ROOT=/srv/margatlas/storage MARGATLAS_DATA_DIR=/srv/margatlas/data \
    MARGATLAS_FRONTEND_DIST=/app/dashboard PATH="/app/processing/.venv/bin:$PATH"
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["margatlas", "backend", "serve", "--host", "0.0.0.0", "--port", "8000"]
