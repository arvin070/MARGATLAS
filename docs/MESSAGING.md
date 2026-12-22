# M23 — Inter-agent communication and shared intelligence

Code:
* `processing/src/margatlas/contracts/messaging.py` (message, payload and shared-record contracts);
* `agents/shared.py` (persistent store and shared survey context);
* `agents/bus.py` (typed in-process message bus);
* `agents/collab.py` (the six-agent defect workflow);
* migration `0005_shared`;
* the backend job runs the workflow after processing.

Tests: `tests/test_messaging.py`.

**Status: implemented and tested on SYNTHETIC data only.**

## Infrastructure choice

The messaging is in-process and typed, persisted through SQLAlchemy: **PostgreSQL** in the backend (the existing
database, migration 0005) and an **SQLite file** in file mode. Kafka or Redis would add services to run on one
laptop. The workload is one process with a few dozen messages per survey (12 in the recorded workflow), which needs
no broker. No new dependency was added.

## Message contracts

Every `AgentMessage` envelope carries:
* `message_id`: deterministic, from its content, so re-sending is a duplicate;
* `source` (agent, `human:<user>` or `system`);
* `destination` (`agent:<id>` or `topic:<name>`);
* `survey_id`, `run_id` (the orchestration plan id), `task_id`;
* `created_utc`;
* `schema_version` (payload schema, semver);
* `evidence` (typed references);
* `correlation_id`, `causation_id`, `sequence`.

| Kind | Payload |
|---|---|
| task_request / task_result | task, capability, parameters / state, outputs, record keys, review reasons |
| evidence_submission | shared record key, type, content SHA-256, data status, summary |
| progress_update | task, state, note |
| dependency_notification | record key, available / unavailable, reason |
| validation_failure | SCHEMA_INCOMPATIBLE, PAYLOAD_INVALID, MISSING_INFORMATION, CROSS_SURVEY, PERMISSION_DENIED, IMMUTABLE_RECORD or HANDLER_ERROR, with the subject message |
| conflict_report | record keys, conflict type, description |
| review_request | record key, reasons, requested role (engineer) |
| capability_query / capability_response | capability / tool / contract filters → matching agents (from the M21 registry) |

## Shared survey context

The namespaces are:
* `raw_data`: references to package files (path + SHA-256), never the bytes;
* `calibration`, `configuration`, `road_geometry`, `visual_observations`, `motion_events`, `geographic_estimates`,
  `uncertainty`, `historical_observations`;
* `review_decisions`;
* `verification`, `recommendations`.

| Rule | How it is enforced |
|---|---|
| Raw evidence and human records are never overwritten | `raw_data`, `calibration` and `review_decisions` are write-once. A record whose latest version is `human_verified` cannot be superseded by an agent. Only `human:*` principals may write `human_verified` data, and only in `review_decisions`. In PostgreSQL, `shared_records` and `agent_messages` are also append-only by trigger (tested). |
| Permission boundaries | Each agent writes only its own namespaces (`WRITE_SCOPES`); a refusal is `PERMISSION_DENIED` |
| Concurrency-safe updates | Append-only versions with optimistic concurrency (`expected_version`) and a unique key: of 6 concurrent writers of the same version, exactly 1 succeeds (tested) |
| Idempotency | Writing identical content returns the existing version |
| Lineage | Every record lists its input record keys, evidence and engine runs. Inputs must exist in the same survey. `trace()` follows a record back to the raw evidence |
| No cross-survey contamination | Contexts and buses are bound to one survey; every query filters by it. Writes with another survey's id, lineage from another survey, and messages for another survey are all refused |

## Delivery semantics

* **Duplicates** are acknowledged and never delivered twice.
* **Incompatible schemas:** a different major version, or a payload that does not validate, is stored as rejected
  and answered with a `validation_failure`.
* **Out-of-order arrival:** a handler raises `Defer(waiting_for=[record keys])`; the delivery is re-attempted as
  soon as such a record is written.
* **Missing information:** `drain()` turns deliveries that are still waiting into MISSING_INFORMATION failures.
* **Replay recovery:** delivery state is persisted. After an interrupted job, a new bus re-delivers everything not
  yet processed, in arrival order. Handlers are idempotent, so nothing is duplicated (tested with a simulated crash
  between two steps).

## The demonstrated workflow (`agents/collab.py`, real engine outputs)

| Step | Agent | Reads | Writes (namespace) | Publishes |
|---|---|---|---|---|
| 1 | Road Damage | M06 detections grouped by M09 confirmed tracks | `visual_observations/cand_*` (labels, scores, frames, video-frame evidence) | `topic:defect.candidate` |
| 2 | Geospatial Intelligence | M10 object location of the track | `geographic_estimates/pos_*` (position, uncertainty, radius 95 %, chainage), or `position: null` with the reason | `topic:defect.position` |
| 3 | Sensor Fusion | M11 motion events within max(5 m, radius 95 %) of the chainage | `motion_events/motion_*`: `supporting_event`, or `no_event_observed` ("does not contradict a visual defect") | `topic:defect.motion` |
| 4 | Evidence Verification | candidate, position, motion | `verification/ver_*`: frames resolve and SHA-256 match, labels agree, position available, motion correspondence; verdict; `conflict_report` if labels disagree | `topic:defect.verified` |
| 5 | Uncertainty Assessment | verification, candidate, position | `uncertainty/unc_*`: detection confidence (min / median / max, frames), location uncertainty, measurement uncertainty unavailable with the reason, caution flags | `topic:defect.reliability` |
| 6 | Maintenance Planning | all of the above + M12 hazards + M13 assessments | `recommendations/rec_*`: the linked M13 recommendation(s), or an inspection request; always `pending_engineer_review` | `review_request` → `topic:engineer.review` |

**Recorded run (2026-12-22, synthetic 40 s video survey, test-double detections of two synthetic potholes):**
* 2 candidates; 12 messages; 0 duplicates, rejections or missing information;
* records written: 5 raw-file references, 2 calibrations, 1 configuration, and 2 records in each workflow namespace;
* both verdicts `consistent`, motion `no_event_observed`;
* both linked to the M13 recommendation `R-SURFACE` (surface repair inspection, pending engineer review), at P3 and P2.

Each recommendation traces back through uncertainty → verification → candidate / position / motion to the detection
ids and engine run ids. A second run of the workflow delivered nothing twice and created no new versions.

The backend processing job runs the same workflow into PostgreSQL after each successful processing. Its summary is
in `GET /jobs/{id}/execution` (`collaboration`). A failure of the workflow is recorded there and does not discard the
processing result.

## Limitations

* The workflow covers defect candidates only. Asset candidates follow when an asset model exists.
* The motion window (max(5 m, radius 95 %)) is a design choice, not a calibrated value.
* M24 replaces the simple consistency check of step 4 with the full verification engine.
* Synthetic data only.
