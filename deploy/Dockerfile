# MARGATLAS backend image (API + worker). Build context: repository root.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app/processing
COPY processing/pyproject.toml processing/uv.lock ./
COPY processing/src ./src
RUN uv sync --locked --no-dev --extra backend --extra vision
RUN useradd --create-home --uid 10001 margatlas && mkdir -p /srv/margatlas && chown margatlas /srv/margatlas
USER margatlas
ENV MARGATLAS_STORAGE_ROOT=/srv/margatlas/storage MARGATLAS_DATA_DIR=/srv/margatlas/data PATH="/app/processing/.venv/bin:$PATH"
EXPOSE 8000
CMD ["margatlas", "backend", "serve", "--host", "0.0.0.0", "--port", "8000"]
