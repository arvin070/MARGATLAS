# MARGATLAS HTTP API

Generated from the application's OpenAPI schema by `scripts/make_api_doc.py` (version 0.1.0). Permissions are from `backend/security.py` (role matrix); every survey endpoint also checks that the caller may read the survey. Interactive docs are off unless `MARGATLAS_API_DOCS=1`.

| Method | Path | Permission | Summary |
|---|---|---|---|
| GET | `/agents` | read | Every registered agent with three separate tiers: registered (the class exists), operational (its tools |
| GET | `/agents/health` | agent_health | Health checks with measured values (database, disk, memory, GPU, programs, detector runtime, local LLM, |
| GET | `/assessments` | read | Assessments |
| GET | `/audit` | audit | Audit Log |
| POST | `/auth/logout` | signed in | Logout |
| POST | `/auth/token` | none (public) | Login |
| POST | `/context/features` | review_decide | Import points of interest (schools, bus stops, ...) with their source and licence. Append-only. |
| GET | `/context/features` | read | List Context |
| POST | `/coworker/ask` | read | Answer a question with allow-listed read-only tools over the records the caller may read, with citations. |
| GET | `/evidence/{evidence_id}` | evidence | Evidence |
| GET | `/health` | none (public) | Health |
| GET | `/history/candidates` | read | Other visible surveys that follow the same road (bounding boxes overlap and M17 alignment overlaps). |
| GET | `/history/compare` | read | M17 two-survey comparison on the reference survey's chainage (descriptive; no forecasts). |
| POST | `/history/decisions` | review_decide | Engineer decision on a cross-survey match or on a repair (the only way a repair is recorded). |
| GET | `/history/interventions` | read | List Interventions |
| POST | `/history/interventions` | review_decide | Record a maintenance intervention carried out on site (engineer / admin). Append-only. |
| GET | `/history/road` | read | Recurring hazard locations and maintenance history across a reference survey and later surveys. |
| GET | `/jobs/{job_id}` | read | Job |
| POST | `/jobs/{job_id}/cancel` | process | Cooperative cancellation: a queued job is cancelled at once; a running job stops dispatching new tasks |
| GET | `/jobs/{job_id}/execution` | read | Plan, live task progress and the consolidated survey result of a processing job. |
| POST | `/jobs/{job_id}/retry` | retry_jobs | Retry |
| GET | `/layers/{layer}` | read | Layer |
| GET | `/layers/{layer}/{record_id}` | read | Record |
| GET | `/me` | signed in | Me |
| GET | `/models` | process | Models registered under the model root, by id, with what each model card says. No server paths. |
| GET | `/overview` | read | Road network overview: per visible survey, what has been stored (counts come from the database only; |
| GET | `/recommendations` | read | Recommendations |
| POST | `/reviews` | signed in + role check in the handler | Review |
| GET | `/reviews` | read | Review History |
| GET | `/reviews/export` | read | ReviewEvent JSONL (contract) for the hazards of a survey - input to M13 (assess --reviews). |
| GET | `/segments` | read | Segments |
| POST | `/surveys` | upload | Upload |
| GET | `/surveys` | read | List Surveys |
| GET | `/surveys/{survey_id}` | read | Get Survey |
| GET | `/surveys/{survey_id}/agents` | read | The latest processing job of a survey as the Control Centre shows it: dependency graph, active / |
| GET | `/surveys/{survey_id}/alignment` | read | Alignment |
| POST | `/surveys/{survey_id}/calibrations` | process | Add Calibration |
| GET | `/surveys/{survey_id}/export/{fmt}` | read | GeoJSON / KML / KMZ export or HTML / PDF report, built from the stored records. Evidence (KMZ files, |
| GET | `/surveys/{survey_id}/jobs` | read | Survey Jobs |
| GET | `/surveys/{survey_id}/plan` | process | Dry run of the Master Survey Orchestrator: inspection of the stored package and the deterministic plan |
| POST | `/surveys/{survey_id}/process` | process | Process |
| GET | `/surveys/{survey_id}/safety` | read | M25 infrastructure hazard indicators for two-wheeler riders and pedestrians: explainable screening priorities |
| GET | `/surveys/{survey_id}/segment-conditions` | read | M13 SegmentCondition records of the latest assessment run (read from the run directory). |
| GET | `/surveys/{survey_id}/verification` | read | M24 evidence verification records (model-side verdicts) with the live engineer status from the review |
| GET | `/users` | manage_users | List Users |
| POST | `/users` | manage_users | Create User |

## Roles per permission

| Permission | Roles |
|---|---|
| read | admin, analyst, engineer, surveyor, viewer |
| read_all_surveys | admin, analyst, engineer, viewer |
| upload | admin, analyst, surveyor |
| process | admin, analyst, engineer |
| evidence | admin, analyst, engineer |
| evidence_unredacted | admin |
| review_decide | admin, engineer |
| review_comment | admin, analyst, engineer |
| manage_users | admin |
| audit | admin |
| retry_jobs | admin, engineer |
| agent_health | admin, engineer |
