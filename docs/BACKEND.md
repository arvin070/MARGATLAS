# M14 — Backend, spatial database and processing workflow

Code: `processing/src/margatlas/backend/` (extra `backend`: FastAPI, SQLAlchemy 2, Alembic, psycopg 3) ·
migrations: `backend/migrations/versions/` · local stack: `deploy/` (Docker Compose with PostGIS).

**Status: implemented and tested against a real PostgreSQL 18 server (temporary user-level cluster). PostGIS is
not installed on the development laptop, where the PostGIS test is skipped. Since 2026-12-20 the PostGIS code path
(geometry columns, GIST indexes, ST_DWithin / bounding-box queries) runs in GitHub Actions CI, which installs PostGIS
on the runner; all backend tests pass there. The Docker Compose stack was written but not run (no Docker daemon). Not a
production deployment: no TLS, no backups, single node.**

## Run locally

```bash
cd processing
export MARGATLAS_DATABASE_URL=postgresql+psycopg://user@localhost/margatlas MARGATLAS_STORAGE_ROOT=/srv/margatlas
uv run --extra backend margatlas backend migrate
uv run --extra backend margatlas backend create-user admin --role admin
uv run --extra backend margatlas backend serve            # API on 127.0.0.1:8000 (OpenAPI at /docs only with MARGATLAS_API_DOCS=1)
uv run --extra backend margatlas backend worker           # processing worker (one or more)
```

Docker: see the header of `deploy/docker-compose.yml` (PostGIS image, API bound to 127.0.0.1, worker, volumes).

## Data model (migration `0001_initial`)

users, api_tokens, surveys, device_calibrations, processing_jobs, processing_runs, road_alignments, road_segments,
width_measurements, road_defects, roadside_assets, motion_observations, hazard_records, hazard_assessments,
recommendations, quality_measures (confidence and uncertainty as separate quantities per record),
evidence_files, review_decisions, audit_log. Every derived row keeps the full contract record (JSONB) next to
indexed columns. Located rows have indexed lon/lat and, when PostGIS is available, a `geometry(Point, 4326)`
column with a GIST index maintained by a trigger. `audit_log` and `review_decisions` are append-only (triggers
reject UPDATE / DELETE). Large files (packages, evidence) live in the content-addressed storage root, never in
the database; the storage root must not be web-served.

## Workflow

1. **Upload** `POST /surveys` (multipart, header `X-Content-SHA256` required): streamed with a size limit, SHA-256
   compared with the declared value (400 on mismatch), duplicate package → 409 with the existing survey id,
   safe unzip (no absolute paths, `..`, symlinks; member and uncompressed-size limits), full M01 validation
   (manifest, per-file hashes, contracts) → 422 with the validator issues.
2. **Calibrations** `POST /surveys/{id}/calibrations` (DeviceCalibration / MountCalibration contracts).
3. **Process** `POST /surveys/{id}/process` (optional `Idempotency-Key`; default key = hash of survey + package +
   parameters): returns the existing job for a repeated request.
4. **Worker**: claims jobs with `SELECT … FOR UPDATE SKIP LOCKED` and a lease; runs the pipeline M03 → M04 → M05
   orient → M11 → M08 → M06/M07 → M09 → M10 → M12 → M13 (stages without prerequisites are skipped with the reason);
   imports results; failed attempts are re-queued up to `MARGATLAS_JOB_MAX_ATTEMPTS`, then `failed` with the
   error and per-stage record; jobs whose lease expired (crashed worker) are reclaimed; `POST /jobs/{id}/retry`. Since M22 the job runs through the Master Survey Orchestrator: `GET /surveys/{id}/plan` (dry-run plan), `GET /jobs/{id}/execution` (plan, live task progress, consolidated result), `POST /jobs/{id}/cancel` (cooperative); see ORCHESTRATION.md.
   Module run ids are deterministic, so a retry reuses finished stages (resume) and results are reproducible.
5. **Query** `GET /layers/{hazards|defects|assets|width|motion}` (GeoJSON; `bbox`, `lon/lat/radius_m`, `type`,
   `min_confidence`, `review_status`, paging), `GET /layers/{layer}/{id}` (record, confidence / uncertainty,
   evidence list, review history), `GET /segments`, `GET /assessments`, `GET /recommendations`.
6. **Evidence** `GET /evidence/{id}`: video frame decoded on demand from the stored package (JPEG), IMU/GNSS
   window (CSV slice) or referenced record; only paths inside the stored package; every access audited.
7. **Human verification** `POST /reviews` (target layer + id, action, `expected_status` for optimistic
   concurrency → 409 if the record changed meanwhile); `GET /reviews/export` gives ReviewEvent JSONL for M13.
8. **Dashboard support (M15)** `GET /overview`, `GET /surveys/{id}/alignment`, `GET /surveys/{id}/jobs`,
   `GET /surveys/{id}/segment-conditions`, `GET /users` (admin), `GET /reviews?target_layer&target_id` (history);
   recommendations are approved / rejected via `POST /reviews` with `target_layer = recommendations` (stored in
   `recommendations.approval_status` + `review_decisions`, engineers / admins only, never `correct`); the built
   dashboard is served at `/app` when `MARGATLAS_FRONTEND_DIST` is set. See [DASHBOARD.md](DASHBOARD.md).
9. **GIS export and reports (M16)** `GET /surveys/{id}/export/{geojson|kml|kmz|html|pdf}` (`evidence` query; KMZ
   files and report photographs only for evidence roles); see [EXPORTS.md](EXPORTS.md).
10. **History (M17)** `GET /history/candidates|compare|road`, `POST /history/decisions` and `GET|POST /history/interventions`
   (decisions and interventions by engineers / admins; tables `history_decisions`, `maintenance_interventions`,
   migration `0002_history`, append-only); see [HISTORY.md](HISTORY.md).
11. **CoWorker (M20)** `POST /coworker/ask` (any reader; read-only tools over the caller's visible surveys; audited)
    and `POST|GET /context/features` (points of interest with source and licence; import by engineer / admin;
    migration `0003_context`, append-only); see [COWORKER.md](COWORKER.md).
12. **Audit** `GET /audit` (admin): logins (and failures), uploads (accepted / rejected / duplicate), calibration
   registration, jobs (enqueue, failures, recoveries, success), reviews, evidence access, user creation.

## Roles

| Permission | admin | engineer | analyst | surveyor | viewer |
|---|---|---|---|---|---|
| read derived layers | ✓ | ✓ | ✓ | own surveys | ✓ |
| upload packages | ✓ | | ✓ | ✓ | |
| register calibrations / request processing | ✓ | ✓ | ✓ | | |
| evidence (redacted imagery / raw sensor windows) | ✓ | ✓ | ✓ | | |
| unredacted imagery (audited) | ✓ | | | | |
| confirm / reject / correct; approve or reject recommendations | ✓ | ✓ | | | |
| comment / request evidence | ✓ | ✓ | ✓ | | |
| retry failed jobs | ✓ | ✓ | | | |
| users, audit log | ✓ | | | | |

Passwords: scrypt (n 2¹⁴, r 8, p 1) with per-user salt; API tokens: 256-bit random, stored as SHA-256, expiry and
logout revocation.

## Tests (`tests/test_backend.py`, 18: 17 passed, 1 skipped)

Migrations upgrade / downgrade / upgrade on PostgreSQL; authentication and role permissions; uploads (valid,
duplicate, checksum mismatch, bad checksum format, corrupt zip, zip-slip, tampered package failing validation,
oversize); idempotent processing, pipeline run and import, resume on re-run; processing failure → re-queue →
permanent failure → retry, stale-lease recovery (audited); spatial bbox / radius / confidence queries and invalid
parameters; evidence access, privacy (viewer forbidden), path traversal; reviews (role rules, optimistic
concurrency, corrections required, ReviewEvent export), audit visibility and append-only enforcement; M15
endpoints (overview incl. alignment length, alignment, jobs, segment conditions, users, review history,
recommendation approval, static dashboard mount).
PostGIS geometry check: skipped on the development laptop (no PostGIS); passes in GitHub Actions CI.

Fixed in M15: the importer stored every alignment length as null (wrong summary key); it now imports the M04
smoothed geodesic length.

## Limitations

Not run under Docker (PostGIS is exercised only in CI); no TLS / reverse proxy, rate limiting, backup or retention policy yet;
uploads are single requests (no resumable upload); evidence imagery is redacted by default (M18, see SECURITY.md) but the face / plate detector layer is not active in the pinned OpenCV;
the pipeline runs detection only when model directories are configured.
