"""Agent registry and capability discovery.

Registration checks every specification against the tool registry and the contract registry: allowed tools exist,
named record contracts exist, dependencies exist and are acyclic, and every run an agent needs is produced by some
agent. Discovery answers "which agent can do X" and "what can run on this machine" from tool probes only; an agent
is never reported as working because its class exists (``last_state`` is set only by a real execution).
"""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from ..contracts.agents import AgentAvailability, AgentSpec, InputKind, MissingCapability
from .base import BaseAgent
from .tools import ToolRegistry

CONFIG_KINDS = {
    InputKind.device_calibration: "device calibration",
    InputKind.mount_calibration: "mount calibration",
    InputKind.damage_model: "damage model",
    InputKind.asset_model: "asset model",
    InputKind.db_session: "database",
    InputKind.question: "question",
    InputKind.survey_record: "survey imported in the database",
    InputKind.review_events: "engineer review events",
}


class RegistrationError(ValueError):
    pass


class AgentRegistry:
    def __init__(self, tools: ToolRegistry):
        self.tools = tools
        self._agents: dict[str, BaseAgent] = {}

    # ------------------------------------------------------------------ registration
    def register(self, agent: BaseAgent) -> BaseAgent:
        from ..contracts import CONTRACTS

        sp: AgentSpec = agent.spec
        if sp.agent_id in self._agents:
            raise RegistrationError(f"agent {sp.agent_id!r} already registered")
        if any(a.spec.number == sp.number for a in self._agents.values()):
            raise RegistrationError(f"role number {sp.number} already registered")
        unknown = [t for t in sp.allowed_tools if t not in self.tools]
        if unknown:
            raise RegistrationError(f"{sp.agent_id}: unknown tools {unknown}")
        for o in sp.outputs:
            bad = [c for c in o.contracts if c not in CONTRACTS]
            if bad:
                raise RegistrationError(f"{sp.agent_id}: output {o.name} names unknown contracts {bad}")
        for i in sp.inputs:
            if i.contract and i.contract not in CONTRACTS:
                raise RegistrationError(f"{sp.agent_id}: input {i.name} names unknown contract {i.contract}")
        self._agents[sp.agent_id] = agent
        return agent

    def validate(self) -> None:
        """Whole-roster checks, after every agent is registered."""
        for a in self._agents.values():
            for dep in (*a.spec.requires, *a.spec.after):
                if dep not in self._agents:
                    raise RegistrationError(f"{a.agent_id}: depends on unregistered agent {dep!r}")
        prod = self.producers()
        for a in self._agents.values():
            for i in a.spec.inputs:
                if i.kind is InputKind.run and i.name not in prod:
                    raise RegistrationError(f"{a.agent_id}: input run {i.name!r} is produced by no agent")
        try:
            tuple(self._graph().static_order())
        except CycleError as e:
            raise RegistrationError(f"dependency cycle: {e.args[1]}") from e

    # ------------------------------------------------------------------ lookup
    def get(self, agent_id: str) -> BaseAgent:
        return self._agents[agent_id]

    def __contains__(self, agent_id: str) -> bool:
        return agent_id in self._agents

    def __len__(self) -> int:
        return len(self._agents)

    def agents(self) -> list[BaseAgent]:
        return sorted(self._agents.values(), key=lambda a: a.spec.number)

    def specs(self) -> list[AgentSpec]:
        return [a.spec for a in self.agents()]

    def producers(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for a in self.agents():
            for o in a.spec.outputs:
                if o.kind == "run_directory":
                    if o.name in out:
                        raise RegistrationError(f"run {o.name!r} produced by {out[o.name]} and {a.agent_id}")
                    out[o.name] = a.agent_id
        return out

    def _graph(self, ids: set[str] | None = None) -> TopologicalSorter:
        g: TopologicalSorter = TopologicalSorter()
        for a in self.agents():
            if ids is not None and a.agent_id not in ids:
                continue
            g.add(a.agent_id, *[d for d in (*a.spec.requires, *a.spec.after) if ids is None or d in ids])
        return g

    def plan(self, include: list[str] | None = None) -> list[str]:
        """Specialists in dependency order (ties broken by role number); the orchestrator itself is excluded."""
        ids = {a.agent_id for a in self.agents() if a.spec.number != 1}
        if include is not None:
            ids &= set(include)
        deps = {a: {d for d in (*self.get(a).spec.requires, *self.get(a).spec.after) if d in ids} for a in ids}

        def key(a: str) -> tuple:  # file-based agents first, then database-backed ones; then the role number
            return (self.get(a).spec.resources.database, self.get(a).spec.number)

        order: list[str] = []
        while deps:
            ready = sorted((a for a, d in deps.items() if not d), key=key)
            if not ready:
                raise RegistrationError(f"dependency cycle among {sorted(deps)}")
            nxt = ready[0]
            order.append(nxt)
            del deps[nxt]
            for d in deps.values():
                d.discard(nxt)
        return order

    # ------------------------------------------------------------------ discovery
    def discover(
        self, capability: str | None = None, tool: str | None = None, contract: str | None = None
    ) -> list[dict]:
        """Capabilities matching the filters: which agent offers them, with which tools and output contracts."""
        out = []
        for a in self.agents():
            contracts = sorted({c for o in a.spec.outputs for c in o.contracts})
            for c in a.spec.capabilities:
                if capability and capability not in c.name:
                    continue
                if tool and tool not in c.tools:
                    continue
                if contract and contract not in contracts:
                    continue
                out.append(
                    {
                        "agent_id": a.agent_id,
                        "agent": a.spec.name,
                        "capability": c.name,
                        "description": c.description,
                        "tools": c.tools,
                        "optional": c.optional,
                        "modules": sorted({self.tools.get(t).spec.module for t in c.tools}),
                        "output_contracts": contracts,
                    }
                )
        return out

    def availability(self) -> list[AgentAvailability]:
        res = []
        for a in self.agents():
            unavailable, core_missing = [], False
            for c in a.spec.capabilities:
                for t in c.tools:
                    ok, why = self.tools.get(t).availability()
                    if not ok:
                        unavailable.append(MissingCapability(capability=c.name, reason=f"tool {t}: {why}",
                                                             unblock="install the missing dependency"))  # fmt: skip
                        core_missing |= not c.optional
            env = "tools_unavailable" if core_missing else "degraded" if unavailable else "tools_available"
            needs = sorted({CONFIG_KINDS[i.kind] for i in a.spec.inputs if i.kind in CONFIG_KINDS and i.required})
            res.append(
                AgentAvailability(
                    agent_id=a.agent_id,
                    number=a.spec.number,
                    name=a.spec.name,
                    version=a.spec.version,
                    environment=env,
                    unavailable=unavailable,
                    needs_configuration=needs,
                    validation_evidence=a.spec.validation_evidence,
                    last_state=a.status if a.last_result is not None else None,
                    reuses=a.spec.reuses,
                )
            )
        return res


def default_registry(tools: ToolRegistry | None = None) -> AgentRegistry:
    from .adapters import default_tools
    from .orchestrator import MasterSurveyOrchestrator
    from .roster import SPECIALISTS

    tools = tools or default_tools()
    reg = AgentRegistry(tools)
    reg.register(MasterSurveyOrchestrator(tools, reg))
    for cls in SPECIALISTS:
        reg.register(cls(tools))
    reg.validate()
    from .graph import validate_graph

    validate_graph(reg)
    return reg
