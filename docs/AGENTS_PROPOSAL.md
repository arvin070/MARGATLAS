# Hybrid multi-agent layer: proposed design (DRAFT for approval, 2026-12-22)

**Status: superseded (2026-12-22).** The team's M21 brief defined a different roster of 14 agents, now implemented:
see [AGENTS.md](AGENTS.md). This draft is kept for the record; its open decisions are answered there where M21 needed
them (failure isolation in the orchestrator; no LLM outside the reused CoWorker). Baseline: [AGENTS_BASELINE.md](AGENTS_BASELINE.md).

## 1. What an "agent" means here

An agent is a **deterministic Python controller** around existing MARGATLAS code. It is not a language model. Each
agent:

1. checks its **readiness**: are the inputs present, valid and fit for purpose? If not, it names exactly what is
   missing and which action would unblock it;
2. **plans** a list of calls to allow-listed tools, which are the existing module functions;
3. **executes** them through a tool registry that logs every call;
4. writes an **AgentDecision** record (append-only): outcome, reason codes, evidence references, `data_status`,
   uncertainty, and the run ids it produced or used.

The measurements themselves (width, length, positions, detections, priorities) come only from the existing scientific
code. No agent changes a number, and the layer is not expected to improve accuracy. What it adds is explicit
dependency handling, reasons for every skip, partial progress when one branch fails, and a decision trail an engineer
can audit.

**One optional local language model** (the M20 Ollama interpreter, `qwen3:8b`) is shared by the whole layer. It is
used in at most two places: routing engineer questions (agent 14, as today) and, optionally, mapping a typed request
to one of a fixed set of plan templates (agent 1). Its output is schema-validated, it falls back to rules, and it never
supplies a value. Fourteen agents therefore means fourteen controllers, not fourteen models.

## 2. The 14 agents

| # | Agent | Wraps (existing code) | Decides | Never does | LLM |
|---|---|---|---|---|---|
| 1 | **Mission Coordinator** | `backend/jobs.py` (queue, leases, retries), `backend/pipeline.py` stage functions | builds the task graph for a survey from the other agents' readiness; schedules; retries; lets independent branches continue | run a task whose prerequisites are unmet; mark a skipped task as done | optional, plan-template selection only |
| 2 | **Intake & Data Quality** | `package/validate.py` `validate_package`, `ingest/importer.py` `import_package`, `ingest/pipeline.py` `process_survey` (M01, M03) | accept or quarantine a package; quality grade; which streams are usable (video, GNSS, IMU) and with what timing uncertainty | relabel synthetic data as recorded; repair a tampered package | no |
| 3 | **Calibration & Orientation** | `calibration/workflow.py` `run_intrinsics`, `run_mount`, `load_projector`; `calibration/survey.py` `orient_survey` (M05) | whether a device and mount calibration exists and matches this survey (device, resolution, mount height); runs calibration when calibration captures exist | assume default intrinsics or a guessed camera height | no |
| 4 | **Alignment & Chainage** | `alignment/pipeline.py` `align_survey` (M04) | travelled path, chainage, gap handling; flags dropouts that make length a lower bound | bridge GNSS gaps with invented geometry | no |
| 5 | **Motion & Vibration** | `motion/pipeline.py` `motion_survey` (M11) | vibration candidates and mount-quality status | treat the absence of vibration as evidence that the road is good | no |
| 6 | **Road Geometry** | `width/pipeline.py` `measure_survey`, `width/validation.py` (M08) | width samples, narrow sections, coverage; null widths with rejection codes | produce a width without a calibrated camera height | no |
| 7 | **Visual Detection** | `damage/registry.py` `detect_survey` (M06), `assets/pipeline.py` `observe_survey` (M07) | which model to use, from model cards with recorded evaluation results; GPU scheduling; labels `MODEL_UNVALIDATED` | use an asset category not validated as if it were; infer that an asset is absent | no |
| 8 | **Tracking & Geolocation** | `tracking/pipeline.py` `track_survey` (M09), `positioning/pipeline.py` `locate_survey` (M10) | object tracks, duplicate resolution, positions with covariance; unresolved objects stay unresolved | use the phone's own GNSS position as the object position | no |
| 9 | **Hazard Fusion & Prioritisation** | `hazards/pipeline.py` `hazard_survey` (M12), `assessment/pipeline.py` `assess_survey` (M13) | hazard records from available evidence; screening priorities; recommendations, always pending review | approve a recommendation; claim crash risk | no |
| 10 | **History & Change** | `history/compare.py` `compare`, `order_chronologically` (M17) | whether an earlier survey of the same road exists and aligns; new / recurring / "potentially repaired" records | declare a repair; forecast deterioration | no |
| 11 | **Privacy & Security** | `privacy/redact.py`, `backend/security.py`, release scan in `scripts/make_release.sh` (M18, M19) | redaction before evidence leaves the API; role checks; scans exports for secrets and unredacted imagery | release unredacted evidence without an audited admin request | no |
| 12 | **Evaluation & Evidence Integrity** | `evaluation/framework.py`, `evaluation/suites.py`, `width/` `positioning/` `hazards/` `validation.py` (M18) | evidence class of every reported figure (synthetic / public dataset / system / field); runs field validation when reference data is imported | report a target as met without field evidence | no |
| 13 | **Reporting & Export** | `exports/service.py` `produce` (M16) | GeoJSON / KML / KMZ / HTML / PDF from one database snapshot; checks the fingerprint matches | publish a report as final without engineer sign-off | no |
| 14 | **Engineer Liaison** | `coworker/service.py` `ask`, `coworker/tools.py` (M20), review and approval endpoints (M14, M15) | answers questions with citations; builds the engineer's review queue from all agents' decisions, including blocked tasks and how to unblock them | approve, reject or edit anything (it only points to the audited review panels) | yes, question routing only (existing) |

## 3. How they coordinate

```
upload ─► [2 Intake] ─► readiness of 3–10 ─► [1 Coordinator] builds task graph ─► job queue (existing leases)
                                                  │
   [3 Calib/Orient] ─► [6 Geometry] ──────────────┤
   [4 Alignment] ─► [5 Motion] ───────────────────┼─► [9 Hazards + Priorities] ─► [10 History] ─► [13 Export]
   [7 Detection] ─► [8 Tracking + Geolocation] ───┘            │
                                                               ▼
                    [11 Privacy & Security] guards every evidence read and export
                    [12 Evaluation] labels evidence; [14 Engineer Liaison] ◄─► engineers (only humans approve)
```

* **Blackboard = the existing PostgreSQL database and run directories.** New, append-only tables (one migration,
  `0004_agents`): `agent_tasks` (graph nodes that point to processing jobs) and `agent_decisions`. Agents exchange
  typed Pydantic messages, never free text.
* **Task states:** `ready`, `running`, `done`, `reused`, `blocked_missing_input` (with an unblock action, for
  example "register a mount calibration for device X"), `failed`, `not_applicable`. "Skipped" is split into
  *blocked* and *not applicable*, so nothing that did not run can look complete.
* **Parity first:** for the same inputs, the coordinator must produce the same run ids and the same stage outcomes as
  today's `run_pipeline`. This is a regression test.
* **Failure isolation (behaviour change, needs approval):** today the pipeline stops at the first failed stage. The
  proposal is that a failure blocks only the tasks that depend on it. For example, a width failure would still let
  motion → hazards → assessment run, with the missing width evidence named in the hazard records.
* **Resource governor (in agent 1):** one GPU tenant at a time on the 6 GB card (detector *or* model, never both);
  Ollama unloaded (`keep_alive: 0`) before detection runs; a RAM budget of 12 GB; stages stay sequential.
* **Offline:** no agent makes a network call. The existing offline guard test is extended to the agent layer.

## 4. Human gates (unchanged in principle, made explicit)

| Gate | Who decides |
|---|---|
| Approve or reject a recommendation | engineer |
| Record a repair or intervention (history) | engineer |
| Accept a calibration as valid for surveys | engineer or admin (proposal) |
| View unredacted evidence | admin, audited |
| Mark a report final | engineer |

Agents may *prepare* these decisions (agent 14's review queue) but cannot take them.

## 5. Proposed implementation order

| Module | Content | Acceptance (to be tested, not assumed) |
|---|---|---|
| **A01** | Framework: contracts (`AgentDecision`, `Task`, `Readiness`), tool registry with call log, migration `0004_agents`, resource governor; **agent 1** running the existing 11 stages as tasks | parity with `run_pipeline` on every existing pipeline test; failure injection; resume after a killed worker; no network |
| **A02** | Agents 2 and 3: readiness reasoning and unblock actions for packages and calibrations | invalid, tampered, synthetic-mislabelled and mismatched-calibration cases each give the documented reason |
| **A03** | Agents 4, 5 and 6 | outputs identical to the module runs; blocked or not-applicable states correct for each missing input |
| **A04** | Agents 7 and 8: model-card selection, GPU scheduling, a detection-bearing synthetic video so tracking and geolocation finally run **inside** the pipeline | memory and VRAM peaks measured; the first end-to-end tracking and geolocation run recorded honestly, whatever it shows |
| **A05** | Agents 9 and 10, including failure isolation | hazards from partial evidence name what is missing; history never says "repaired" |
| **A06** | Agents 11 and 13 | no unredacted image or secret in any export; fingerprint check catches a modified database |
| **A07** | Agent 12 | every figure in reports and the dashboard carries its evidence class |
| **A08** | Agent 14: review queue from agent decisions; CoWorker questions about blocked or failed tasks; dashboard *Agents* page | grounding and refusal tests carried over from M20; no approval possible through it |

Each module ends, as before, with tests, measured results, STATUS / ARCHITECTURE updates and one commit.

## 6. Decisions needed from the team

1. **Approve the roster** in section 2, or rename, merge or split agents.
2. **Failure isolation:** let independent branches continue after a failure (proposed), or keep stop-at-first-failure.
3. **Coordinator LLM:** allow the optional plan-template selection in agent 1, or keep the model to agent 14 only.
4. **Calibration acceptance:** should an engineer or admin approve a calibration before agents use it?
