# M21 — Agent framework and registration

Code: `processing/src/margatlas/agents/` (`base`, `tools`, `adapters`, `inspect`, `roster`, `orchestrator`,
`registry`) · contracts `processing/src/margatlas/contracts/agents.py` (JSON Schemas `schemas/Agent*.schema.json`,
`ReadinessReport`) · shared queries `backend/queries.py` · CLI `margatlas agents list | discover | run` · tests
`processing/tests/test_agents.py`, `test_agents_db.py`.

**Status: implemented and tested on SYNTHETIC data only.** M21 adds coordination around the existing engines. It
changes no measurement and does not improve accuracy. **Update (M22):** the backend worker now runs through the
Master Survey Orchestrator, task by task (one agent capability per task); see [ORCHESTRATION.md](ORCHESTRATION.md).
Visual agents on a survey without video are now SKIPPED as not applicable, no longer BLOCKED.

## What an agent is

Each of the 14 agents is a **deterministic Python controller**, not a language model. It checks its inputs, calls
existing engines through allow-listed adapters, and records a typed result. The only model in the system is still
the optional local interpreter of the M20 CoWorker, which agent 14 reuses as it is.

## BaseAgent interface (`agents/base.py`, `contracts/agents.py`)

| Requirement | Where |
|---|---|
| Unique identity | `AgentSpec.agent_id` (unique; checked at registration), `number` (role 1–14), `name` |
| Capabilities | `AgentSpec.capabilities` (name, tools, optional or not) |
| Required input schemas | `AgentSpec.inputs`: `InputSpec` (kind, required, validated contract). Inputs are validated before anything runs: the manifest against `SurveyManifest`, calibrations against `DeviceCalibration` / `MountCalibration`, model directories (card, kind, weights SHA-256), runs, database, visibility |
| Produced output schemas | `AgentSpec.outputs`: `OutputSpec`, naming record contracts from the contract registry (checked at registration) |
| Allowed tools | `AgentSpec.allowed_tools`. Any other call is refused (`ToolNotAllowed`) and logged |
| Dependencies | `requires` (outputs needed) and `after` (outputs used when present); acyclic, checked at registration |
| Resource requirements | `ResourceRequirements`: GPU none / optional; `network` is always false; database; peak RAM with its basis (no per-agent figure is measured, so each one says so) |
| Execution status | `AgentState`: READY, RUNNING, COMPLETED, SKIPPED, BLOCKED, FAILED, REVIEW_REQUIRED; `agent.status` and `last_result` |
| Evidence references | `AgentResult.evidence`: run directories with the SHA-256 of `run.json`, files with SHA-256 |
| Confidence and uncertainty | `ConfidenceMetadata`: data status seen, validation evidence class, record counts, the distribution of every stored uncertainty field, values left null with a reason, quality-flag counts. Values are copied from records, never estimated |
| Error handling | `AgentError`: `TOOL_FAILED`, `TOOL_NOT_ALLOWED`, `TOOL_UNAVAILABLE`, `SUBAGENT_FAILED`, `AGENT_ERROR`, with exception type and trace tail. An adapter exception gives a FAILED result and never crashes the orchestrator |
| Version information | `AgentSpec.version` (semver), plus `AgentResult.agent_version` and `margatlas_version` |

The contract rules are enforced by validation:
* BLOCKED needs missing inputs, each with a reason and how to unblock it;
* SKIPPED needs a reason;
* FAILED needs errors;
* REVIEW_REQUIRED needs review reasons;
* COMPLETED needs confidence metadata, or the reason there is none;
* a result can never be READY or RUNNING.

**States are only set by checks and executions.** Discovery (`AgentRegistry.availability()`) reports only whether
the tools are installed. `last_state` stays empty until the agent has actually run.

## Registry, capability discovery and planning (`agents/registry.py`)

* `register()` refuses:
  * a duplicate id or role number;
  * unknown tools;
  * output contracts that are not in the contract registry.
* `validate()` refuses:
  * a dependency on an unregistered agent;
  * dependency cycles;
  * a run input that no agent produces.
* `discover(capability=, tool=, contract=)` answers "which agent does X", with tools, project modules and output
  contracts.
* `availability()` reports for each agent:
  * whether its tools are installed: `tools_available`, `degraded` or `tools_unavailable`;
  * the per-survey configuration it needs (calibration, model, database, question);
  * its validation-evidence class;
  * `last_state`.
* `plan()` gives a topological order: file-based agents first, then database-backed ones, then by role number.

## Adapters (`agents/adapters.py`)

There are 19 allow-listed tools. Each calls an existing function with the same arguments as the backend pipeline,
so the agents produce **the same deterministic run directories**; a test checks this. A finished run is reused, as in
M14.

| Tool | Engine | Module |
|---|---|---|
| validate_package, verify_records | `package.validate.validate_package`, `contracts.records.validate_jsonl` | M01 |
| ingest_survey | `ingest.pipeline.process_survey` | M03 |
| align_survey | `alignment.pipeline.align_survey` | M04 |
| orient_survey | `calibration.survey.orient_survey` | M05 |
| detect_damage | `damage.registry.detect_survey` | M06 |
| observe_assets | `assets.pipeline.observe_survey` | M07 |
| measure_width | `width.pipeline.measure_survey` | M08 |
| track_objects | `tracking.pipeline.track_survey` | M09 |
| locate_objects | `positioning.pipeline.locate_survey` | M10 |
| motion_survey | `motion.pipeline.motion_survey` | M11 |
| fuse_hazards | `hazards.pipeline.hazard_survey` | M12 |
| assess_hazards | `assessment.pipeline.assess_survey` | M13 |
| export_survey | `exports.service.produce` (audited `agent.export`) | M16 |
| history_candidates, compare_surveys | `backend.queries.history_candidates`, `history.compare.compare` | M17 |
| verify_evidence, summarise_uncertainty | `agents.inspect` (read-only scans of stored records) | M18 |
| coworker_ask | `coworker.service.ask` (audited `coworker.ask`) | M20 |

`backend/queries.py` holds the history and visibility queries that were closures inside `api.create_app`. The API
now calls the same functions, so the agents and the API share one implementation.

## The 14 agents: actual implementation status (2026-12-22)

**M27 audit:** the end-to-end run re-audited every role from stored task records; see
[FINAL_STATUS.md](FINAL_STATUS.md#agent-role-audit-m27-end-to-end-run-2026-12-22-two-synthetic-surveys). 13 of 14 agents executed
their tools; the Infrastructure Asset Agent is BLOCKED (no asset model). The table below is the M21 record.

"Executed" means it ran in a test or a recorded run on this laptop. Every run used **synthetic** surveys.

| # | Agent | Wraps | Tools on this laptop | Executed (state reached) | Validation evidence | Gaps |
|---|---|---|---|---|---|---|
| 1 | Master Survey Orchestrator | plan + sequential execution | available | every run below; COMPLETED, REVIEW_REQUIRED and FAILED (injected failure) | synthetic only | not wired into the backend worker or the dashboard |
| 2 | Computer Vision Agent | M09 tracking | available | COMPLETED (2 confirmed tracks from test-double detections); SKIPPED (0 real detections); BLOCKED (no calibration) | synthetic only | has never tracked a real detector's output |
| 3 | Road Geometry Agent | M08 width | available | COMPLETED, but **0 of 858 width samples measured**: the synthetic package video is not a rendered road; BLOCKED without calibration or video | synthetic only (M08 renders) | no measured width in any agent run |
| 4 | Sensor Fusion Agent | M03, M04, M05 | available | COMPLETED, with and without orientation (missing capability recorded) | synthetic only | — |
| 5 | Geospatial Intelligence Agent | M10 | available | COMPLETED (2 object locations, σ ≈ 2.6 m, test-double input); BLOCKED | synthetic only | no real detection located |
| 6 | Road Damage Agent | M06 | available (CPU torch) | **real model** `rddfrcnn-6c7e7729eeac`: COMPLETED, 0 detections on the synthetic video, 180 s CPU; REVIEW_REQUIRED with the test double; BLOCKED without a model | public dataset (RDD2022; targets not met) | the model is never picked automatically; the engineer configures it |
| 7 | Infrastructure Asset Agent | M07 | available | **BLOCKED only**: no asset model exists | none | needs labelled asset data and a trained asset model |
| 8 | Evidence Verification Agent | M01 validators + evidence check | available | COMPLETED (931 evidence references checked, 0 issues); REVIEW_REQUIRED after a raw file was tampered with | synthetic only | — |
| 9 | Uncertainty Assessment Agent | stored uncertainties and flags | available | REVIEW_REQUIRED (caution flags INTRINSICS_NOMINAL, SCALE_UNVERIFIED, MODEL_UNVALIDATED); COMPLETED | synthetic only | reports only what records store; it sets no thresholds |
| 10 | Road Condition Analysis Agent | M11 + M12 | available | COMPLETED, with missing width / camera evidence named; FAILED (injected engine failure) | synthetic only | — |
| 11 | Historical Monitoring Agent | M17 | available (with database) | COMPLETED against the earlier survey of the same road (database test); BLOCKED without a database | synthetic only | — |
| 12 | Maintenance Planning Agent | M13 | available | REVIEW_REQUIRED (recommendations pending approval); BLOCKED when hazards failed | synthetic only (rules not field-validated) | — |
| 13 | Report Generation Agent | M16 | available (with database; PDF needs the `reports` extra) | REVIEW_REQUIRED (GeoJSON + HTML drafts, audited); BLOCKED for a user who may not see the survey | synthetic only | engineer sign-off of reports is not recorded anywhere |
| 14 | AI Government CoWorker | **the existing M20 CoWorker** | available (with database) | COMPLETED; the answer is identical to calling `coworker.service.ask` directly; refusal of an approval request; SKIPPED without a question | synthetic only (M20 sets) | multi-step questions still unsupported |

### Recorded runs

1. **Sensors-only survey** (seed 9, 60 s; the same shape as the committed demo):
   * 5 agents COMPLETED: Sensor Fusion, Road Condition, Maintenance Planning, Evidence Verification, Uncertainty;
   * 8 BLOCKED, each with reasons and unblock actions, for example: Road Geometry needs device and mount
     calibration, video, and an orientation run that "sensor_fusion ran without its mount_orientation capability
     (no mount calibration registered)".
2. **Video survey with calibrations and test-double detections** (seed 41, 40 s, 640 × 360):
   * every file-based engine ran: 9 agents COMPLETED or REVIEW_REQUIRED;
   * Infrastructure Asset BLOCKED;
   * the run ids are **identical** to `run_pipeline` for all 10 stages that ran (test
     `test_full_file_run_executes_every_file_engine_and_matches_the_pipeline`);
   * tracking and geolocation ran through the coordinated path for the first time, on synthetic input.
3. **The same survey with the real damage model** (`margatlas agents run`, 3 min 11 s wall time):
   * results in [`benchmarks/m21/2026-12-22_agents_real_damage_model_synthetic_video.jsonl`](benchmarks/m21/2026-12-22_agents_real_damage_model_synthetic_video.jsonl);
   * the detector found nothing in the synthetic frames, so Computer Vision was SKIPPED and Geospatial BLOCKED;
   * Maintenance Planning produced 6 recommendations from the existing M13 edge / shoulder rules ("edge failure
     candidate", measurement confidence 0.3, "verify on site"), even though width measured nothing on this
     featureless video. This is pre-existing M08 / M13 behaviour on synthetic frames, not changed by M21, and worth
     checking on real footage.

## Behaviour differences from `run_pipeline` (by design)

* A failure blocks only the agents that depend on it; independent agents still run. `run_pipeline` stops at the
  first failure. The backend still uses `run_pipeline`.
* "skipped" is split into BLOCKED (something missing, with how to unblock it) and SKIPPED (not applicable, for
  example no detections to track).
* An optional capability that fails (orientation) leaves the core outputs usable and makes the agent
  REVIEW_REQUIRED with the error.

## Usage

```bash
cd processing
uv run margatlas agents list                       # agents, versions, tools installed, configuration needed
uv run margatlas agents discover --contract HazardRecord
uv run margatlas agents run <package> --runs-dir <dir> [--device-cal f --mount-cal f --damage-model dir]
```

`run` writes every `AgentResult` to `<runs-dir>/<survey_id>/agents/<task_id>.jsonl`.

## Tests (executed 2026-12-22)

`tests/test_agents.py` has 11 tests; `tests/test_agents_db.py` has 1, on a real temporary PostgreSQL with two
synthetic surveys processed by the worker. All 12 pass. They cover:
* registration of all 14 roles and the registration error cases;
* contract rules;
* discovery and availability, including a missing dependency;
* input validation: invalid manifest, calibration file and model directories;
* allow-listed and logged tool calls, refusal, and reuse;
* missing prerequisites;
* failed execution with isolation;
* pipeline parity;
* zero detections;
* tamper detection;
* the database agents, the CoWorker identity check and access control.
