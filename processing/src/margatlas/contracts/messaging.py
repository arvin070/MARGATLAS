"""M23 inter-agent message and shared-record contracts.

Every message has the same envelope (id, source, destination, survey, run, task, time, payload schema version,
evidence, correlation). The payload is validated against the model of its ``kind`` *and* the envelope's major
schema version on delivery, so a message from an incompatible producer is rejected with a ValidationFailure instead
of being half-understood. Shared records are versioned and append-only; their lineage names the records, evidence
and engine runs they were derived from.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field

from .agents import AgentEvidence
from .common import Contract, DataStatus, UtcDatetime

MESSAGE_SCHEMA_VERSION = "1.0.0"
MESSAGE_ID_PATTERN = r"^amsg_[0-9A-HJKMNP-TV-Z]{26}$"
PRINCIPAL_PATTERN = r"^([a-z][a-z0-9_]{2,47}|human:[A-Za-z0-9_.@-]{1,64}|system)$"
DESTINATION_PATTERN = r"^(agent:[a-z][a-z0-9_]{2,47}|topic:[a-z][a-z0-9_.]{0,63})$"


class MessageKind(StrEnum):
    task_request = "task_request"
    task_result = "task_result"
    evidence_submission = "evidence_submission"
    progress_update = "progress_update"
    dependency_notification = "dependency_notification"
    validation_failure = "validation_failure"
    conflict_report = "conflict_report"
    review_request = "review_request"
    capability_query = "capability_query"
    capability_response = "capability_response"


class Namespace(StrEnum):
    raw_data = "raw_data"  # references to package files (path + SHA-256), never the bytes; write-once
    calibration = "calibration"  # write-once
    configuration = "configuration"
    road_geometry = "road_geometry"
    visual_observations = "visual_observations"
    motion_events = "motion_events"
    geographic_estimates = "geographic_estimates"
    uncertainty = "uncertainty"
    historical_observations = "historical_observations"
    review_decisions = "review_decisions"  # humans only; write-once
    verification = "verification"
    recommendations = "recommendations"


IMMUTABLE_NAMESPACES = frozenset({Namespace.raw_data, Namespace.calibration, Namespace.review_decisions})


# ------------------------------------------------------------------ payloads (validated per kind)
class TaskRequestPayload(Contract):
    task: str
    capability: str | None = None
    params: dict = Field(default_factory=dict)


class TaskResultPayload(Contract):
    task: str
    state: str
    outputs: dict[str, str] = Field(default_factory=dict)
    record_keys: list[str] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)


class EvidenceSubmissionPayload(Contract):
    record_key: str = Field(description="namespace/record_id@version in the shared survey context")
    record_type: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary: dict = Field(default_factory=dict)
    data_status: DataStatus


class ProgressUpdatePayload(Contract):
    task: str
    state: str
    note: str | None = None


class DependencyNotificationPayload(Contract):
    record_key: str
    status: Literal["available", "unavailable"]
    reason: str | None = None


class ValidationFailurePayload(Contract):
    code: Literal[
        "SCHEMA_INCOMPATIBLE",
        "PAYLOAD_INVALID",
        "MISSING_INFORMATION",
        "CROSS_SURVEY",
        "PERMISSION_DENIED",
        "IMMUTABLE_RECORD",
        "HANDLER_ERROR",
    ]
    subject_message_id: str | None = None
    record_key: str | None = None
    detail: str = Field(min_length=1, max_length=4000)


class ConflictReportPayload(Contract):
    record_keys: list[str] = Field(min_length=1)
    conflict_type: str
    description: str = Field(min_length=1)


class ReviewRequestPayload(Contract):
    record_key: str
    reasons: list[str] = Field(min_length=1)
    requested_role: Literal["engineer"] = "engineer"


class CapabilityQueryPayload(Contract):
    capability: str | None = None
    tool: str | None = None
    contract: str | None = None


class CapabilityResponsePayload(Contract):
    query_message_id: str = Field(pattern=MESSAGE_ID_PATTERN)
    matches: list[dict] = Field(default_factory=list)


PAYLOADS: dict[MessageKind, type[Contract]] = {
    MessageKind.task_request: TaskRequestPayload,
    MessageKind.task_result: TaskResultPayload,
    MessageKind.evidence_submission: EvidenceSubmissionPayload,
    MessageKind.progress_update: ProgressUpdatePayload,
    MessageKind.dependency_notification: DependencyNotificationPayload,
    MessageKind.validation_failure: ValidationFailurePayload,
    MessageKind.conflict_report: ConflictReportPayload,
    MessageKind.review_request: ReviewRequestPayload,
    MessageKind.capability_query: CapabilityQueryPayload,
    MessageKind.capability_response: CapabilityResponsePayload,
}


class AgentMessage(Contract):
    message_id: str = Field(pattern=MESSAGE_ID_PATTERN)
    kind: MessageKind
    source: str = Field(pattern=PRINCIPAL_PATTERN, description="agent id, human:<username> or system")
    destination: str = Field(pattern=DESTINATION_PATTERN)
    survey_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1, description="orchestration plan id (apl_...) or engine run id (run_...)")
    task_id: str = Field(pattern=r"^atk_[0-9A-HJKMNP-TV-Z]{26}$")
    created_utc: UtcDatetime
    schema_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    evidence: list[AgentEvidence] = Field(default_factory=list)
    correlation_id: str = Field(min_length=1)
    causation_id: str | None = Field(default=None, description="message that caused this one")
    sequence: int = Field(ge=0, description="per source and correlation, for ordering and replay")
    payload: dict


class Lineage(Contract):
    inputs: list[str] = Field(default_factory=list, description="shared record keys this record was derived from")
    evidence: list[AgentEvidence] = Field(default_factory=list)
    engine_runs: list[str] = Field(default_factory=list, description="run_... ids of the engine outputs used")


class SharedRecord(Contract):
    survey_id: str
    namespace: Namespace
    record_id: str = Field(min_length=1, max_length=120)
    version: int = Field(ge=1)
    record_type: str
    content: dict
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    data_status: DataStatus
    producer: str = Field(pattern=PRINCIPAL_PATTERN)
    source_message_id: str | None = None
    lineage: Lineage
    created_utc: UtcDatetime

    @property
    def key(self) -> str:
        return f"{self.namespace.value}/{self.record_id}@{self.version}"
