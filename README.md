# MARGATLAS

**Low-cost smartphone road surveying and road-safety hazard intelligence.** Road Safety Hackathon 2027

> **Honest status (2026-12-22, M27).** The software runs end to end on this laptop: survey package → import →
> Master Survey Orchestrator and 14 agents → verification → road-safety indicators → dashboard → CoWorker → GIS and
> report exports, with engineer review kept separate. Every module is tested. **But no field survey has been carried
> out:** all data in this repository is synthetic or from a public dataset, and is labelled as such. **No component is
> field validated.** The road-damage detector does **not** meet its targets on RDD2022, there is no asset model, and
> the Android app has run only on an emulator. Start with [docs/FINAL_STATUS.md](docs/FINAL_STATUS.md),
> [docs/EVALUATION_M27.md](docs/EVALUATION_M27.md) and [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Hackathon theme and problem

**Theme:** road safety through better road-infrastructure information.

**Problem.** Potholes, broken road edges and shoulders, sudden narrowing, missing pedestrian facilities and
waterlogging are road-safety hazards, especially for two-wheeler riders and pedestrians. Local road agencies find
them late: inspection is manual, slow, expensive and rarely repeated, and the results are seldom located precisely
enough to act on or compare over time. India's official road-crash statistics (MoRTH, *Road Accidents in India*)
record lakhs of crashes and well over a lakh deaths every year. MARGATLAS does not claim to reduce them: it aims to
make the infrastructure part of the problem visible, measurable and reviewable.

## Proposed solution

A phone mounted in an ordinary vehicle records video, GNSS and motion, offline. A laptop then turns each survey into:

* the **road alignment, length and chainage**;
* **carriageway width** (camera geometry, with the IMU correcting mount motion);
* **road defects and roadside assets** (camera detection, tracked and deduplicated across frames, positioned with the
  camera-to-object offset rather than the phone's own position);
* **vibration evidence** from the IMU;
* **fused hazard records**, each with evidence, detection confidence and position uncertainty kept separate.

Documented rules turn these into **inspection priorities and recommendations, which only engineers approve**. A web
dashboard supports review. **GeoJSON / KML / KMZ and PDF reports** carry provenance and a database fingerprint. Repeat
surveys give a **history**, in which a missing detection is never called a repair. A **CoWorker** answers plain-language
questions ("which segments need urgent inspection?") only from the stored records, with a citation for each value;
it cannot approve or change anything.

## System architecture

```
 Android capture app (Kotlin, CameraX, GNSS, IMU, offline)            docs/MOBILE.md
        │  checksummed survey package (.zip, contracts v0.1.0)
        ▼
 FastAPI backend + PostgreSQL/PostGIS + job queue (single machine)     docs/BACKEND.md, docs/DEPLOYMENT.md, docs/API.md
        │  worker → Master Survey Orchestrator (validated task graph, 14 agents)  docs/ORCHESTRATION.md, docs/AGENTS.md
        │  M03 ingest/sync → M04 alignment/chainage → M05 orientation → M11 vibration → M08 width
        │  → M06/M07 detection → M09 tracking → M10 geolocation → M12 hazard fusion → M13 assessment
        │  → M24 verification → integrity + uncertainty; agents share evidence (M23)   docs/MESSAGING.md
        ▼
 Records with evidence, uncertainty, provenance, review status (append-only reviews + audit log)
        │
        ├─ React/MapLibre dashboard: map, chainage strip, evidence, engineer review     docs/DASHBOARD.md
        ├─ M16 GIS export (GeoJSON, KML, KMZ) + HTML/PDF reports                         docs/EXPORTS.md
        ├─ M17 survey history (repeat-survey alignment, conservative matching)          docs/HISTORY.md
        ├─ M18 evaluation framework, privacy redaction, security hardening              docs/EVALUATION.md, docs/SECURITY.md
        ├─ M20 CoWorker: questions → allow-listed read-only tools → cited answers       docs/COWORKER.md
        ├─ M21–M23 agents: 14 deterministic agents, orchestration, shared intelligence  docs/AGENTS.md, ORCHESTRATION.md, MESSAGING.md
        ├─ M24 evidence verification and conflict resolution                           docs/VERIFICATION.md
        ├─ M25 road-safety indicators for two-wheelers and pedestrians (screening)      docs/SAFETY.md
        └─ M26 Agent Control Centre, telemetry, health, redacted logs                 docs/OBSERVABILITY.md
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (module list and design decisions), and
[docs/CONTRACTS.md](docs/CONTRACTS.md) (data contracts and JSON Schemas).

## Setup

```bash
git clone <repository> margatlas && cd margatlas      # or unzip the release ZIP
scripts/setup_endeavouros.sh                          # reports missing tools; --install adds git/uv/ffmpeg (Arch)
cd processing && uv sync --locked --extra vision --extra backend --extra reports && cd ..
cd frontend && npm ci && npm run build && cd ..
scripts/check.sh                                      # full quality gate
scripts/demo.sh                                       # demo stack with three synthetic surveys (one with video) → http://127.0.0.1:8765/app/
```

Requirements: Linux (tested on EndeavourOS), uv 0.13.15, Python 3.12, Node ≥ 20.18, PostgreSQL server binaries,
ffmpeg; and JDK 21+ with the Android SDK for the app. The APK (debug-signed, sideload only) ships next to the release
ZIP. Guides:
* [DEPLOYMENT](docs/DEPLOYMENT.md): native, Docker Compose, PostGIS, frontend, environment templates;
* [OPERATOR_GUIDE](docs/OPERATOR_GUIDE.md): app installation, calibration, survey acquisition;
* [RUNBOOK](docs/RUNBOOK.md): processing and testing commands;
* [MODELS](docs/MODELS.md): model and dataset acquisition and licensing;
* [TROUBLESHOOTING](docs/TROUBLESHOOTING.md);
* [DEMO](docs/DEMO.md) and [STORYBOARD](docs/STORYBOARD.md): reproducible demonstration and the two-minute script;
* [API](docs/API.md): every endpoint with its permission (generated).

Example survey package and GIS exports (synthetic): [examples/](examples/); the M27 end-to-end exports (synthetic survey,
test-double detections): [examples/e2e/](examples/e2e/).

## Data requirements

| Data | Needed for | Source / status |
|---|---|---|
| Survey package: video + GNSS + IMU + manifest | everything | MARGATLAS app (emulator-tested only) |
| Device and mount calibration (checkerboard video, ground images, tape height) | width, object positions | OPERATOR_GUIDE §2; without it those stages are skipped |
| Damage-detection model | defects | trained locally from RDD2022 (CC BY-SA 4.0); weights not distributed (MODELS.md) |
| Labelled roadside-asset images | asset detection | **none yet**: no class validated |
| Independent reference measurements (tape widths, RTK object positions, annotated frames) | field validation | **none yet**: [PILOT_PROTOCOL.md](docs/PILOT_PROTOCOL.md) |
| School, bus-stop and other location layers | context queries | not integrated |

## Costs

* **Software:** MARGATLAS and its dependencies are open source, so there is no licence fee. It runs on one existing
  laptop: no cloud service, no subscription, no data leaving the machine.
* **Measured compute and storage** (this laptop, CPU only, synthetic input; EVALUATION.md):
  * sensors-only processing takes 3 s/km;
  * with video and width, 41 s/km;
  * with CPU damage detection, about 13.5 min/km (peak 1.3 GB RAM);
  * derived outputs take about 20 MiB/km. Raw-video storage per km on a real phone is not yet measured.
* **Hardware and field items:** an Android 8+ phone, a vehicle mount, a laptop, and for validation a steel tape or
  measuring wheel, high-visibility vests and RTK GNSS access. **Prices have not been researched for this
  document:** obtain local quotes. No cost-effectiveness against manual inspection has been measured.

## Actual evaluation results (summary of [docs/EVALUATION_M27.md](docs/EVALUATION_M27.md))

| Measure | Evidence | Result | Target (provisional) |
|---|---|---|---|
| Defect detection precision / recall | RDD2022 test, public images (1,751) | 0.58 / 0.48 (India subset 0.55 / 0.38); mAP@0.5 0.54 | ≥ 0.85 / ≥ 0.80: **not met** |
| Width MAE (coverage) | synthetic renders | 0.096 m (70 %); 0 % coverage with a parked vehicle or low-contrast verge | ≤ 0.30 m: synthetic only |
| Road length error | synthetic tracks | 0.09–1.2 % in 7 cases; 10.4 % with a GNSS dropout on a curve | ≤ 2 %: synthetic only |
| Object position median / 95th percentile | synthetic | 1.69 / 3.50 m (phone geotag: 14.2 / 30.3 m); 95 % radius covers 92–97 % | ≤ 5 m: synthetic only |
| Duplicate rate | synthetic tracking | 3.5 % baseline; 6.7–7.5 % in two stress cases | ≤ 5 %: synthetic only |
| Hazard fusion precision / recall | synthetic | 0.88 precision; potholes driven over 1.0, avoided 0.8, at night 0.5 | — |
| Offline processing | this laptop, network blocked | passed, 0 connection attempts | — |
| CoWorker question routing (held-out paraphrases, 14) | synthetic records | rule interpreter 0.29; local Qwen3 8B (CPU) 1.00; 0 fabricated citations | — |
| M24 verification baselines (camera / IMU / multimodal precision) | synthetic scenario, test-double detections | 1.0 / 0.5 / 1.0 | — |
| Processing latency | this laptop, synthetic input (M26) | 2.0 s/km sensors only; 38.4 s/km with width; 875 s/km with CPU damage detection; peak 1.3 GiB | — |
| Agent orchestration vs original pipeline | this laptop (M27) | identical run ids; failure isolation 6 vs 4 stages completed; 20 fault-injected runs, 0 crashes | — |
| End-to-end workflow (M27) | two synthetic surveys, real detector + test double | 12 / 12 steps; 31 agent tasks: 27 succeeded, 3 blocked with reasons, 1 skipped, 0 failed | — |
| **Field validation** | — | **none** | — |
| Battery, phone storage, offline capture on a phone | — | **not measured** | — |

No result here concerns crash or casualty reduction; that would need a longitudinal study.

## Limitations

* **No field data.** Every accuracy figure is synthetic or from a public dataset; the pilot protocol is written,
  not run.
* **Detection:** the defect detector is below target (and weaker on Indian images). No asset class is validated,
  there is no segmentation, and the model has never seen MARGATLAS phone footage.
* **Mobile:** the capture app is emulator-tested only; real-device timing, battery and thermal behaviour are
  unknown.
* **Infrastructure:** the PostGIS path is tested only in GitHub Actions CI (PostGIS on the runner; not installed on
  the development laptop). The Docker Compose stack has never been run (the Docker daemon is not running). There is
  no TLS, backup or multi-factor authentication.
* **Privacy:** imagery redaction uses box-based pixelation. The face / plate detector layer is inactive in the
  pinned OpenCV 5.1.
* **CoWorker:** the rule interpreter misses most free phrasings; the local model needs Ollama. One tool per
  question. No school or bus-stop data from an authorised source has been loaded.
* **Interpretation:** priorities and recommendations are screening aids built on documented rules, not
  certified scores or approvals. History is descriptive only, with no deterioration forecasts.

## Team contributions

* **Confirmed from the repository history:** all 25 commits up to M18 were made under the git identity `arvin070`.
  Code, tests and documentation were produced with AI assistance under the team's direction, module by module,
  against the team's specifications.
* **Not confirmed:** the names, roles and individual contributions of Team Magnum Opus members were not provided to
  the assistant and are **not stated here**. The team must add them before submission.

## Ground rules (apply to every module)

* Recorded, inferred, synthetic and human-verified data are kept apart (`data_status`).
* SI units, WGS84 `[lon, lat]`, uncertainty and provenance on every inferred value. Unknown is `null` with a reason,
  never an invented number.
* Data stays local; raw survey data is never committed.
* Engineers make the final decisions.

## Remaining blockers

See [docs/FINAL_STATUS.md](docs/FINAL_STATUS.md) for the classification of every component and agent, and
[docs/FIELD_SURVEY_REPORT.md](docs/FIELD_SURVEY_REPORT.md) for what the pilot needs. Main blockers:
* no authorised field pilot (no real phone recording, no validated calibration, no reference measurements);
* the detector is below target;
* no labelled asset data;
* the app is untested on real devices;
* the Docker Compose stack has not been run (PostGIS is tested in CI only);
* the face / plate detector is inactive;
* team contributions have not been provided;
* the GPU is unused (CPU-only torch build) and the Tamil wording is unreviewed;
* the release keystore and store publishing are not set up.

Docs index: [ARCHITECTURE](docs/ARCHITECTURE.md) · [STATUS](docs/STATUS.md) · [ROADMAP](docs/ROADMAP.md) ·
[CONTRACTS](docs/CONTRACTS.md) · [MOBILE](docs/MOBILE.md) · [BACKEND](docs/BACKEND.md) · [DASHBOARD](docs/DASHBOARD.md) ·
[EXPORTS](docs/EXPORTS.md) · [HISTORY](docs/HISTORY.md) · [EVALUATION](docs/EVALUATION.md) · [SECURITY](docs/SECURITY.md) ·
[PILOT_PROTOCOL](docs/PILOT_PROTOCOL.md) · [COWORKER](docs/COWORKER.md) · [AGENTS](docs/AGENTS.md) · [ORCHESTRATION](docs/ORCHESTRATION.md) · [MESSAGING](docs/MESSAGING.md) · [VERIFICATION](docs/VERIFICATION.md) · [SAFETY](docs/SAFETY.md) · [OBSERVABILITY](docs/OBSERVABILITY.md) · [API](docs/API.md) · [EVALUATION_M27](docs/EVALUATION_M27.md) · [FIELD_SURVEY_REPORT](docs/FIELD_SURVEY_REPORT.md) · [FINAL_STATUS](docs/FINAL_STATUS.md) · [LIMITATIONS](docs/LIMITATIONS.md) · [STORYBOARD](docs/STORYBOARD.md) · module docs (INGEST, ALIGNMENT, CALIBRATION, DAMAGE, ASSETS, WIDTH, TRACKING,
POSITIONING, MOTION, HAZARD_FUSION, ASSESSMENT) in `docs/`.
