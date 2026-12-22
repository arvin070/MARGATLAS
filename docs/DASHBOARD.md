# M15 — Road safety GIS dashboard

Code: `frontend/` (React 19, TypeScript 5.9, MapLibre GL JS 5, Vite 6; tests with Vitest 4 and Testing Library) ·
backend support: `processing/src/margatlas/backend/api.py` (M15 endpoints) · local stack:
`scripts/dashboard_stack.py` · gate: `scripts/check_dashboard.sh` (called by `scripts/check.sh`).

**Status: implemented and tested against the real M14 backend and a real temporary PostgreSQL 18 database, with one
SYNTHETIC survey processed by the real M03–M13 pipeline. It has not been used with a field survey (none exists),
not run under Docker or PostGIS, and not tested by engineers. No survey result in the interface is fabricated: every
number comes from an API response, and the only seeded data is synthetic and labelled as such.**

## Run

```bash
# 1. backend (see docs/BACKEND.md), or the throw-away local stack with one synthetic survey:
cd processing
uv run --extra backend python ../scripts/dashboard_stack.py --dir /tmp/mstack --port 8765 --seed-synthetic
#    → prints READY; /tmp/mstack/stack.json holds the generated local test accounts (never commit it)

# 2a. development server (proxies /api to the backend on 127.0.0.1:8765; set MARGATLAS_API to change it)
cd frontend && npm ci && npm run dev          # http://127.0.0.1:5173/app/

# 2b. or a production build served by the API itself at /app (same origin, no CORS)
cd frontend && npm run build
MARGATLAS_FRONTEND_DIST=$PWD/dist uv run --extra backend margatlas backend serve   # http://127.0.0.1:8000/app/
```

Optional basemap: by default the map has **no basemap**, so survey locations are never sent to a tile server
(data stays local). To add one, build with `VITE_BASEMAP_TILES=https://…/{z}/{x}/{y}.png` and
`VITE_BASEMAP_ATTRIBUTION=…`, and follow that provider's usage policy.

## Sections

| Section | What it shows | Backend calls |
|---|---|---|
| Network overview | per-survey ledger: data origin, status, alignment length, hazards by inspection priority, verification progress, damage / assets, recommendations awaiting decision | `GET /overview` |
| Surveys | upload (browser SHA-256 → `X-Content-SHA256`, validation issues listed), process, open map | `POST /surveys`, `POST /surveys/{id}/process` |
| Road map | MapLibre map (segments coloured by M13 condition band, hazard / damage / asset / vibration / width layers, 95 % position-uncertainty circles at true ground scale), filters, chainage strip, width profile, record panel | `/layers/*`, `/segments`, `/surveys/{id}/alignment`, `/surveys/{id}/segment-conditions`, `/assessments` |
| Record panel | origin + verification + priority + severity badges; detection confidence, measurement confidence and position uncertainty shown separately; evidence (photographs = decoded video frames, sensor windows plotted, source records); review form and history | `/layers/{layer}/{id}`, `/evidence/{id}`, `POST /reviews`, `GET /reviews` |
| Inspection priorities | recommendations with approve / reject / request evidence (engineers), assessed hazards sorted by M13 priority score with severity and both confidences in separate columns | `/recommendations`, `/assessments`, `POST /reviews` |
| Survey history (M17) | comparison with other surveys of the same road: chronology, alignment, map with match links, per-layer status tables with engineer match / repair decisions, width and condition change, recurring hazards, maintenance timeline and intervention form | `/history/*` (see HISTORY.md) |
| CoWorker (M20) | questions in plain language; answers from read-only tools with [Cn] source links, the interpretation shown, refusals for write / invention / injection requests; safe Markdown (no HTML) | `POST /coworker/ask` |
| Processing | jobs with the ordered pipeline stages (ran / reused / skipped with reason / failed), progress, polling while queued or running, retry | `/surveys/{id}/jobs`, `/jobs/{id}/retry` |
| Downloads | M16 server exports (KMZ, KML, GeoJSON) and reports (PDF, HTML) with their record fingerprint; browser-built tables: GeoJSON per layer, CSV (width profile, inspection priority list), JSON recommendations, ReviewEvent JSONL | `/surveys/{id}/export/*`; existing endpoints |
| Users and audit | role matrix; admin: users, add user, filterable append-only audit history | `/users`, `POST /users`, `/audit` |

## Data labelling rules (implemented in `src/provenance.ts`, tested)

Two independent axes, never merged into one score:

* **Origin** — *Real survey data* (package `data_status = recorded`), *Synthetic data* (survey or record
  `data_status = synthetic`; synthetic always wins), *Origin not recorded* (anything else). Synthetic is violet and
  hatched everywhere (badges, a page-wide band, violet rings on the map and strip) and download file names get
  `_SYNTHETIC`.
* **Verification** — *Engineer verified* (`confirmed`, `corrected`, `approved_by_engineer`), *Rejected*,
  *More evidence requested*, *Unverified* (`unreviewed`); recommendations awaiting a decision say *Awaiting engineer
  review*. Verified points get a dark ring, rejected ones are faded.
* **Unavailable** — a value the pipeline did not produce is shown as "Not available" (with the reason where known:
  "not processed", "sample rejected", "no position estimate"), never as 0. Width without video / calibration,
  alignment of an unprocessed survey, records without a position (listed, not drawn) and records without chainage
  (on the map, not on the strip) all follow this rule.
* Every download carries a provenance header (survey, data status, endpoint, time, exporting user, note).

## Map and charts

* **Uncertainty circles** use the 1σ position uncertainty × 2.4477 (95 % radius of a circular bivariate normal), as
  a MapLibre exponential zoom expression so the circle keeps its ground size at every zoom (`mapdata.ts`).
* **Chainage strip**: straight-line diagram from km 0+000 to the alignment length, kilometre-stone markers, condition
  bands, one keyboard-focusable mark per record at its chainage (click or Enter selects it).
* **Width profile**: accepted samples with a ± 2σ band; runs are split at gaps larger than three times the median
  spacing so missing stretches are not bridged; rejected samples are marked on the axis.
* **Filters**: layers, category, inspection priority, severity (M13; unassessed records hidden while a severity is
  selected), verification, minimum detection confidence (records without one hidden while a threshold is set).

## Verification decisions (persistent)

Decisions go to `POST /reviews` with the status the reviewer saw (`expected_status`); the server stores them in the
append-only `review_decisions` table, updates the record's status and audits the action. If someone decided in the
meantime the server answers 409 and the panel reloads. Roles: engineers / admins confirm, reject, correct and
approve; analysts comment and request evidence; surveyors and viewers read. **Recommendations** are approved or
rejected through the same endpoint (`target_layer = recommendations`): the decision is stored in the
`recommendations.approval_status` column (`approved_by_engineer`, `rejected_by_engineer`, `needs_more_evidence`) and
in `review_decisions`; the stored pipeline record keeps `pending_engineer_review` (nothing is approved automatically).

## Evidence verification (M24)

The hazard record panel has an *Evidence verification* section (`src/components/Verification.tsx`). It shows:
* the model-side verdict (`prediction_status` → `decision`) and its rationale;
* the table of the evidence factors (supporting / conflicting / missing / insufficient / invalid, each with the
  reason);
* independent observations, and location and measurement uncertainty (or the reason they are unavailable);
* the **engineer decision separately**, taken live from the review log.

The engineer still decides through the existing review form below it. The panel says that a model verdict is never
a confirmation. Data: `GET /surveys/{id}/verification?hazard_id=`.

## Backend changes made for M15

* New endpoints: `GET /overview`, `GET /surveys/{id}/alignment`, `GET /surveys/{id}/jobs`,
  `GET /surveys/{id}/segment-conditions` (M13 SegmentCondition records read from the latest assessment run),
  `GET /users` (admin), `GET /reviews?target_layer&target_id` (history with reviewer names).
* Layer features now include `survey_data_status` and `record_data_status`; record detail lists evidence package
  paths; `GET /recommendations` reports the approval status from the database.
* `POST /reviews` accepts `target_layer = recommendations` (see above; `correct` is refused with 422).
* Optional static serving of the built dashboard at `/app` (`MARGATLAS_FRONTEND_DIST`).
* **Bug fix (M14):** the importer read the alignment length from a key that does not exist (`smoothed_path`), so
  every stored alignment length was null; it now uses `smoothed_geodesic_m` (M04 summary).
* `margatlas.package.synthetic.generate` gained an optional `road_impulses` argument (synthetic vertical shocks);
  the default output is unchanged (fixture reproducibility check passes), so M11–M13 have synthetic events to report
  in the local stack.

## Tests

| Suite | Where | What |
|---|---|---|
| Unit (34) | `frontend/tests/unit` | provenance and unavailable rules, formatting (chainage, 95 % radius), map filters and joins, ground-scale radius expression, chainage ticks, CSV escaping + provenance header, API client errors (409 detail, 422 list, 502, unreachable = 0, 401 sign-out, 404 alignment = unavailable), role matrix; components: sign-in error, review form (expected status sent, 409 conflict, required correction / comment with no request sent, analyst / viewer limits, recommendation wording), error / empty states, overview labels, evidence withheld from viewers, sensor plot, evidence error, width empty state and gap handling |
| Integration (10) | `frontend/tests/integration` | the dashboard's API client against the live backend + PostgreSQL + synthetic survey: login and bad tokens, dashboard served at /app, overview from stored records, provenance on layers, spatial filters and invalid bbox, evidence served / withheld, review persistence with roles and stale-view 409, history and ReviewEvent export, recommendation approval (roles, no correction), processing stages and permissions, users / audit admin-only and audited actions, refused uploads |
| Backend (4 new) | `processing/tests/test_backend.py` | overview / alignment / jobs / segment conditions / users, review history, recommendation approval workflow, static dashboard mount |

Executed in the browser pane against the live stack (2026-12-20): sign-in, overview, map with layers and selection
from the chainage strip, IMU evidence plot, confirm decision persisted (dark ring, overview count), recommendation
approval with history, processing stages, mobile layout (no horizontal overflow). Not executed: file downloads in a
browser (the export builders are unit-tested; the endpoints they call are integration-tested), WebGL-less browsers,
screen-reader testing.

## Limitations

* Only synthetic data has been displayed; no field survey exists. No photograph has been shown in the browser
  because the synthetic survey has no camera detections (IMU-only hazards); the photograph path (JPEG from
  `/evidence`) is covered by the M14 backend and the unit-tested viewer, not by an end-to-end run.
* Not run under Docker or with PostGIS. No TLS; the token is kept in `sessionStorage` (ends with the tab).
* The assessment table shows verification as of the last assessment run; decisions made since are applied when the
  assessment is re-run with the exported ReviewEvents (as M13 specifies).
* MapLibre's bundle is about 1 MB (290 kB gzipped).
