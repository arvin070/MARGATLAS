"""Tool registry: allow-listed tools (existing engines behind adapters), availability probes and logged invocation.

A tool is *available* only when everything it needs is present on this machine (Python modules, programs). An agent
may call only the tools in its ``allowed_tools``; every call (allowed or refused) is logged as a ``ToolCall``.
"""

from __future__ import annotations

import importlib.util
import shutil
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ..contracts.agents import ToolCall, ToolSpec


class ToolNotAllowed(PermissionError):
    def __init__(self, agent_id: str, tool: str):
        super().__init__(f"agent {agent_id} may not call tool {tool!r}")
        self.agent_id, self.tool = agent_id, tool


class ToolUnavailable(RuntimeError):
    def __init__(self, tool: str, reason: str):
        super().__init__(f"tool {tool!r} unavailable: {reason}")
        self.tool, self.reason = tool, reason


class ToolFailure(RuntimeError):
    def __init__(self, tool: str, exc: BaseException, trace: str):
        super().__init__(f"tool {tool!r} failed: {type(exc).__name__}: {exc}")
        self.tool, self.exc, self.trace = tool, exc, trace


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Tool:
    spec: ToolSpec
    fn: Callable

    def availability(self) -> tuple[bool, str | None]:
        missing_py = [m for m in self.spec.python_modules if importlib.util.find_spec(m) is None]
        missing_bin = [b for b in self.spec.executables if shutil.which(b) is None]
        if missing_py or missing_bin:
            parts = []
            if missing_py:
                parts.append("Python modules not installed: " + ", ".join(missing_py))
            if missing_bin:
                parts.append("programs not on PATH: " + ", ".join(missing_bin))
            return False, "; ".join(parts)
        return True, None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, spec: ToolSpec, fn: Callable) -> None:
        if spec.name in self._tools:
            raise ValueError(f"tool {spec.name!r} registered twice")
        self._tools[spec.name] = Tool(spec, fn)

    def replace(self, name: str, fn: Callable) -> None:
        """Swap the implementation of a registered tool (tests: inject a failure or a recorded engine output)."""
        self._tools[name] = Tool(self._tools[name].spec, fn)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Tool:
        return self._tools[name]

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[ToolSpec]:
        return [self._tools[n].spec for n in self.names()]

    def session(self, agent_id: str, allowed: list[str]) -> ToolSession:
        return ToolSession(self, agent_id, frozenset(allowed))


def _existing_run(e: FileExistsError) -> Path:
    from ..backend.pipeline import _existing  # same reuse rule as the backend pipeline

    return _existing(e)


@dataclass
class ToolSession:
    """Calls made by one agent execution."""

    registry: ToolRegistry
    agent_id: str
    allowed: frozenset[str]
    calls: list[ToolCall] = field(default_factory=list)

    def call(self, name: str, *args, **kwargs):
        t0, started = time.perf_counter(), _now()
        if name not in self.allowed or name not in self.registry:
            self.calls.append(
                ToolCall(tool=name, status="refused", started_utc=started, duration_s=0.0, error="not in allowed_tools")
            )
            raise ToolNotAllowed(self.agent_id, name)
        tool = self.registry.get(name)
        ok, why = tool.availability()
        if not ok:
            self.calls.append(
                ToolCall(tool=name, status="refused", started_utc=started, duration_s=0.0, error=f"unavailable: {why}")
            )
            raise ToolUnavailable(name, why or "unavailable")
        try:
            out = tool.fn(*args, **kwargs)
            status = "ok"
        except FileExistsError as e:  # deterministic run id already finished: reuse (resume semantics of M14)
            out, status = _existing_run(e), "reused"
        except Exception as e:  # noqa: BLE001 - recorded, then raised as a ToolFailure
            tb = traceback.format_exc()[-2000:]
            self.calls.append(
                ToolCall(
                    tool=name,
                    status="failed",
                    started_utc=started,
                    duration_s=time.perf_counter() - t0,
                    error=f"{type(e).__name__}: {e}"[:4000],
                )
            )
            raise ToolFailure(name, e, tb) from e
        ref = out.name if isinstance(out, Path) else None
        self.calls.append(
            ToolCall(tool=name, status=status, started_utc=started, duration_s=time.perf_counter() - t0, output=ref)
        )
        return out
