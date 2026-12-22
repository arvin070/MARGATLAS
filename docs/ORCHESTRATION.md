# M22 — Master Survey Orchestrator and dynamic task planning

Code: `processing/src/margatlas/agents/` (`graph`, `planner`, `executor`, `orchestrator`), contracts
`contracts/orchestration.py`, backend `backend/pipeline.py` (`run_orchestrated`, `run_pipeline`), `backend/jobs.py`,
migration `0004_orchestration`, API (below), CLI `margatlas agents plan | run`. Tests: `tests/test_orchestration.py`.

**Status: implemented and tested on SYNTHETIC data only.**

## One pipeline, not two

The backend processing job now runs through the orchestrator: `run_pipeline` plans and executes the validated task
graph and returns the same stage record as before (names, ran / reused / skipped / failed, run directories), so the
importer, the job queue, the retry endpoint and the dashboard are unchanged. All M14–M21 tests pass.

## The validated task graph (`agents/graph.py`)

| Task | Agent · capability | Needs (scientific prerequisites) | Uses when present |
|---|---|---|---|
| ingest | sensor_fusion · time_synchronisation | GNSS, IMU | — |
| align | sensor_fusion · gnss_alignment | ingest, GNSS | — |
| orient | sensor_fusion · mount_orientation | IMU, mount calibration | — |
| motion | road_condition_analysis · vibration_analysis | align, IMU | — |
| width | road_geometry | ingest, align, orient, **camera**, device + mount calibration | — |
| damage_detection | road_damage | ingest, **camera**, valid damage model, detector runtime | — |
| asset_detection | infrastructure_asset | ingest, **camera**, valid asset model, detector runtime | — |
| tracking | computer_vision | ingest, align, **camera**, calibrations, **one detection task succeeded** | — |
| geolocation | geospatial_intelligence | ingest, align, tracking, **camera**, calibrations | orient |
| hazards | road_condition_analysis · hazard_evidence_fusion | align, GNSS | motion, width, geolocation |
| assessment | maintenance_planning | hazards | — |
| evidence_verification, uncertainty_assessment | their agents | — | every processing task |
| historical_monitoring, report_generation, government_coworker | their agents | database (on request) | — |

**Visual tasks without camera data are SKIPPED** ("not applicable: the survey package has no camera video"). No
configuration can make them apply, and they never produce output. Missing calibrations or models make a task
**BLOCKED**, with the reason and how to unblock it.

## Steps 1–12

1. **Inspect** the stored package. Package validity is checked without re-hashing: hashes were checked at upload and
   are re-checked by the Evidence Verification Agent.
2. **Streams:** whether camera video, GNSS rows and IMU rows are present.
3. **Calibrations:**
   * each must validate against its contract;
   * the device calibration's resolution must equal every video segment's resolution;
   * the mount calibration must belong to the registered device calibration;
   * otherwise the status is `missing`, `invalid` or `mismatch`, with the reason.
4. **Models:** the card exists and is of the right kind (damage vs `asset_detector`), the weights exist and their
   SHA-256 matches the card; the detector runtime (torch, torchvision, ffprobe) is installed.
5. **What can run:** each task is predicted READY, SKIPPED or BLOCKED from steps 1–4 and the graph.
6. **Deterministic plan.** The plan id is computed from the manifest hash, calibration and weight hashes, tasks, graph
   version, agent versions and parameters. Task ids are computed from the plan id and the task name.
7. **Dispatch** each task to its agent's capability (`BaseAgent.execute(ctx, capability=…, task_id=…)`). Since M22 a
   capability runs alone: only its inputs are required and only its tools are allowed.
8. **Monitor:** a progress callback reports every finished task. The backend writes it to the job row, live.
9. **Collect** `TaskRecord`s: state, attempts, outputs, reason, errors and the full `AgentResult`.
10. **Trigger dependants** as soon as their prerequisites finish.
11. **Missing inputs and failures:** see below.
12. **Consolidate** into a `SurveyResult`. Its state is `completed`, `partial` (something blocked), `review_required`,
    `failed` or `cancelled`. It lists completed tasks, skipped / blocked / failed tasks with reasons, artefacts and
    review reasons.

## Dependency enforcement

* `validate_plan` rejects a plan that:
  * changes a task's dependencies;
  * orders a task before its prerequisite;
  * marks a task READY whose prerequisite is not READY;
  * marks a visual task READY without camera data;
  * or marks a task READY without a valid calibration, model or stream.
* `execute_plan` validates before dispatching anything: a forged plan raises `PlanViolation` and nothing runs (tested).
* At run time a task whose prerequisite did not succeed is BLOCKED ("needs task hazards, which ended FAILED") and its
  agent is never called. The agent also re-checks its own inputs before any tool runs.
* Requested targets (for example `["hazards"]`) always include their prerequisites.

## Execution controls

| Control | Behaviour |
|---|---|
| Bounded parallelism | At most `max_workers` tasks at once; the default is 1 (sequential). |
| GPU scheduling | One `gpu` slot, used only when CUDA is available, the task's engine accepts a device (only M07 assets does; M06 `detect_survey` is CPU-only) and GPU use is allowed. The locked torch build here is CPU-only, so the plan says `cpu` with that reason. |
| Large models | One `large_model` slot shared by damage detection, asset detection and the CoWorker (which may call the local LLM). Two large models are never loaded at once (tested with `max_workers=3`). Each agent runs one task at a time; the database session is used by one task at a time. |
| Retries | Per-task `max_attempts` (default 1; engines are deterministic). The job queue still retries whole jobs, and finished runs are reused. |
| Timeouts | **Soft.** An over-time task is FAILED with `TIMEOUT` and its dependants are BLOCKED. Python cannot kill the thread, so it finishes in the background, keeps its slots until it really ends, and its result is discarded. A hung worker process is bounded by the job lease. Long defaults apply only to the detectors (6 h). |
| Cancellation | Cooperative: `POST /jobs/{id}/cancel`. A queued job is cancelled at once. A running job stops dispatching; running tasks finish; the rest are CANCELLED; the job ends `cancelled`. Retry clears the flag. |
| Checkpoints | Every finished task is appended to `<data_dir>/orchestration/<survey_id>/<plan_id>.jsonl`. Re-running the same plan restores successful tasks whose run directories still exist (reported `reused`); torn lines are ignored. |
| Idempotency | Same inputs give the same plan and task ids; engine run ids are deterministic, so a resumed or repeated job reuses finished work. |

## LLM-assisted planning: not provided

The brief allows it only if it adds measurable value. Every planning decision here follows mechanically from the
inspected facts and the graph. There is no ambiguous choice for a model to make, and a model could only add latency
(about 6 s per call on this CPU, M20) and a risk the validator would have to catch. `ExecutionPlan.planner` is
therefore always `deterministic`. The validator would apply to any future assisted planner.

## API (existing FastAPI backend)

| Endpoint | Role | What |
|---|---|---|
| `GET /models` | process | Registered model ids with their model-card fields; no server paths |
| `GET /surveys/{id}/plan[?damage_model=&asset_model=]` | process | Dry run: inspection and plan with the registered calibrations and registered model ids; nothing runs |
| `POST /surveys/{id}/process` | process | As before, plus optional `max_workers` (1–4) and `task_attempts` (1–3); models by registered id (`damage_model`, `asset_model`), unknown fields refused |
| `GET /jobs/{id}/execution` | read | Plan, live task records and the consolidated result |
| `POST /jobs/{id}/cancel` | process | Cooperative cancellation (audited `job.cancel`) |

## Measured (2026-12-22, this laptop, synthetic video survey, 40 s, 640 × 360, test-double detections)

| max_workers | Wall time (s) |
|---|---|
| 1 | 11.5 (first run, cold); 9.1 |
| 2 | 9.3; 9.3 |
| 3 | 9.0; 9.3 |

Parallelism gives **no meaningful speed-up** on this survey. Width measurement (about 7.7 s) is on the critical path,
and the other tasks are short. With the real CPU detector (180 s, M21), detection would dominate, and it cannot
overlap another large model anyway. The default therefore stays at 1.

## Tests (`tests/test_orchestration.py`, executed 2026-12-22): 8 passed

* GNSS + IMU only;
* complete survey;
* missing model;
* mismatched calibration (resolution);
* forged and re-ordered plans rejected;
* target closure;
* partial execution with reasons;
* failure with retry;
* timeout;
* interrupted processing resumed from the checkpoint (restored tasks not executed again);
* parallelism without two large models at once;
* the backend: plan endpoint, execution status, partial job, cancellation of queued and running jobs.

## Behaviour changes from M14–M21

* Damage and asset model directories are now verified (card, kind, weights hash) before detection is dispatched.
  Previously an invalid directory failed inside the engine.
* Calibration mismatches (resolution, wrong device) block visual tasks.
* Stage reasons now start with `skipped:` (not applicable), `blocked:` (missing input) or `cancelled:`.
* A failed stage blocks only its dependants: independent stages still run, and the job still fails and is retried.
