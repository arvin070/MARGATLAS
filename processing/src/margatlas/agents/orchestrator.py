"""Agent 1, the Master Survey Orchestrator: plans the specialist agents in dependency order and runs them one at a
time (one laptop, 6 GB VRAM), on the shared survey context.

A failure or a block stops only the agents that need that output: each agent checks its own inputs, so independent
branches still run. The backend job path (``backend/pipeline.run_pipeline``) is unchanged by M21.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..contracts.agents import AgentSpec, AgentState, Capability, ResourceRequirements
from .base import AgentContext, BaseAgent, Outcome, SubagentFailure
from .tools import ToolSession

if TYPE_CHECKING:
    from .registry import AgentRegistry


class MasterSurveyOrchestrator(BaseAgent):
    spec = AgentSpec(
        agent_id="master_survey_orchestrator",
        number=1,
        name="Master Survey Orchestrator",
        version="0.1.0",
        role="Plans the specialist agents for one survey from their declared dependencies, runs them sequentially, "
        "and reports every agent's state with the reasons; never runs an agent whose inputs are missing.",
        capabilities=[
            Capability(name="dependency_planning", description="topological order over requires / after"),
            Capability(name="sequential_execution", description="one agent at a time on the shared context"),
            Capability(name="state_aggregation", description="per-agent states, blocks and review reasons"),
        ],
        resources=ResourceRequirements(peak_ram_basis="the largest agent it runs; agents run one at a time"),
        validation_evidence="synthetic_only",
        validation_ref="processing/tests/test_agents.py (parity with the backend pipeline on synthetic surveys)",
        reuses="backend pipeline stage order (M14)",
        never=["mark an agent completed that did not run", "approve anything"],
    )

    def __init__(self, tools, registry: AgentRegistry):
        super().__init__(tools)
        self.registry = registry

    def run(self, ctx: AgentContext, tools: ToolSession, out: Outcome) -> None:
        ctx.producers = self.registry.producers()
        order = self.registry.plan(include=self.include)
        states: dict[str, str] = {}
        for aid in order:
            res = self.registry.get(aid).execute(ctx, ctx.params)
            states[aid] = res.state.value
            if res.state is AgentState.REVIEW_REQUIRED:
                out.review_reasons += [f"{aid}: {r}" for r in res.review_reasons]
        out.details = {
            "plan": order,
            "states": states,
            "counts": {
                s.value: sum(v == s.value for v in states.values()) for s in AgentState if s.value in states.values()
            },
            "blocked": {
                a: [m.model_dump() for m in ctx.results[a].readiness.missing]
                for a, s in states.items()
                if s == AgentState.BLOCKED.value
            },  # fmt: skip
            "skipped": {a: ctx.results[a].skip_reason for a, s in states.items() if s == AgentState.SKIPPED.value},
            "missing_capabilities": {
                a: [c.model_dump() for c in ctx.results[a].missing_capabilities]
                for a in states
                if ctx.results[a].missing_capabilities
            },  # fmt: skip
        }
        out.confidence_unavailable_reason = "coordination only; see each agent's result"
        failed = [a for a, s in states.items() if s == AgentState.FAILED.value]
        if failed:
            raise SubagentFailure("; ".join(f"{a}: {ctx.results[a].errors[0].message}" for a in failed))

    include: list[str] | None = None  # restrict the plan (None = every specialist)
