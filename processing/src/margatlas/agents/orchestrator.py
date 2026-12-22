"""Agent 1, the Master Survey Orchestrator (M22): inspects the survey, plans the validated task graph, dispatches
the tasks to the specialist agents, monitors them, triggers dependants, handles missing inputs and failures, and
produces one consolidated survey result. The backend processing job runs through it (``backend/pipeline.py``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..contracts.agents import AgentSpec, Capability, ResourceRequirements
from .base import AgentContext, BaseAgent, Outcome, SubagentFailure
from .executor import ExecutionOptions, execute_plan
from .planner import plan_survey
from .tools import ToolSession

if TYPE_CHECKING:
    from .registry import AgentRegistry


def orchestrate(
    ctx: AgentContext,
    registry: AgentRegistry,
    targets: list[str] | None = None,
    *,
    max_workers: int = 1,
    max_attempts: int = 1,
    allow_gpu: bool = False,
    timeouts: dict[str, float] | None = None,
    options: ExecutionOptions | None = None,
):
    """Plan and execute: returns (ExecutionPlan, SurveyResult)."""
    plan = plan_survey(ctx, registry, targets, max_workers=max_workers, max_attempts=max_attempts,
                       allow_gpu=allow_gpu, timeouts=timeouts)  # fmt: skip
    return plan, execute_plan(plan, ctx, registry, options)


class MasterSurveyOrchestrator(BaseAgent):
    spec = AgentSpec(
        agent_id="master_survey_orchestrator",
        number=1,
        name="Master Survey Orchestrator",
        version="0.2.0",
        role="Inspects the survey package, plans the validated task graph (scientific prerequisites enforced), "
        "dispatches tasks to the specialist agents with bounded parallelism and exclusive model / GPU / database "
        "slots, retries, times out, checkpoints and consolidates the survey result.",
        capabilities=[
            Capability(name="survey_inspection", description="camera / GNSS / IMU, calibrations, models"),
            Capability(name="dependency_planning", description="deterministic plan over the validated task graph"),
            Capability(name="task_dispatch", description="bounded parallel execution with resource slots"),
            Capability(name="result_consolidation", description="one SurveyResult with every task's state"),
        ],
        resources=ResourceRequirements(peak_ram_basis="the largest task it runs; default one task at a time"),
        validation_evidence="synthetic_only",
        validation_ref="processing/tests/test_orchestration.py (synthetic complete / partial / failing surveys)",
        reuses="M14 job queue and pipeline stage names",
        never=["dispatch a task whose prerequisites failed or are missing", "approve anything"],
    )

    include: list[str] | None = None  # targets (None = the processing tasks)

    def __init__(self, tools, registry: AgentRegistry):
        super().__init__(tools)
        self.registry = registry

    def applicable(self, ctx):
        return None if ctx.package is not None else "no survey package"

    def run(self, ctx: AgentContext, tools: ToolSession, out: Outcome) -> None:
        plan, res = orchestrate(ctx, self.registry, self.include, max_workers=int(ctx.params.get("max_workers", 1)))
        out.details = {
            "plan_id": plan.plan_id,
            "plan": [t.task for t in plan.tasks],
            "states": {r.task: r.state.value for r in res.tasks},
            "result_state": res.state,
            "skipped": res.skipped,
            "blocked": res.blocked,
            "failed": res.failed,
            "missing_capabilities": {
                r.task: [c.model_dump() for c in r.result.missing_capabilities]
                for r in res.tasks
                if r.result and r.result.missing_capabilities
            },  # fmt: skip
        }
        out.review_reasons += res.review_reasons
        out.confidence_unavailable_reason = "coordination only; see each task's result"
        if res.failed:
            raise SubagentFailure("; ".join(f"{k}: {v}" for k, v in res.failed.items()))
