# MARGATLAS — final implementation status (M01–M27, 2026-12-22)

## Classification used

| Class | Meaning |
|---|---|
| IMPLEMENTED | code exists and its tests pass; no evaluation on representative data |
| SYNTHETICALLY TESTED | evaluated or demonstrated on synthetic data with known truth (simulators, synthetic packages, emulator) |
| REAL-DATA TESTED | evaluated on real-world data that is not a MARGATLAS field survey (a public dataset) |
| FIELD VALIDATED | evaluated against independent references from an authorised MARGATLAS pilot survey |
| BLOCKED | cannot be done or verified until a named prerequisite exists |
| PLANNED | not implemented |

**No component is FIELD VALIDATED.** There has been no pilot survey ([FIELD_SURVEY_REPORT.md](FIELD_SURVEY_REPORT.md)).

## Components

| Component | Status | Evidence / blocker |
|---|---|---|
| M01 contracts, package validator, fixtures | SYNTHETICALLY TESTED | 52 JSON Schemas; invalid-package suite |
| M02 Android capture app | SYNTHETICALLY TESTED (emulator) | real-device capture, battery and thermal behaviour BLOCKED (no phone) |
| M03 ingest and time synchronisation | SYNTHETICALLY TESTED | real phone timing BLOCKED |
| M04 alignment, length, chainage | SYNTHETICALLY TESTED | length 0.09–1.19 % (10.4 % on a dropout arc) |
| M05 calibration and orientation | SYNTHETICALLY TESTED | validated phone / mount calibration BLOCKED |
| M06 road-damage detection | REAL-DATA TESTED (RDD2022) | P 0.58 / R 0.48, below target; phone footage BLOCKED |
| M07 roadside assets | BLOCKED | no labelled asset data, so no model |
| M08 width | SYNTHETICALLY TESTED | MAE 0.096 m on synthetic renders; 0 measured widths on synthetic package video |
| M09 tracking | SYNTHETICALLY TESTED | in the e2e job only on test-double detections |
| M10 offset-corrected geolocation | SYNTHETICALLY TESTED | 1.69 / 3.50 m synthetic |
| M11 motion / vibration | SYNTHETICALLY TESTED | rough-surface recall speed-sensitive |
| M12 hazard fusion | SYNTHETICALLY TESTED | precision 0.81–0.91 synthetic |
| M13 assessment and recommendations | SYNTHETICALLY TESTED | rules not field-validated; edge / shoulder rules fire on featureless synthetic video |
| M14 backend, job queue, roles, audit | SYNTHETICALLY TESTED | PostgreSQL locally and PostGIS in CI; Docker Compose never run (daemon inactive); calibration-link bug fixed in M27 |
| M15 GIS dashboard | SYNTHETICALLY TESTED | 45 unit + 14 integration tests |
| M16 GIS export and reports | SYNTHETICALLY TESTED | e2e: GeoJSON / KML / KMZ read back with GDAL, PDF with pypdf, one database fingerprint |
| M17 history | SYNTHETICALLY TESTED | two synthetic surveys of one road |
| M18 evaluation, privacy, security | SYNTHETICALLY TESTED | face / plate detector layer inactive (opencv 5.1) |
| M19 deployment and release | IMPLEMENTED | clean-ZIP reproduction done in M19; Docker not run |
| M20 CoWorker | SYNTHETICALLY TESTED | rules 0.29 vs local Qwen3 1.00 on held-out paraphrases; no engineer usability test |
| M21 agent framework | SYNTHETICALLY TESTED | 14 agents; see the audit below |
| M22 orchestrator | SYNTHETICALLY TESTED | the backend job runs through it; parity with the pre-M22 pipeline (identical run ids) |
| M23 shared intelligence | SYNTHETICALLY TESTED | six-agent workflow traceable to video frames |
| M24 evidence verification | SYNTHETICALLY TESTED | the field evaluation reports "not evaluated: no references" |
| M25 road-safety indicators, Tamil | SYNTHETICALLY TESTED | Tamil wording unreviewed; uncalibrated weights |
| M26 observability | SYNTHETICALLY TESTED | the CUDA path is not executed (CPU-only torch) |
| M27 end-to-end workflow | SYNTHETICALLY TESTED | [e2e report](e2e/2026-12-22/e2e_report.json); field survey BLOCKED |
| Team member names and roles | BLOCKED | not provided to the assistant |
| Release keystore, store publishing, TLS, backups, external security review | PLANNED | — |

## Agent role audit (M27 end-to-end run, 2026-12-22, two synthetic surveys)

Survey 1 used the real damage model; survey 2's detector output was a labelled test double. An agent counts as
working only if its tools actually ran. The "Control Centre" column is the dashboard's own tier, which counts only
stored processing jobs.

| # | Agent | Role performed (tool execution in the run) | Status | Control Centre |
|---|---|---|---|---|
| 1 | Master Survey Orchestrator | planned and dispatched both jobs (31 agent tasks with telemetry); no tools of its own | SYNTHETICALLY TESTED | registered only (it has no tasks of its own; not counted) |
| 2 | Computer Vision | `track_objects`: survey 2 COMPLETED (test-double detections); survey 1 SKIPPED (0 real detections) | SYNTHETICALLY TESTED | operational |
| 3 | Road Geometry | `measure_width` COMPLETED on both (synthetic video gives no measured widths) | SYNTHETICALLY TESTED | operational |
| 4 | Sensor Fusion | `ingest_survey`, `align_survey`, `orient_survey` on both | SYNTHETICALLY TESTED | operational |
| 5 | Geospatial Intelligence | `locate_objects`: survey 2 COMPLETED; survey 1 BLOCKED (no track) | SYNTHETICALLY TESTED | operational |
| 6 | Road Damage | `detect_damage`: survey 1 the **real model** (0 detections, about 3 min on CPU); survey 2 a test double | REAL-DATA TESTED model, synthetic input | operational |
| 7 | Infrastructure Asset | **never executed**: BLOCKED (no asset model) | BLOCKED | registered only |
| 8 | Evidence Verification | `validate_package`, `verify_records`, `verify_evidence`, `verify_hazards` on both | SYNTHETICALLY TESTED | operational |
| 9 | Uncertainty Assessment | `summarise_uncertainty` on both (caution flags → review) | SYNTHETICALLY TESTED | operational |
| 10 | Road Condition Analysis | `motion_survey`, `fuse_hazards` on both | SYNTHETICALLY TESTED | operational |
| 11 | Historical Monitoring | `history_candidates`, `compare_surveys` COMPLETED on request (survey 2 vs survey 1) | SYNTHETICALLY TESTED | registered only (on-request runs are not stored jobs) |
| 12 | Maintenance Planning | `assess_hazards` on both (recommendations pending review) | SYNTHETICALLY TESTED | operational |
| 13 | Report Generation | `export_survey` × 5 formats on request (drafts → REVIEW_REQUIRED) | SYNTHETICALLY TESTED | registered only (on request) |
| 14 | AI Government CoWorker | `coworker_ask` on request, plus 9 API questions: 7 answered with citations (6 English, 1 Tamil), 2 refused (crash probability, approval) | SYNTHETICALLY TESTED | registered only (on request) |

13 of the 14 agents executed their declared tools in the run. The Infrastructure Asset Agent is BLOCKED.

## The M27 workflow on this laptop (e2e run: all 12 steps ok, 3 min 42 s wall)

| Step of the brief | What ran | Result |
|---|---|---|
| Android Survey Application | **BLOCKED**: no phone; synthetic packages in the app's contract format | — |
| Survey data import | upload with checksum and M01 validation | 2 surveys validated |
| Master Survey Orchestrator | dry-run plan, then two worker jobs | 14 tasks planned; reasons for every blocked task |
| Camera, GNSS, IMU processing | ingest, align, orient, motion | completed on both surveys |
| Road geometry and width | width | ran; no measured width on synthetic video |
| Damage and asset detection | real model (survey 1): 0 detections; test double (survey 2); assets BLOCKED | partial |
| Object tracking, geospatial localisation | survey 2 only (test-double input) | completed |
| Evidence verification, uncertainty | both surveys | records produced; review required |
| Road condition, maintenance planning | M11 / M12 / M13, M25 safety report | 11 screening items; recommendations pending engineer approval |
| Historical comparison | survey 2 vs survey 1 | completed |
| GIS dashboard | API endpoints the dashboard uses; 9 of 14 agents operational | ok |
| AI CoWorker | 9 questions | cited answers; 2 refusals; abstention where no context data exists |
| GIS and report export | GeoJSON (882 features), KML / KMZ (6 layers via GDAL), HTML, PDF (17 pages) | one fingerprint; marked SYNTHETIC |
| Human engineering review | viewer refused (403); engineer confirmed (201) | the model verdict stays separate from the engineer status |

## Test suites (final run 2026-12-22): see STATUS.md, M27
