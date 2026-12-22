"""M21 agent framework: deterministic agents around the existing M01-M20 engines.

* ``contracts.agents`` - typed specifications, tasks, readiness reports and results;
* ``tools`` / ``adapters`` - allow-listed tools (existing engines) with availability probes and logged calls;
* ``base`` - BaseAgent and the shared survey context;
* ``roster`` / ``orchestrator`` - the 14 agents;
* ``registry`` - registration checks, dependency planning and capability discovery.

No agent is a language model. The only model in the system stays the optional local interpreter of the existing
M20 CoWorker, which the AI Government CoWorker agent reuses.
"""

from .base import AgentContext, BaseAgent
from .registry import AgentRegistry, default_registry

__all__ = ["AgentContext", "AgentRegistry", "BaseAgent", "default_registry"]
