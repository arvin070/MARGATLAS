# Deployment (M19)

MARGATLAS runs on one machine: PostgreSQL (with PostGIS when available), the FastAPI backend, which also serves the
dashboard at `/app`, and one or more processing workers. It needs no cloud services, and survey data stays on that
machine. **None of these configurations has been run on a network with TLS.** The Docker Compose stack is written and
validated (`docker compose config`) but has **not been started** on the development laptop, because the Docker daemon
is not running there.

## Option A: native (tested on EndeavourOS / Arch, 2026-12-20)

Requirements: Python 3.12 with `uv` 0.13.15, Node 20.18+, PostgreSQL 16+ server binaries, ffmpeg / ffprobe.
PostGIS is optional (the backend falls back to an indexed lon/lat search).

```bash
# 1. Python environment (locked) and dashboard build
cd processing && uv sync --locked --extra backend --extra reports        # add --extra vision for detection models
cd ../frontend && npm ci && npm run build && cd ..

# 2. PostgreSQL database (system service) - run as a database superuser
sudo -u postgres createuser --pwprompt margatlas
sudo -u postgres createdb --owner margatlas margatlas
sudo -u postgres psql -d margatlas -c "CREATE EXTENSION IF NOT EXISTS postgis;"   # optional, if PostGIS is installed

# 3. configuration (see .env.example) and schema
export MARGATLAS_DATABASE_URL="postgresql+psycopg://margatlas:<password>@localhost:5432/margatlas"
export MARGATLAS_STORAGE_ROOT="$HOME/margatlas-data/storage"        # outside the repository, never web-served
export MARGATLAS_MODEL_ROOT="$HOME/margatlas-data/models"          # registered models; the API takes ids only
export MARGATLAS_FRONTEND_DIST="$PWD/frontend/dist"
cd processing
uv run --extra backend margatlas backend migrate
uv run --extra backend margatlas backend create-user admin --role admin    # prompts for the password

# 4. run (two terminals)
uv run --extra backend --extra reports margatlas backend serve --host 127.0.0.1 --port 8000
uv run --extra backend --extra reports margatlas backend worker
# dashboard: http://127.0.0.1:8000/app/
```

PostGIS: install your distribution's `postgis` package for the same PostgreSQL major version, then run
`CREATE EXTENSION postgis`. Run it **before** `backend migrate`: the migration adds geometry columns and GIST indexes
only when the extension can be created. On an existing database, run `backend migrate` again after a downgrade, or
recreate the database. `GET /health` reports `"postgis": true|false`. The PostGIS code path is exercised in GitHub
Actions CI, which installs PostGIS on the runner. It is not installed on the development laptop, where its test is
skipped.

## Option B: Docker Compose (written, not run here)

```bash
cp deploy/.env.example deploy/.env           # set POSTGRES_PASSWORD; WITH_VISION=1 only if models will run inside
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up --build -d
docker compose -f deploy/docker-compose.yml --env-file deploy/.env run --rm api margatlas backend migrate
docker compose -f deploy/docker-compose.yml --env-file deploy/.env run --rm api margatlas backend create-user admin --role admin
# http://127.0.0.1:8000/app/
```

* Image (`deploy/Dockerfile`): a Node stage builds the dashboard; the Python 3.12 runtime holds the locked
  environment, ffmpeg, a non-root user and a health check. No model weights, survey data or secrets are included
  (`.dockerignore`).
* Services: `postgis/postgis:17-3.5`, `api` (bound to 127.0.0.1:8000), `worker`. Named volumes hold the database
  and the storage root.
* Models: mount a model directory read-only into the worker, and pass its path when requesting processing (see
  MODELS.md).

## Frontend

The production build is served by the API at `/app` (`MARGATLAS_FRONTEND_DIST`), from the same origin, so no CORS
is needed and the CSP allows `'self'` only. For development, `npm run dev` proxies `/api` to `MARGATLAS_API`.
Optional basemap settings go in `frontend/.env.local` (template `frontend/.env.example`). With no basemap, no
location leaves the machine.

## Environment templates

| File | For |
|---|---|
| `.env.example` | processing data directories, device, sharing scope, backend variables |
| `deploy/.env.example` | Docker Compose: database password, upload limit, token lifetime, API docs, vision extra |
| `frontend/.env.example` | dashboard build: basemap, API base |

Real `.env` files are git-ignored and excluded from Docker builds and from the release ZIP.

## Before any network exposure (not done)

* A TLS reverse proxy (for example Caddy or nginx) in front of `127.0.0.1:8000`.
* Backups of the database and storage volumes.
* Retention rules for raw video agreed with the road authority.
* An external security review. See SECURITY.md for the remaining risks.

## Agents, orchestration and observability (M21–M27)

* **Migrations:** `margatlas backend migrate` applies 0004 (job execution record, cancel flag), 0005 (agent messages
  and shared records, append-only), and 0006 (survey ↔ calibration links; existing links are copied).
* **Worker:** unchanged command (`margatlas backend worker`). Each job runs through the Master Survey Orchestrator.
  * Structured, redacted logs go to `<data_dir>/logs/agents.jsonl`.
  * Checkpoints go to `<data_dir>/orchestration/<survey_id>/`.
  * Job parameters `max_workers` (1–4, capped by available RAM) and `task_attempts` (1–3).
* **Health:** `GET /agents/health` (engineer / admin) checks database, worker leases, disk, memory, GPU, torch CUDA,
  ffmpeg, detector runtime, local LLM and agent tools.
* **Optional:**
  * `MARGATLAS_SAFETY_CONFIG=<json>` for the M25 priority weights;
  * `MARGATLAS_COWORKER_LLM=ollama:qwen3:8b` for the local CoWorker interpreter (CPU).
* **End-to-end check of a deployment:**
  `cd processing && uv run --extra backend --extra reports python ../scripts/e2e_demo.py` (throw-away database;
  synthetic data).
