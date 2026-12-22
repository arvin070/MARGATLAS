# Multi-agent upgrade: pre-implementation baseline (2026-12-22)

This records the state of the repository **before** any work on the hybrid multi-agent layer. No agent code
exists yet. Everything below was inspected or executed on the development laptop on 2026-12-22, at commit
`39da05c` (`main`, same as `origin/main`; GitHub Actions run 50638157040 on this commit: success).

## 1. Hardware and runtime (measured, not assumed)

| Item | Brief | Measured |
|---|---|---|
| GPU | RTX 3050 | NVIDIA GeForce RTX 3050 **6 GB** Laptop GPU, driver 620.85.02, 5.8 GiB free at idle |
| RAM | 12 GB | 15 GiB total, about 9 GiB available with the desktop running. Plan for the brief's 12 GB. |
| CPU | — | 12 logical cores |
| OS | EndeavourOS | EndeavourOS, Linux 7.3.8-arch1-1 |
| Python env | — | uv 0.13.15, Python 3.12. The locked `vision` extra installs **CPU-only** torch 2.16.0 (`torch.cuda.is_available()` = False). GPU training used the separate `vision-cuda` extra (M06). |
| Ollama | optional | 0.40.22 running locally; models `qwen3:8b` and `qwen3-fast:8b` (5.2 GB each). The M20 interpreter forces CPU (`num_gpu 0`). |
| PostgreSQL | — | `initdb` / `pg_ctl` present (PostgreSQL 18). **PostGIS not installed** locally; tested only in CI. |
| Docker | — | installed, daemon **inactive**. The Compose stack has never been run. |
| Android | — | JDK 21 and the SDK are present. No device or emulator was attached today. |

The 6 GB of VRAM hold roughly one 8B Q4 model *or* the ResNet50-FPN damage detector at a time, not both. The
existing pipeline runs its stages one after another for that reason, and any agent layer must keep that.

## 2. Test baseline (executed 2026-12-22)

| Gate | Command | Result | Time |
|---|---|---|---|
| Lint, format, schema drift, fixture reproducibility, valid fixture | `scripts/check.sh` (first steps) | all clean | — |
| Python tests | `uv run pytest` (inside `check.sh`) | **357 passed, 1 skipped**, 211 warnings | 2 min 19 s |
| Skipped test | `tests/test_backend.py:372` | PostGIS extension not installed locally. It passed in CI run 50632308495. | — |
| Dashboard | `scripts/check_dashboard.sh` | typecheck clean; **41** unit tests passed; build OK; **13** integration tests passed against a live API + PostgreSQL | — |
| Whole gate | `scripts/check.sh` | ALL CHECKS PASSED | 2 min 36 s |
| Android | `scripts/check_mobile.sh`, then the JVM tests forced to re-run (`cleanTestDebugUnitTest testDebugUnitTest`) | APK build OK; **18** JVM unit tests run, 0 failed; 2 Kotlin-written packages VALID in the Python validator | — |
| Android instrumented | — | **not run**: no device or emulator attached | — |

Warnings are numerical (`RuntimeWarning` from NumPy in the width and calibration code on synthetic edge cases),
not failures. They are unchanged from M20.

## 3. The 11-stage processing pipeline (`processing/src/margatlas/backend/pipeline.py`)

The stages run strictly in sequence. Each records `ran`, `reused`, `skipped` (with a reason) or `failed`. A skipped
stage produces nothing, and later stages run with what exists.

| # | Stage | Module | Prerequisites | Latest synthetic demo (`examples/exports/processing_stages.json`) | Ever executed inside the pipeline? |
|---|---|---|---|---|---|
| 1 | ingest | M03 | package | **ran** | yes (synthetic) |
| 2 | align | M04 | ingest | **ran** | yes (synthetic) |
| 3 | orient | M05 | mount calibration | skipped: no mount calibration registered | yes, MVP readiness run 2026-12-20 (synthetic calibration) |
| 4 | motion | M11 | align (IMU) | **ran** | yes (synthetic) |
| 5 | width | M08 | device + mount calibration, orient run, video | skipped | yes, MVP readiness run (synthetic render) |
| 6 | damage_detection | M06 | damage model dir, video | skipped: no model configured | yes, MVP readiness run (model `rddfrcnn-6c7e7729eeac`, CPU). It returned **0 detections** on the synthetic video. |
| 7 | asset_detection | M07 | asset model dir, video | skipped: no asset model | **never**: no asset model exists, and no asset class is validated |
| 8 | tracking | M09 | detection runs with ≥ 1 detection, calibrations | skipped | **never through `run_pipeline`** with a detection; `track_survey` runs end to end in module tests on synthetic packages with injected synthetic detection runs |
| 9 | geolocation | M10 | tracking run | skipped | **never through `run_pipeline`**; `locate_survey` runs end to end in module tests (synthetic packages, injected detections) |
| 10 | hazards | M12 | align (+ optional positioning, motion, width) | **ran** (motion evidence only) | yes (synthetic) |
| 11 | assessment | M13 | hazards | **ran** | yes (synthetic) |

**The latest demonstrated survey ran 5 stages and skipped 6.** None of the 6 skipped stages counts as validated for
that survey. Across all runs, stages 7 to 9 have never processed a detection inside `run_pipeline`: the only full run with a model (MVP readiness, 2026-12-20) detected nothing, so tracking and geolocation were skipped. No stage
has been validated on field data (no field survey exists, see STATUS M19 blockers).

Reasons the demo skipped them, and what would unblock each:

| Missing input | Unblocks | Where it comes from |
|---|---|---|
| Device calibration (checkerboard video) and mount calibration (ground board, tape height) | orient, width, tracking, geolocation | OPERATOR_GUIDE §2. The phone does not produce `calibration.json` yet. |
| Damage model directory | damage_detection | trained locally, `~/margatlas-data/models/rddfrcnn-*` (3 models; weights not in git) |
| Asset model | asset_detection | needs labelled roadside-asset data, and none exists |
| Video with visible defects | tracking, geolocation | a real or synthetic video in which the detector actually fires |

## 4. Working, incomplete and missing

**Working and tested (synthetic or public-dataset evidence only):** M01 contracts and validator; M02 app
(emulator only); M03 to M13 processing modules; M14 backend, job queue, roles and audit; M15 dashboard; M16 exports;
M17 history; M18 evaluation, redaction and security; M19 release tooling; M20 CoWorker (8 read-only tools, rule and
optional local LLM interpreter, grounding check).

**Incomplete or below target:**
* M06 detector below its provisional targets (RDD2022 test precision 0.58 / recall 0.48);
* M07 has no validated class and no asset model;
* the face / plate detector layer is inactive (opencv 5.1 has no `CascadeClassifier`);
* the CoWorker answers one tool per question; multi-step questions are unsupported;
* the context layer holds no school or bus-stop data from an authorised source.

**Placeholders found by search:** none in executable paths. The only hits are an abstract `View.project` interface
method (`tracking/tracker.py`, implemented by the pipeline and the simulation), a commented synthetic ellipsoidal
height in the synthetic generator, and two HTML input `placeholder` attributes in the dashboard.

**Not exercised in this environment:** PostGIS (CI only), Docker Compose, the Android instrumented tests (no
device today), real phones, field data.

## 5. What exists that an agent layer can reuse

| Need | Existing implementation |
|---|---|
| Stage orchestration with skip reasons, reuse and resume | `backend/pipeline.py` (`run_pipeline`, `StageFailed`, deterministic run ids) |
| Durable task queue | `backend/jobs.py`: row-locked jobs, leases, retries, stale-lease recovery |
| Controlled tool execution | `coworker/tools.py`: allow-list, access filtering by visible surveys |
| Optional local LLM, schema-validated, with rule fallback | `coworker/interpret.py` (`OllamaInterpreter`, `RuleInterpreter`, `guard`) |
| Grounding and citations | `coworker/answer.py` |
| Human approval and audit | append-only review events, recommendation approval, audit log (M14 / M15) |
| Evidence labels and honest metrics | `evaluation/framework.py` (synthetic / public_dataset / system_measurement / field) |

`docs/ARCHITECTURE.md` currently states *"No queues, agents, SLAM or 3D reconstruction"* as a design decision. The
multi-agent upgrade revisits the "agents" part of that decision only. The no-SLAM / no-3D and sequential-stage
constraints stay.

## 6. Open input needed before the first agent module

The brief asks for **14 coordinated agents**; a draft roster is in [AGENTS_PROPOSAL.md](AGENTS_PROPOSAL.md). The
implementation therefore stops here, at the baseline, until the module specification is given.
