"""M22 orchestration contracts: survey inspection, execution plan, task records and the consolidated survey result.

A plan is a *prediction* made from the inspected package and configuration; the executor re-checks every task's
inputs before dispatch, so a plan can never make a task run whose scientific prerequisites are missing. Plan and task
ids are deterministic (same package, configuration and agent versions -> same ids), which makes execution idempotent
and lets an interrupted run resume from its checkpoint.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .agents import SHA256_PATTERN, AgentError, AgentResult, AgentState, MissingInput
from .common import Contract, UtcDatetime

PLAN_ID_PATTERN = r"^apl_[0-9A-HJKMNP-TV-Z]{26}$"
TASK_ID_PATTERN = r"^atk_[0-9A-HJKMNP-TV-Z]{26}$"


class StreamInfo(Contract):
    present: bool
    rows: int | None = Field(default=None, ge=0, description="data rows in the CSV stream; null for video")
    segments: int | None = Field(default=None, ge=0, description="video segments")
    note: str | None = None


class CalibrationCheck(Contract):
    kind: Literal["device", "mount"]
    status: Literal["valid", "missing", "invalid", "mismatch"]
    calibration_id: str | None = None
    sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    reasons: list[str] = Field(default_factory=list)


class ModelCheck(Contract):
    kind: Literal["damage", "asset"]
    status: Literal["valid", "not_configured", "invalid"]
    model_id: str | None = None
    weights_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    card_status: str | None = None
    reason: str | None = None


class SurveyInspection(Contract):
    survey_id: str
    data_status: str
    manifest_sha256: str = Field(pattern=SHA256_PATTERN)
    package_valid: bool
    package_errors: list[str] = Field(default_factory=list)
    camera: StreamInfo
    gnss: StreamInfo
    imu: StreamInfo
    device_calibration: CalibrationCheck
    mount_calibration: CalibrationCheck
    damage_model: ModelCheck
    asset_model: ModelCheck
    database: bool
    detector_runtime: Literal["available", "unavailable"]
    detector_runtime_reason: str | None = None
    gpu: Literal["cuda", "cpu"]
    gpu_reason: str
    inspected_utc: UtcDatetime


class PlannedTask(Contract):
    task_id: str = Field(pattern=TASK_ID_PATTERN)
    task: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    agent_id: str
    capability: str | None
    depends_on: list[str] = Field(default_factory=list, description="tasks whose success is required")
    uses_if_available: list[str] = Field(default_factory=list, description="tasks whose outputs are optional")
    predicted_state: Literal[AgentState.READY, AgentState.BLOCKED, AgentState.SKIPPED]
    reasons: list[MissingInput] = Field(default_factory=list)
    skip_reason: str | None = None
    visual: bool = False
    resources: list[str] = Field(default_factory=list, description="exclusive slots held while running")
    device: Literal["cpu", "cuda", "none"] = "none"
    timeout_s: float | None = Field(default=None, gt=0)
    max_attempts: int = Field(default=1, ge=1, le=5)

    @model_validator(mode="after")
    def _r(self) -> PlannedTask:
        if self.predicted_state is AgentState.BLOCKED and not self.reasons:
            raise ValueError("a BLOCKED task needs reasons")
        if self.predicted_state is AgentState.SKIPPED and not self.skip_reason:
            raise ValueError("a SKIPPED task needs a skip_reason")
        return self


class ExecutionPlan(Contract):
    plan_id: str = Field(pattern=PLAN_ID_PATTERN)
    survey_id: str
    graph_version: str
    planner: Literal["deterministic"]  # no LLM-assisted planning (see docs/ORCHESTRATION.md)
    targets: list[str] = Field(default_factory=list)
    inspection: SurveyInspection
    tasks: list[PlannedTask]
    max_workers: int = Field(ge=1, le=8)
    created_utc: UtcDatetime


class TaskTelemetry(Contract):
    """Measured execution data of one task attempt sequence (M26). Process-level resources: attributable to the task
    when ``concurrent_tasks`` is 1."""

    agent_id: str
    agent_version: str
    margatlas_version: str
    state: str
    attempts: int = Field(ge=0)
    depends_on: list[str] = Field(default_factory=list)
    uses_if_available: list[str] = Field(default_factory=list)
    inputs: dict[str, str | None] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list, description="evidence refs (run ids / files) the task generated")
    tool_calls: list[dict] = Field(default_factory=list, description="tool, engine module, status, duration")
    model_versions: dict[str, str] = Field(default_factory=dict)
    device: str = "none"
    queue_wait_s: float | None = Field(default=None, ge=0, description="ready -> dispatched")
    duration_s: float | None = Field(default=None, ge=0)
    resources: dict = Field(default_factory=dict, description="ResourceMonitor result: CPU, RSS, GPU memory")
    concurrent_tasks: int = Field(ge=1, default=1)
    failure_reason: str | None = None
    failure_code: str | None = None


class TaskRecord(Contract):
    task_id: str = Field(pattern=TASK_ID_PATTERN)
    task: str
    agent_id: str
    capability: str | None
    state: AgentState
    attempts: int = Field(ge=0)
    restored_from_checkpoint: bool = False
    started_utc: UtcDatetime | None = None
    finished_utc: UtcDatetime | None = None
    outputs: dict[str, str] = Field(default_factory=dict, description="artefact name -> run id")
    reason: str | None = Field(default=None, description="why it did not complete (skip, block, failure)")
    errors: list[AgentError] = Field(default_factory=list)
    result: AgentResult | None = None
    telemetry: TaskTelemetry | None = None


class SurveyResult(Contract):
    """The consolidated result of one orchestrated survey."""

    plan_id: str = Field(pattern=PLAN_ID_PATTERN)
    survey_id: str
    state: Literal["completed", "partial", "review_required", "failed", "cancelled"]
    tasks: list[TaskRecord]
    artefacts: dict[str, str] = Field(default_factory=dict, description="artefact name -> run id")
    completed: list[str] = Field(default_factory=list)
    skipped: dict[str, str] = Field(default_factory=dict)
    blocked: dict[str, str] = Field(default_factory=dict)
    failed: dict[str, str] = Field(default_factory=dict)
    cancelled: list[str] = Field(default_factory=list)
    review_reasons: list[str] = Field(default_factory=list)
    data_status: str
    started_utc: UtcDatetime
    finished_utc: UtcDatetime
