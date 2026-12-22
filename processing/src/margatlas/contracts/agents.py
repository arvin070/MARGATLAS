"""M21 agent contracts: agent specifications, tasks, readiness and results.

Conventions as for every contract: strict keys, immutable, no NaN, SI units, UTC datetimes, and unknown values are
``null`` with a reason. An agent *state* says what happened in one execution; it is never inferred from the existence
of the agent's class. A task id is ``atk_`` + 26 Crockford base32 characters (agent tasks are runtime records, not
survey records, so the id prefix is kept out of the survey-record ``ID_PREFIXES`` registry).
"""

from __future__ import annotations

import os
import time
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .common import Contract, DataStatus, UtcDatetime, _b32

AGENT_ID_PATTERN = r"^[a-z][a-z0-9_]{2,47}$"
SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"
TASK_ID_PATTERN = r"^atk_[0-9A-HJKMNP-TV-Z]{26}$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"


def new_task_id(*, t_ms: int | None = None) -> str:
    t = int(time.time() * 1000) if t_ms is None else t_ms
    return "atk_" + _b32(t.to_bytes(6, "big") + os.urandom(10))


class AgentState(StrEnum):
    READY = "READY"  # inputs checked and present; not started
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    SKIPPED = "SKIPPED"  # not applicable to this survey (e.g. no detections to track, no question asked)
    BLOCKED = "BLOCKED"  # a required input, tool or upstream result is missing
    FAILED = "FAILED"  # an underlying tool raised; see errors
    REVIEW_REQUIRED = "REVIEW_REQUIRED"  # completed, but the outputs need an engineer's decision before use
    CANCELLED = "CANCELLED"  # not started (or abandoned) because the run was cancelled


FINAL_STATES = frozenset(
    {
        AgentState.COMPLETED,
        AgentState.SKIPPED,
        AgentState.BLOCKED,
        AgentState.FAILED,
        AgentState.REVIEW_REQUIRED,
        AgentState.CANCELLED,
    }
)
SUCCESS_STATES = frozenset({AgentState.COMPLETED, AgentState.REVIEW_REQUIRED})


class InputKind(StrEnum):
    survey_package = "survey_package"
    run = "run"  # a run directory produced by an earlier agent (blackboard artefact)
    device_calibration = "device_calibration"
    mount_calibration = "mount_calibration"
    damage_model = "damage_model"
    asset_model = "asset_model"
    review_events = "review_events"
    db_session = "db_session"
    user = "user"
    question = "question"
    survey_record = "survey_record"  # the survey exists in the database and is visible to the user


class InputSpec(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: InputKind
    required: bool = True
    contract: str | None = Field(default=None, description="contract the input is validated against, if any")
    description: str = Field(min_length=1)


class OutputSpec(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: Literal["run_directory", "report", "answer", "summary"]
    contracts: list[str] = Field(default_factory=list, description="record contracts written (registry names)")
    description: str = Field(min_length=1)


class ToolSpec(Contract):
    """An allow-listed tool: one existing MARGATLAS engine (or read-only check) behind an adapter."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    engine: str = Field(description="dotted path of the wrapped function")
    module: str = Field(pattern=r"^M\d{2}$", description="project module that implements it")
    read_only: bool
    writes: str | None = Field(default=None, description="what it writes, if not read-only")
    python_modules: list[str] = Field(default_factory=list, description="importable modules it needs")
    executables: list[str] = Field(default_factory=list, description="programs it needs on PATH")
    needs_db: bool = False
    gpu: Literal["none", "optional", "required"] = "none"
    description: str = Field(min_length=1)

    @model_validator(mode="after")
    def _w(self) -> ToolSpec:
        if not self.read_only and not self.writes:
            raise ValueError("a tool that writes must say what it writes")
        return self


class ResourceRequirements(Contract):
    gpu: Literal["none", "optional", "required"] = "none"
    vram_mib: int | None = Field(default=None, ge=0)
    network: Literal[False] = False  # every agent runs offline
    database: bool = False
    peak_ram_mib: float | None = Field(default=None, ge=0)
    peak_ram_basis: str = Field(
        min_length=1, description="the measurement behind peak_ram_mib, or why there is no per-agent measurement"
    )
    large_model: bool = Field(default=False, description="loads a large AI model (exclusive slot when scheduled)")

    @model_validator(mode="after")
    def _ram(self) -> ResourceRequirements:
        if self.gpu == "none" and self.vram_mib:
            raise ValueError("vram_mib given for an agent that does not use a GPU")
        return self


class Capability(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    description: str = Field(min_length=1)
    tools: list[str] = Field(default_factory=list, description="tools used; empty only for coordination")
    optional: bool = Field(default=False, description="the agent still completes when this capability is missing")
    inputs: list[str] = Field(default_factory=list, description="agent inputs this capability needs (task mode)")
    outputs: list[str] = Field(default_factory=list, description="agent outputs this capability produces")


class AgentSpec(Contract):
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    number: int = Field(ge=1, le=99, description="role number in the M21 roster")
    name: str = Field(min_length=1)
    version: str = Field(pattern=SEMVER_PATTERN)
    role: str = Field(min_length=1)
    capabilities: list[Capability] = Field(min_length=1)
    inputs: list[InputSpec] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list, description="agents whose outputs are required")
    after: list[str] = Field(default_factory=list, description="agents whose outputs are used when present")
    resources: ResourceRequirements
    validation_evidence: Literal["field", "public_dataset", "synthetic_only", "none"]
    validation_ref: str | None = Field(default=None, description="document with the evidence behind the label")
    reuses: str | None = Field(default=None, description="existing MARGATLAS component the agent wraps")
    never: list[str] = Field(default_factory=list, description="actions the agent must never take")

    @model_validator(mode="after")
    def _consistent(self) -> AgentSpec:
        tools = set(self.allowed_tools)
        if len(tools) != len(self.allowed_tools):
            raise ValueError("duplicate allowed tool")
        names_in = {i.name for i in self.inputs}
        names_out = {o.name for o in self.outputs}
        for c in self.capabilities:
            if set(c.inputs) - names_in or set(c.outputs) - names_out:
                raise ValueError(f"capability {c.name} names inputs or outputs the agent does not declare")
            extra = set(c.tools) - tools
            if extra:
                raise ValueError(f"capability {c.name} uses tools not allowed for the agent: {sorted(extra)}")
        for group, label in ((self.inputs, "input"), (self.outputs, "output"), (self.capabilities, "capability")):
            names = [x.name for x in group]
            if len(set(names)) != len(names):
                raise ValueError(f"duplicate {label} name")
        if self.agent_id in self.requires or self.agent_id in self.after:
            raise ValueError("an agent cannot depend on itself")
        if set(self.requires) & set(self.after):
            raise ValueError("an agent is listed in both requires and after")
        if self.validation_evidence != "none" and not self.validation_ref:
            raise ValueError("validation evidence needs a reference")
        return self


class MissingInput(Contract):
    name: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    unblock: str = Field(min_length=1, description="what a person or another agent must do to provide it")


class MissingCapability(Contract):
    capability: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    unblock: str = Field(min_length=1)


class ReadinessReport(Contract):
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    state: Literal[AgentState.READY, AgentState.BLOCKED, AgentState.SKIPPED]
    missing: list[MissingInput] = Field(default_factory=list)
    missing_capabilities: list[MissingCapability] = Field(default_factory=list)
    skip_reason: str | None = None
    checked_utc: UtcDatetime

    @model_validator(mode="after")
    def _rules(self) -> ReadinessReport:
        if self.state is AgentState.BLOCKED and not self.missing:
            raise ValueError("BLOCKED needs at least one missing input")
        if self.state is AgentState.READY and self.missing:
            raise ValueError("READY with missing inputs")
        if self.state is AgentState.SKIPPED and not self.skip_reason:
            raise ValueError("SKIPPED needs a skip_reason")
        return self


class ToolCall(Contract):
    tool: str
    status: Literal["ok", "reused", "failed", "refused"]
    started_utc: UtcDatetime
    duration_s: float = Field(ge=0)
    output: str | None = Field(default=None, description="run id / file name produced, if any")
    error: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _e(self) -> ToolCall:
        if self.status in ("failed", "refused") and not self.error:
            raise ValueError(f"tool call {self.status} needs an error")
        return self


class AgentError(Contract):
    code: Literal[
        "TOOL_FAILED",
        "TOOL_NOT_ALLOWED",
        "TOOL_UNAVAILABLE",
        "SUBAGENT_FAILED",
        "AGENT_ERROR",
        "TIMEOUT",
        "CANCELLED",
        "DEPENDENCY_VIOLATION",
        "INJECTED_FAILURE",
    ]
    message: str = Field(min_length=1, max_length=4000)
    tool: str | None = None
    exception_type: str | None = None
    trace_tail: str | None = Field(default=None, max_length=2000)


class AgentEvidence(Contract):
    kind: Literal["run_directory", "file", "record", "db_record", "report", "agent_result"]
    ref: str = Field(min_length=1, description="run id, package-relative path, record id or task id")
    sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    note: str | None = Field(default=None, max_length=500)


class UncertaintySummary(Contract):
    """Distribution of one stored uncertainty field (values copied from records, never estimated here)."""

    records: str = Field(description="record file stem, e.g. width_samples")
    field: str = Field(description="dotted path inside the record, list indices removed")
    unit: str
    kind: Literal["std_dev", "half_width_ci", "accuracy_radius"]
    confidence_level: float = Field(gt=0, lt=1)
    n: int = Field(ge=1)
    median: float = Field(ge=0)
    p95: float = Field(ge=0)
    max: float = Field(ge=0)


class ConfidenceMetadata(Contract):
    data_status: list[DataStatus] = Field(default_factory=list, description="data_status values seen in the outputs")
    validation_evidence: Literal["field", "public_dataset", "synthetic_only", "none"]
    record_counts: dict[str, int] = Field(default_factory=dict)
    uncertainty: list[UncertaintySummary] = Field(default_factory=list)
    null_values: dict[str, int] = Field(
        default_factory=dict, description="'<records>.<field>' -> count of values left null with a stated reason"
    )
    quality_flags: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class AgentAvailability(Contract):
    """What capability discovery can say about an agent on this machine, without running it. Tool availability is
    not operation: ``last_state`` is set only by an actual execution, and ``needs_configuration`` lists the inputs
    that must be provided per survey (calibrations, models, database, question)."""

    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    number: int
    name: str
    version: str = Field(pattern=SEMVER_PATTERN)
    environment: Literal["tools_available", "degraded", "tools_unavailable"]
    unavailable: list[MissingCapability] = Field(default_factory=list)
    needs_configuration: list[str] = Field(default_factory=list)
    validation_evidence: Literal["field", "public_dataset", "synthetic_only", "none"]
    last_state: AgentState | None = None
    reuses: str | None = None


class AgentTask(Contract):
    task_id: str = Field(pattern=TASK_ID_PATTERN)
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    survey_id: str | None = None
    inputs: dict[str, str | None] = Field(
        default_factory=dict, description="resolved inputs (paths, run ids, 'provided' for live handles)"
    )
    params: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    created_utc: UtcDatetime


class AgentResult(Contract):
    task_id: str = Field(pattern=TASK_ID_PATTERN)
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    agent_version: str = Field(pattern=SEMVER_PATTERN)
    margatlas_version: str
    survey_id: str | None = None
    capability: str | None = Field(default=None, description="the capability executed (task mode); null = all")
    state: AgentState
    readiness: ReadinessReport
    inputs: dict[str, str | None] = Field(default_factory=dict, description="resolved inputs of the task (M26)")
    outputs: dict[str, str] = Field(default_factory=dict, description="output name -> run id / file / reference")
    evidence: list[AgentEvidence] = Field(default_factory=list)
    confidence: ConfidenceMetadata | None = None
    confidence_unavailable_reason: str | None = None
    missing_capabilities: list[MissingCapability] = Field(default_factory=list)
    errors: list[AgentError] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    skip_reason: str | None = None
    details: dict = Field(default_factory=dict, description="agent-specific summary (JSON)")
    started_utc: UtcDatetime
    finished_utc: UtcDatetime

    @model_validator(mode="after")
    def _rules(self) -> AgentResult:
        s = self.state
        if s not in FINAL_STATES:
            raise ValueError(f"a result must have a final state, not {s.value}")
        if s is AgentState.FAILED and not self.errors:
            raise ValueError("FAILED needs at least one error")
        if s in SUCCESS_STATES and self.errors:
            raise ValueError(f"{s.value} with errors")
        if s is AgentState.BLOCKED and self.readiness.state is not AgentState.BLOCKED:
            raise ValueError("BLOCKED result needs a BLOCKED readiness report")
        if s is AgentState.SKIPPED and not self.skip_reason:
            raise ValueError("SKIPPED needs a skip_reason")
        if s is AgentState.REVIEW_REQUIRED and not self.review_reasons:
            raise ValueError("REVIEW_REQUIRED needs review_reasons")
        if s is AgentState.CANCELLED and not self.errors:
            raise ValueError("CANCELLED needs the cancellation recorded as an error")
        if s in SUCCESS_STATES and self.confidence is None and not self.confidence_unavailable_reason:
            raise ValueError("a completed result needs confidence metadata or the reason it is unavailable")
        if self.finished_utc < self.started_utc:
            raise ValueError("finished before started")
        return self
