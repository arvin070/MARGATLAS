# MARGATLAS — final project audit (M01–M27)

**Audit date:** 2026-12-22, on the development laptop (EndeavourOS; 12 cores; 15.3 GiB RAM; RTX 3050 6 GB laptop GPU;
CPU-only torch build), at commit `2ec237e` (= `origin/main`). No feature was added during the audit.

**Evidence rule:** every result below is labelled.
* *Executed today*: run during this audit.
* *Measured earlier*: run on 2026-12-20 / 22 by the cited script, with the same code unless stated.
* *Synthetic*: MARGATLAS simulators or synthetic packages.
* *Public dataset*: RDD2022.

**No real-world MARGATLAS result exists**: there has been no field survey.

## 1. Executive summary

* **The software works end to end** on this laptop, on synthetic data:
  * upload → Master Survey Orchestrator → 14 agents → verification → road-safety indicators → dashboard →
    CoWorker → GIS / PDF exports, with engineer review kept separate;
  * all test suites pass, locally and in CI.
* **Nothing is field validated.** The authorised pilot survey, real phone recordings, validated calibrations and
  reference measurements do not exist ([FIELD_SURVEY_REPORT.md](FIELD_SURVEY_REPORT.md)).
* **Weakest links:**
  * the damage detector is below target on RDD2022 and detects nothing on synthetic package frames;
  * there is no asset model;
  * width measurement produced **0** measured widths on synthetic package video (it works only on synthetic
    *rendered* roads);
  * the GPU is unused.
* **The audit found one security issue for shared deployment:** arbitrary server paths were accepted as model
  directories (§8, F1). **Fixed after the audit** (2026-12-22): models are named by registered id only.

## 2. Architecture

```
 Android capture app (Kotlin, emulator-tested only) ──► checksummed survey package (contracts v0.1.0, 52 schemas)
                                                              │ upload (role: surveyor/analyst/admin)
                                                              ▼
 FastAPI backend ── PostgreSQL (+PostGIS in CI) ── job queue (leases, retries) ── audit log, append-only reviews
        │ worker
        ▼
 Master Survey Orchestrator (validated task graph, plan → dispatch → checkpoints → SurveyResult, telemetry)
   sensor_fusion: ingest ─► align ─► orient ──────────────┐
   road_condition_analysis: motion                        │
   road_geometry: width  ◄── calibration + video          │      resources: one large model at a time,
   road_damage / infrastructure_asset: detection          │      CPU fallback, RAM-bounded workers
   computer_vision: tracking ─► geospatial_intelligence: geolocation
   road_condition_analysis: hazards ─► maintenance_planning: assessment
   evidence_verification: hazard_verification + integrity · uncertainty_assessment
        │ shared survey context + typed message bus (PostgreSQL / SQLite; lineage, write scopes, replay)
        ▼
 On request: historical_monitoring (M17) · report_generation (M16) · government_coworker (M20/M25, rules or local LLM)
        ▼
 React/MapLibre dashboard: map, review, priorities, road safety, history, CoWorker, Agent Control Centre, downloads
 Exports: GeoJSON · KML · KMZ · HTML · PDF (one database snapshot, fingerprint, imagery redacted)
```

## 3. Module-wise implementation status

Classes: IMPLEMENTED / SYNTHETICALLY TESTED / REAL-DATA TESTED (a public dataset; not MARGATLAS data) / FIELD
VALIDATED / BLOCKED / PLANNED. Full table with the evidence: [FINAL_STATUS.md](FINAL_STATUS.md).

| Module | Status | Audit observation |
|---|---|---|
| M01 contracts / validator | SYNTHETICALLY TESTED | 52 schemas, no drift (executed today) |
| M02 Android app | SYNTHETICALLY TESTED (emulator) | clean `assembleDebug` today: SHA-256 `d738d01a…` (identical to the M19 release APK, so the build is reproducible); 18 JVM tests passed; instrumented tests not run (no device) |
| M03 ingest | SYNTHETICALLY TESTED | — |
| M04 alignment | SYNTHETICALLY TESTED | — |
| M05 calibration / orientation | SYNTHETICALLY TESTED | calibrations used are synthetic (nominal intrinsics, scale unverified) |
| M06 damage detection | REAL-DATA TESTED (RDD2022) | 3 models configured (§6); below target |
| M07 assets | BLOCKED | no model, no labelled data |
| M08 width | SYNTHETICALLY TESTED | **0 of 870** samples measured in the e2e run (§7) |
| M09 tracking | SYNTHETICALLY TESTED | runs in the backend only on test-double detections |
| M10 geolocation | SYNTHETICALLY TESTED | integrated error measured today (§7) |
| M11 motion | SYNTHETICALLY TESTED | — |
| M12 hazard fusion | SYNTHETICALLY TESTED | — |
| M13 assessment | SYNTHETICALLY TESTED | finding F4 fixed after the audit (in M25 ranking) |
| M14 backend | SYNTHETICALLY TESTED | calibration-link bug fixed in M27; security finding F1 fixed after the audit |
| M15 dashboard | SYNTHETICALLY TESTED | started and used in the browser today (§5) |
| M16 exports | SYNTHETICALLY TESTED | verified by reading back (§7) |
| M17 history | SYNTHETICALLY TESTED | — |
| M18 evaluation / privacy / security | SYNTHETICALLY TESTED | face / plate detector inactive |
| M19 deployment / release | IMPLEMENTED | Docker Compose never run |
| M20 CoWorker | SYNTHETICALLY TESTED | asked live today (§5) |
| M21–M23 agents, orchestration, messaging | SYNTHETICALLY TESTED | §4 |
| M24 verification | SYNTHETICALLY TESTED | field evaluation: not run (no references) |
| M25 road-safety indicators | SYNTHETICALLY TESTED | finding F4 fixed after the audit; Tamil unreviewed |
| M26 observability | SYNTHETICALLY TESTED | Control Centre and health used live today |
| M27 integration | SYNTHETICALLY TESTED | field pilot BLOCKED |

**Placeholders:** the search over `processing/src`, `frontend/src` and `mobile/app/src` finds only an abstract
interface method (`tracking/tracker.py`, implemented by its users) and a commented synthetic ellipsoidal height in the
synthetic-package generator. Neither is a stub in a production path.

**Hardcoded values:**
* No credentials in code. Demo passwords are generated per run (`scripts/dashboard_stack.py`, `secrets.token_urlsafe`).
  `deploy/.env.example` contains `change-me-long-random`.
* Hardcoded **design constants**, documented but uncalibrated: M24 thresholds (score 0.5, 95 % radius 10 m), M25
  weights, the M23 motion window, and the M26 2 GiB-per-task budget.
* Test hooks (`fail_at_stage`) are refused unless `MARGATLAS_ALLOW_TEST_HOOKS=1`.
* Test doubles and synthetic seeds exist only in `tests/` and `scripts/`.

## 4. Agent-wise operational status (the 14 agents)

Two views, both measured:
* **(a) The e2e run** (2026-12-22, `docs/e2e/2026-12-22/e2e_report.json`): an agent counts as executed if its tools ran.
* **(b) The live demo stack started today** (`scripts/demo.sh`, two synthetic sensors-only surveys): the Agent
  Control Centre's own tiers.

| # | Agent | (a) e2e run: tools executed | (b) Control Centre today | Field validated |
|---|---|---|---|---|
| 1 | Master Survey Orchestrator | planned / dispatched 2 jobs, 31 tasks | registered only (it has no task of its own; not counted) | no |
| 2 | Computer Vision | `track_objects` (test-double input) | registered only (no video in demo data) | no |
| 3 | Road Geometry | `measure_width` (0 widths measured) | registered only (no video) | no |
| 4 | Sensor Fusion | `ingest_survey`, `align_survey`, `orient_survey` | **operational** (4 tasks) | no |
| 5 | Geospatial Intelligence | `locate_objects` (test-double input) | registered only (no video) | no |
| 6 | Road Damage | `detect_damage`: real model (0 detections) and a test double | registered only (no video) | no |
| 7 | Infrastructure Asset | **none** (BLOCKED: no asset model) | registered only | no |
| 8 | Evidence Verification | `validate_package`, `verify_records`, `verify_evidence`, `verify_hazards` | **operational** | no |
| 9 | Uncertainty Assessment | `summarise_uncertainty` | **operational** | no |
| 10 | Road Condition Analysis | `motion_survey`, `fuse_hazards` | **operational** | no |
| 11 | Historical Monitoring | `history_candidates`, `compare_surveys` (on request) | registered only (on-request runs are not stored jobs) | no |
| 12 | Maintenance Planning | `assess_hazards` | **operational** | no |
| 13 | Report Generation | `export_survey` × 5 (on request) | registered only (on request) | no |
| 14 | AI Government CoWorker | `coworker_ask` (on request) + API questions | registered only (on request; it answered live today) | no |

* **Registered:** 14.
* **Executed their tools in the e2e run:** 13 (all except the Infrastructure Asset Agent).
* **Operational in today's demo stack:** 5. After the demo fix (2026-12-23, `scripts/demo.sh` with `--seed-video`):
  **9**. Computer Vision, Road Geometry, Geospatial Intelligence and Road Damage now run on the synthetic video
  survey; the Road Damage input there is a labelled test double, not a model result.
* **Field validated:** 0.

**Inter-agent communication:**
* e2e run: 2 defect candidates → 12 typed messages through the six-agent workflow → 2 engineer review requests;
  0 duplicates, rejections or missing information; 2 M24 verification records shared.
* Tests cover duplicates, out-of-order messages, incompatible schemas, cross-survey isolation and replay after a
  crash (`tests/test_messaging.py`, 9 passed today).
* In today's sensors-only demo data there were no defect candidates, so no workflow messages.

## 5. Executed today: tests, stack, dashboard

| Check | Result |
|---|---|
| GitHub Actions on `2ec237e` (run 51096512852) | **success**: processing **418 passed, 0 skipped** (PostGIS installed); dashboard 45 unit + 14 integration; mobile: APK build + 18 JVM tests |
| Local `scripts/check.sh` | lint, format, 52 schemas, fixtures; **417 passed, 1 skipped** (PostGIS not installed locally); dashboard typecheck, **45** unit, build, **14** integration (4 min 2 s) |
| Local `scripts/check_mobile.sh` + clean `assembleDebug` | 18 JVM tests run, 0 failed; 2 Kotlin-written packages VALID; APK rebuilt from clean (30 s); instrumented tests not run (no device) |
| Backend + dashboard (`scripts/demo.sh`) | started; `/health` ok; dashboard served at `/app/` |
| Dashboard in the browser (engineer) | Agent Control Centre showed 14 registered / 5 operational / 0 field validated, health (warn: torch has no CUDA), dependency graph, 8 completed and 6 blocked / skipped tasks with reasons, timeline, per-task resources, 2 review requests. Road safety page rendered with factor explanations. |
| CoWorker live | "Why was this road assigned a high inspection priority?" → `explain_priority`; cited factor contributions from stored records |
| Python test files (pytest collection) | 32 files (31 in `processing/tests`, 1 in `tests/contracts`), 418 tests |

## 6. Model configuration (inspected today)

| Model | Backbone | Size | Card status | Evaluations stored |
|---|---|---|---|---|
| `rddfrcnn-6c7e7729eeac` (used) | Faster R-CNN ResNet50-FPN v2 | 165.4 MiB | evaluated_on_rdd2022 | val, test, India, Czech, China motorbike, India train sample |
| `rddfrcnn-4ddba8d46fa5` | MobileNetV3-FPN | 72.5 MiB | evaluated_on_rdd2022 | same |
| `rddfrcnn-681cfa5f70f0` | MobileNetV3-FPN | 72.5 MiB | evaluated_on_rdd2022 | same |
| Asset model | — | — | **none** | — |

* Weights are kept outside git (`~/margatlas-data/models`) and verified against the card's SHA-256 before use.
* The only dataset present is RDD2022.

## 7. Pipeline, width, geolocation, exports

**The 11-stage pipeline in the e2e run** (2026-12-22, same code):

| Stage | Survey 1 (real model) | Survey 2 (test-double detections) |
|---|---|---|
| ingest, align, orient, motion | completed | completed |
| width | completed, **0 of 870 measured** | completed, 0 measured |
| damage_detection | completed: 0 detections (180–187 s CPU) | completed (test double) |
| asset_detection | **BLOCKED**: no asset model | **BLOCKED** |
| tracking | **SKIPPED**: no detections | completed |
| geolocation | **BLOCKED**: no track | completed |
| hazards, assessment | completed / review required | completed / review required |

Plus hazard verification, evidence integrity and uncertainty: completed on both surveys.

* **Why the width count is 0:** the rejection codes of the 870 samples are boundary_discontinuity 454,
  geometry_inconsistent 202, steep_slope_or_pitch_change 135, edge_out_of_view 56, poor_segmentation 23. The
  synthetic package video is an ffmpeg test pattern, not a road, so the method correctly refuses. A width measured
  through the full system on road-like video has **never** been demonstrated. M08's 0.096 m MAE comes from its
  separate synthetic road renderer.
* **Geolocation, integrated chain** (executed today; synthetic packages; test-double detections of potholes placed 14
  m ahead):
  * 6 objects over 3 seeds: errors 0.75, 1.16, 1.23, 1.39, 4.07 and 4.36 m (**median 1.31 m**);
  * **all 6 inside their reported 95 % radius** (4.8–6.4 m);
  * the phone's own geotag was 15.9–21.1 m from the object.
  * This is synthetic evidence only.
* **Exports** (e2e run): GeoJSON 882 features; KML / KMZ read by GDAL (6 layers); HTML; PDF of 17 pages marked
  SYNTHETIC. All carry the same database fingerprint.

## 8. Security review

| # | Finding | Severity | Status |
|---|---|---|---|
| F1 | `GET /surveys/{id}/plan` (any role with `read`) and `POST /surveys/{id}/process` (process roles) accept **arbitrary server paths** in `damage_model_dir` / `asset_model_dir`. The planner then reads `model_card.json` there and SHA-256-hashes `model.pt`. This allows filesystem probing (the existence and kind of files are revealed in reasons) and a CPU / disk denial of service by hashing a large file. The weights load uses `torch.load(weights_only=True)`. | **High** for shared deployment | **fixed after the audit** (see §8.1) |
| F2 | Dev-only dependency: `parse5` / `jsdom` (dashboard unit-test environment), 2 high-severity advisories (`npm audit`) | Low (not in the production bundle: `npm audit --omit=dev` finds 0) | open |
| F3 | Python dependency audit **not re-run** today (`pip-audit` is not installed; installing it needs a download). Last run (M18, 2026-12-20): 0 known vulnerabilities in 184 locked packages; the CPU torch builds were not auditable. | — | re-run before release |
| — | **Present and verified:** role matrix incl. the new `agent_health`; survey visibility on every survey endpoint (outsider → 404, tested); per-agent tool allow-lists; append-only reviews, audit log, shared records and messages (database trigger); redacted logs (tested); evidence paths sandboxed to the package (tested); login lockout (5 per user, 20 per client in 15 min); security headers (CSP, X-Frame-Options); tokens in `sessionStorage`, 12 h TTL; API docs off by default; CoWorker prompt-injection guard; test hooks gated | — | — |
| — | **Missing for production:** TLS, MFA / SSO, backups and restore tests, external penetration test, secrets management, data-retention policy | — | PLANNED |
| F5 | Flaky test `test_orchestration.py::test_bounded_parallelism_never_loads_two_large_models_at_once` (timing-dependent: it sleeps 0.4 s per task and asserts overlap). It failed in 1 of 3 full-suite runs after the F1 fix and once on the pre-fix code; it passed in 18 isolated runs (6 of them 4-way parallel) and in 2 whole-module runs. Not caused by F1; cause not isolated. | Low (test reliability; CI was green) | open |

### 8.1 F1 fix (after the audit, 2026-12-22)

* **What changed:** `backend/model_store.py`.
  * Models are named by **registered id**: `damage_model` / `asset_model`, which must be one path component
    (`[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`, no `..`).
  * The id is resolved inside the model root (`MARGATLAS_MODEL_ROOT`, default `<data_dir>/models`), which only the
    operator fills. A directory counts only if it holds `model_card.json`.
  * `GET /surveys/{id}/plan` now needs `process` (it hashes weights); `GET /models` (process) lists the ids.
* **Refusals:**
  * malformed ids → 422;
  * unknown ids → 404, with no path in the message;
  * the old `damage_model_dir` / `asset_model_dir` → 400 (plan) / 422 (process: unknown fields are refused);
  * a queued job stored with an old path fails permanently in the worker without the path being read.
* **Tests:** `tests/test_model_registry.py`, 14 tests (12 malformed ids, resolve / list, and one API test covering
  roles, paths, unknown ids, a registered id end to end and a legacy job).
* **Executed:** full Python suite **431 passed, 1 skipped** (PostGIS) in 240 s; one other run had F5 fail.
  `ruff check` and `ruff format --check` clean. Dashboard and Android are unchanged and were not re-run.
* **Not re-run:** the e2e demonstration (`scripts/e2e_demo.py`, now using the id) and CI.

## 9. Performance (measured; CPU only; synthetic input)

| Workload | Latency | Peak process memory | Source |
|---|---|---|---|
| Sensors only, 180 s / 1.33 km | 2.0 s/km | 231 MiB | M26 benchmark |
| Video 640 × 360 + width, 60 s | 38.4 s/km | 313 MiB | M26 benchmark |
| Video + real damage model, 40 s | 875 s/km (about 6.9 CPU cores during detection) | 1,296 MiB | M26 benchmark |
| e2e: survey with the real model (full job) | 186.8 s | — | M27 e2e |
| Today's demo jobs (sensors-only, 90 s) | 1.2 s for 8 tasks | 292.6 MiB | Control Centre telemetry |
| GPU memory | 0 MiB (no CUDA context); device idle 37 MiB used of 6,144 | — | nvidia-smi today |
| Orchestration overhead | 0.04–1.9 s per job | — | M26 |
| Reliability under injected faults | 20 runs: 0 crashes, 24 tasks recovered by retry, 4 failed safely | — | M26 |

* Disk: 5.2 GiB free on this laptop (health check threshold 5 GiB). A 1 km survey with real video needs more; this
  has not been measured.

## 10. Known bugs and limitations

**Open (found or confirmed in this audit):**
* **F4. Priority of unconfirmed vibration candidates** — **fixed after the audit** (2026-12-22). IMU-only pothole
  candidates got M13 severity "high" and the full M25 category weight, so they ranked P2 (observed live: scores 51–55)
  although M24 classifies them `vibration_only_unconfirmed`.
  * The fix (M25 configuration 1.1.0) adds a named negative factor, `unconfirmed_evidence`, that removes half of the
    category and severity weight (−20 with the defaults) until an engineer confirms the record.
  * By the same arithmetic those items would now score 31–35 (P3); they have not been re-observed in the live demo.
  * Tests: `test_safety.py`, three new (ranking, engineer confirmation, weight 1 = off, English and Tamil CoWorker
    output with the minus sign, grounded).
  * Executed: `scripts/check.sh` 434 passed, 1 skipped; dashboard 45 + 14 passed.
* ~~**Demo readiness gap.**~~ **Fixed after the audit (2026-12-23).** `scripts/demo.sh` seeded only sensors-only
  surveys, so the live dashboard showed no detection, tracking, geolocation or width, and 9 of 14 agents as
  "registered only". It now also seeds a SYNTHETIC video survey with SYNTHETIC calibrations, whose detector output is
  a labelled TEST DOUBLE (`--seed-video`; see §4 note). Re-run 2026-12-23: 14 registered / **9 operational** / 0 field
  validated. Still registered only: the orchestrator and the three on-request agents (the tier finding below) and the
  Infrastructure Asset Agent (no asset model). The width engine still measured 0 widths (finding above).
* **Width has never measured a width inside the full system** (0 / 870 on synthetic package video).
* The Control Centre's "operational" tier ignores on-request agents and the orchestrator.
* The CoWorker page's example questions do not include the M25 questions.

**Fixed during M21–M27** (regression tests exist):
* the zero-detection pipeline failure (M17 readiness);
* the `.gitignore` hiding Android sources (M19);
* non-deterministic verification run ids (M26);
* calibration registration moving shared calibrations away from earlier surveys (M27);
* the checkpoint restore that defeated the failure-injection test hook (M22).

**Limitations:** [LIMITATIONS.md](LIMITATIONS.md).

## 11. Synthetic versus real-world results

| Kind | What exists |
|---|---|
| Real-world, MARGATLAS field data | **nothing** |
| Real-world, public dataset | M06 on RDD2022: P 0.582 / R 0.479 / F1 0.525, mAP@0.5 0.539; India 0.545 / 0.381 |
| Synthetic (simulators, synthetic packages) | width, length, geolocation, tracking, fusion, verification, safety, history, CoWorker evaluations; this audit's integrated localisation (median 1.31 m) |
| System measurements (this laptop, synthetic input) | latency, memory, reliability, overhead, test results |

## 12. Field validation status

**BLOCKED, with no field result.** What is needed is listed in [FIELD_SURVEY_REPORT.md](FIELD_SURVEY_REPORT.md):
* validated phone and mount calibration;
* an authorised pilot with a hands-free mounted phone;
* tape widths, RTK object positions, wheel or centreline length;
* engineer frame labels;
* battery logging.

The evaluation hooks (`margatlas evaluate --field`, M24 `field_evaluation`) are ready to consume them.

## 13. Hackathon demonstration readiness

| Item | State |
|---|---|
| Reproducible end-to-end run on this laptop | **ready**: `scripts/e2e_demo.py`, 12 / 12 steps, about 4 min, offline |
| Live dashboard | **ready with a gap**: it starts and works, but the demo data has no video (visual chain not visible live) |
| Exports to show (KMZ / GeoJSON / PDF) | **ready**: `examples/e2e/` |
| Two-minute storyboard | **written** ([STORYBOARD.md](STORYBOARD.md)); **not rehearsed**; the MoRTH figures must be checked |
| Android app on a phone | **not ready**: emulator only; show a screenshot |
| Honest disclosure | all screens and exports carry SYNTHETIC labels; the docs state there is no field validation |

## 14. Remaining requirements for government deployment

1. **Field validation:** an authorised pilot on representative roads with independent references; published results
   against provisional targets; acceptance by the road authority's engineers.
2. **Detection:** an India-specific detector trained and evaluated on labelled phone footage; an asset model with
   independent labels; calibrated scores.
3. **Security and compliance:**
   * TLS, SSO / MFA, backups with restore drills, secrets management, an external penetration test;
   * a privacy assessment of road imagery under applicable Indian law, with retention rules and redaction recall
     measured;
   * audit-log retention.
4. **Operations:**
   * hosting approved by the authority (on-premises or an empanelled cloud), the Docker / PostGIS deployment actually
     exercised, a GPU build for throughput (currently about 15 min / km of video on CPU), disk sizing, monitoring and
     alerting;
   * a signed release APK distributed through the authority's device management.
5. **Data:** authorised context layers (schools, bus stops, crossings) with licences; integration with the
   authority's road inventory / GIS and work-order systems.
6. **Governance:** an engineer sign-off workflow for reports; model-change control; native-speaker review of the
   Tamil text; user training and SOPs; accessibility review.

## 15. Prioritised remaining work

| Priority | Work |
|---|---|
| **P0** | Authorised pilot survey with references (FIELD_SURVEY_REPORT); run the field evaluation |
| **P1** | Demo data with a video survey and visible defects, so the live dashboard shows the visual chain |
| **P1** | Review the M13 edge / shoulder rules on real footage |
| **P1** | India phone-footage detector; labelled asset data and an asset model |
| **P2** | GPU build and profiling on the RTX 3050; re-run `pip-audit`; update jsdom (dev) |
| **P2** | Count on-request agents in the Control Centre; add the M25 example questions to the CoWorker page |
| **P3** | Docker Compose run, TLS / backups / SSO, release keystore; team names and roles in the README |
