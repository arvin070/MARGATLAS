# Troubleshooting (M19)

| Symptom | Likely cause | Fix |
|---|---|---|
| `uv sync --locked` fails | uv older than 0.13 or lockfile changed | install uv 0.13.15; do not edit `uv.lock` by hand (`uv lock` after changing `pyproject.toml`) |
| PostgreSQL tests are skipped | `initdb` / `pg_ctl` not on PATH | install the PostgreSQL server package (Arch: `postgresql`); the tests start their own throw-away cluster |
| `test_postgis_backend_if_available` skipped | PostGIS extension not installed | install `postgis` for your PostgreSQL version; the system works without it (lon/lat fallback) |
| `docker compose up` fails: cannot connect to the Docker daemon | daemon not running | `sudo systemctl start docker`; your user must be in the `docker` group (log out and in after adding) |
| Upload rejected 400 "checksum mismatch" | wrong `X-Content-SHA256` or truncated file | re-export the ZIP from the phone; the dashboard computes the checksum itself |
| Upload rejected 422 with validation issues | package does not satisfy the contracts (timestamps, units, missing files) | read the listed issues; `uv run margatlas validate <dir>` shows the same list locally |
| Upload rejected 409 | the same package (or survey id) was already uploaded | open the existing survey instead |
| Width / tracking / geolocation stages "skipped" | no device + mount calibration registered, or no video | register both calibrations (OPERATOR_GUIDE.md §2) and process again; finished stages are reused |
| "damage_detection skipped: no damage model configured" | no model directory given | train or obtain a model (MODELS.md), place it in the model root and pass its id as `damage_model` when requesting processing |
| Processing very slow with detection | CPU inference about 13.5 min/km (EVALUATION.md) | sample fewer frames (`sample_interval_s`) or use a GPU where its use is allowed |
| Sign-in answers 429 | 5 failed attempts in 15 min for that user (or 20 from that address) | wait 15 minutes or ask an administrator; check the audit log for `auth.locked` |
| Photographs look pixelated | evidence is redacted by default (focus / road band) | expected; an administrator can open the original (`?unredacted=true`, audited) |
| `X-Redaction: ... detector=unavailable` | opencv 5.1 has no `CascadeClassifier` | known limitation (SECURITY.md); focus / road-band redaction still applies |
| Map is grey with no background | no basemap configured (by design, so no location is sent to tile servers) | optional: set `VITE_BASEMAP_TILES` in `frontend/.env.local` and rebuild |
| Map does not appear at all | WebGL unavailable in the browser | the chainage strip and tables still work; enable hardware acceleration |
| `/docs` returns 404 | API docs are off by default | `MARGATLAS_API_DOCS=1` |
| Survey history shows "No other survey of this road" | the other survey does not overlap 20 % of the route within 15 m, or is not processed | process both surveys; check they follow the same road |
| Dashboard `npm ci` fails on Node < 20.18 | engine requirement | install Node 20.18 or newer |
| Android build: `SDK location not found` | `mobile/local.properties` missing | create it with `sdk.dir=/path/to/Android/Sdk` (git-ignored) |
| Capture app START stays disabled | a preflight line is FAIL (permission, GPS fix, camera, storage, thermal, mount) | fix the failing line while parked; START also needs the stationary check |
| `margatlas evaluate` exits 1 | one evaluator failed | read "Failures during this run" in its REPORT.md; the other suites still ran |
