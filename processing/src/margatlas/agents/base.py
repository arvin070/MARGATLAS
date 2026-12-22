"""BaseAgent: identity, capabilities, input/output schemas, allowed tools, dependencies, resources, explicit states.

Life cycle of one execution::

    check(ctx)  -> ReadinessReport  READY | BLOCKED (missing inputs / tools, with how to unblock) | SKIPPED (n/a)
    execute(ctx) -> AgentResult     RUNNING while the adapters run, then
                                    COMPLETED | REVIEW_REQUIRED | SKIPPED | BLOCKED | FAILED

An agent never reports success because its class exists: a result is COMPLETED only after its tools ran and its
outputs were recorded. A tool failure is FAILED with the error; outputs that need an engineer's decision are
REVIEW_REQUIRED with the reasons.
"""

from __future__ import annotations

import hashlib
import json
import threading
import traceback
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

from pydantic import ValidationError

from .. import __version__
from ..contracts.agents import (
    AgentError,
    AgentEvidence,
    AgentResult,
    AgentSpec,
    AgentState,
    AgentTask,
    ConfidenceMetadata,
    InputKind,
    InputSpec,
    MissingCapability,
    MissingInput,
    ReadinessReport,
)
from ..contracts.common import _b32
from .tools import ToolFailure, ToolNotAllowed, ToolRegistry, ToolSession, ToolUnavailable


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class AgentContext:
    """The shared blackboard of one survey: configured inputs, live handles and the artefacts agents produced."""

    package: Path | None = None
    runs_dir: Path | None = None
    survey_id: str | None = None
    device_cal: Path | None = None
    mount_cal: Path | None = None
    damage_model_dir: Path | None = None
    asset_model_dir: Path | None = None
    review_events: Path | None = None
    session: Any = None  # SQLAlchemy session (database-backed agents)
    user: Any = None  # backend User on whose behalf the agents read
    question: str | None = None
    export_dir: Path | None = None
    export_formats: tuple[str, ...] = ("geojson", "html")
    package_dir_in_store: Path | None = None  # stored package for evidence in reports
    coworker_interpreter: Any = None
    params: dict = field(default_factory=lambda: {"sample_interval_s": 0.5})
    artefacts: dict[str, Path] = field(default_factory=dict)
    results: dict[str, AgentResult] = field(default_factory=dict)
    producers: dict[str, str] = field(default_factory=dict)  # artefact name -> producing agent id
    output_status: dict[str, AgentResult] = field(default_factory=dict)  # artefact -> result of its producing task
    unavailable: dict[str, tuple[str, str]] = field(default_factory=dict)  # artefact -> (reason, unblock) from tasks
    # the orchestrator did not dispatch (not applicable, blocked, failed, cancelled)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)  # concurrent task updates

    def __post_init__(self) -> None:
        if self.survey_id is None and self.manifest:
            self.survey_id = self.manifest.get("survey_id")

    @cached_property
    def manifest(self) -> dict | None:
        if self.package is None:
            return None
        try:
            return json.loads((Path(self.package) / "manifest.json").read_text())
        except (OSError, json.JSONDecodeError):
            return None

    @property
    def has_video(self) -> bool:
        return bool((self.manifest or {}).get("video_segments"))


class Skip(Exception):  # noqa: N818 - control flow: the agent does not apply
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class SubagentFailure(Exception):  # noqa: N818 - raised by the orchestrator when agents it ran failed
    pass


@dataclass
class Outcome:
    outputs: dict[str, Path | str] = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    missing_capabilities: list[MissingCapability] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    confidence: ConfidenceMetadata | None = None
    confidence_unavailable_reason: str | None = None
    evidence: list[AgentEvidence] = field(default_factory=list)


_weights_ok: dict[tuple, bool] = {}


def _check_model(d: Path, want_asset: bool) -> str | None:
    """None if ``d`` is a usable model directory of the wanted kind, else the reason."""
    d = Path(d)
    card_p = d / "model_card.json"
    if not card_p.is_file():
        return f"{d.name}: no model_card.json"
    try:
        card = json.loads(card_p.read_text())
    except json.JSONDecodeError as e:
        return f"{d.name}: model_card.json is not JSON ({e})"
    is_asset = card.get("kind") == "asset_detector"
    if is_asset != want_asset:
        return f"{d.name} is {'an asset' if is_asset else 'a damage'} model, not {'an asset' if want_asset else 'a damage'} model"
    w = d / "model.pt"
    if not w.is_file():
        return f"{d.name}: weights model.pt missing (weights are never in git; see docs/MODELS.md)"
    want = card.get("weights_sha256")
    if want:
        key = (str(w), w.stat().st_size, w.stat().st_mtime_ns)
        if key not in _weights_ok:
            from ..package.validate import sha256_file

            _weights_ok[key] = sha256_file(w) == want
        if not _weights_ok[key]:
            return f"{d.name}: weights SHA-256 does not match the model card"
    return None


class BaseAgent(ABC):
    spec: ClassVar[AgentSpec]

    def __init__(self, tools: ToolRegistry):
        self.tools = tools
        self.status: AgentState | None = None  # None = never checked in this process
        self.last_result: AgentResult | None = None

    # ------------------------------------------------------------------ identity shortcuts
    @property
    def agent_id(self) -> str:
        return self.spec.agent_id

    # ------------------------------------------------------------------ readiness
    def _producer_note(self, ctx: AgentContext, artefact: str) -> tuple[str, str]:
        if artefact in ctx.unavailable and artefact not in ctx.output_status:
            return ctx.unavailable[artefact]
        pid = ctx.producers.get(artefact)
        res = ctx.output_status.get(artefact) or (ctx.results.get(pid) if pid else None)
        if res is None:
            who = pid or "an upstream agent"
            return f"run '{artefact}' has not been produced", f"run the {who} agent first"
        if res.state.value in ("COMPLETED", "REVIEW_REQUIRED"):  # the producer ran but did not make this output
            cap = next(iter(res.missing_capabilities), None)
            if cap is not None:
                return (f"run '{artefact}' not produced: {pid} ran without its {cap.capability} capability ({cap.reason})",
                        cap.unblock)  # fmt: skip
            return f"run '{artefact}' not produced by {pid}", f"check the {pid} result"
        why = res.skip_reason or (res.readiness.missing[0].reason if res.readiness.missing else None)
        if res.errors:
            why = res.errors[0].message
        return (
            f"run '{artefact}' not available: {pid} ended {res.state.value}" + (f" ({why})" if why else ""),
            (res.readiness.missing[0].unblock if res.readiness.missing else f"resolve the {pid} result"),
        )

    def resolve(self, inp: InputSpec, ctx: AgentContext) -> tuple[str | None, MissingInput | None]:
        """Value recorded in the task for ``inp`` (or None), and the reason it is unusable (or None)."""
        k = inp.kind

        def miss(reason, unblock):
            return None, MissingInput(name=inp.name, reason=reason, unblock=unblock)

        if k is InputKind.survey_package:
            if ctx.package is None or not (Path(ctx.package) / "manifest.json").is_file():
                return miss("no survey package with a manifest.json", "provide the stored survey package directory")
            from ..contracts.capture import SurveyManifest

            try:
                SurveyManifest.model_validate_json((Path(ctx.package) / "manifest.json").read_text())
            except ValidationError as e:
                return miss(f"manifest.json does not match SurveyManifest: {e.errors()[0]['msg']}",
                            "re-export the package from the capture app")  # fmt: skip
            return str(ctx.package), None
        if k is InputKind.run:
            p = ctx.artefacts.get(inp.name)
            if p is None or not Path(p).is_dir():
                return miss(*self._producer_note(ctx, inp.name))
            return Path(p).name, None
        if k in (InputKind.device_calibration, InputKind.mount_calibration):
            p = ctx.device_cal if k is InputKind.device_calibration else ctx.mount_cal
            label = "device" if k is InputKind.device_calibration else "mount"
            if p is None or not Path(p).is_file():
                return miss(f"no {label} calibration registered for this survey",
                            f"run the {label} calibration (OPERATOR_GUIDE §2) and register it")  # fmt: skip
            if k is InputKind.device_calibration:
                from ..contracts.capture import DeviceCalibration as C
            else:
                from ..contracts.calibration import MountCalibration as C
            try:
                C.model_validate_json(Path(p).read_text())
            except (ValidationError, ValueError) as e:
                return miss(f"{label} calibration file does not validate as {C.__name__}: {e}",
                            f"re-run the {label} calibration")  # fmt: skip
            return str(p), None
        if k in (InputKind.damage_model, InputKind.asset_model):
            asset = k is InputKind.asset_model
            p = ctx.asset_model_dir if asset else ctx.damage_model_dir
            label = "asset" if asset else "damage"
            if p is None:
                return miss(f"no {label} model configured",
                            f"configure {'an' if asset else 'a'} {label} model directory (docs/MODELS.md); the engineer chooses the model")  # fmt: skip
            why = _check_model(Path(p), asset)
            if why:
                return miss(why, f"configure a valid {label} model directory (docs/MODELS.md)")
            return str(p), None
        if k is InputKind.review_events:
            if ctx.review_events is None:
                return miss("no review events file", "export ReviewEvents from the backend")
            if not Path(ctx.review_events).is_file():
                return miss(f"review events file not found: {ctx.review_events}", "export ReviewEvents again")
            return str(ctx.review_events), None
        if k is InputKind.db_session:
            if ctx.session is None:
                return miss("no database session", "run the agent through the backend with a database configured")
            return "provided", None
        if k is InputKind.user:
            if ctx.user is None:
                return miss("no authenticated user", "run the agent on behalf of a signed-in user")
            return f"{ctx.user.username} ({ctx.user.role})", None
        if k is InputKind.question:
            if not (ctx.question or "").strip():
                return miss("no question", "ask a question")
            return ctx.question, None
        if k is InputKind.survey_record:
            if ctx.session is None or ctx.user is None or not ctx.survey_id:
                return miss("survey record needs a database session, a user and a survey id",
                            "upload and process the survey through the backend")  # fmt: skip
            from ..backend.queries import is_visible

            if is_visible(ctx.session, ctx.user, ctx.survey_id) is None:
                return miss(f"survey {ctx.survey_id} is not in the database or not visible to {ctx.user.username}",
                            "upload the survey through the backend, or use an account that may read it")  # fmt: skip
            return ctx.survey_id, None
        raise AssertionError(k)

    def extra_readiness(self, ctx: AgentContext) -> tuple[list[MissingInput], list[MissingCapability], str | None]:
        """Agent-specific checks: (more missing inputs, missing optional capabilities, skip reason). The capability
        being checked is ``self.current_capability`` (None = the whole agent)."""
        return [], [], None

    def applicable(self, ctx: AgentContext) -> str | None:
        """Reason the agent (or ``self.current_capability``) does not apply to this survey at all, e.g. a visual
        analysis of a survey without camera data. Checked first: no configuration could make it apply."""
        return None

    def capability(self, name: str):
        for c in self.spec.capabilities:
            if c.name == name:
                return c
        raise KeyError(f"{self.agent_id} has no capability {name!r}")

    def check(self, ctx: AgentContext, capability: str | None = None) -> ReadinessReport:
        self.current_capability = capability
        cap = self.capability(capability) if capability else None
        na = self.applicable(ctx)
        if na:
            self._resolved = {}
            self.status = AgentState.SKIPPED
            return ReadinessReport(agent_id=self.agent_id, state=AgentState.SKIPPED, skip_reason=na,
                                   checked_utc=now())  # fmt: skip
        missing: list[MissingInput] = []
        resolved: dict[str, str | None] = {}
        wanted = set(cap.inputs) if cap and cap.inputs else None
        for inp in self.spec.inputs:
            if wanted is not None and inp.name not in wanted:
                continue
            val, m = self.resolve(inp, ctx)
            resolved[inp.name] = val
            if m is not None and (inp.required or wanted is not None):
                missing.append(m)
        caps: list[MissingCapability] = []
        for c in [cap] if cap else self.spec.capabilities:
            for t in c.tools:
                ok, why = self.tools.get(t).availability() if t in self.tools else (False, "tool not registered")
                if ok:
                    continue
                if c.optional:
                    caps.append(MissingCapability(capability=c.name, reason=f"tool {t}: {why}",
                                                  unblock="install the missing dependency"))  # fmt: skip
                else:
                    missing.append(MissingInput(name=f"tool:{t}", reason=why or "unavailable",
                                                unblock="install the missing dependency (README Setup)"))  # fmt: skip
        more, more_caps, skip = self.extra_readiness(ctx)  # always: so every missing input is listed at once
        missing += more
        caps += more_caps
        self._resolved = resolved
        if missing:
            state = AgentState.BLOCKED
        elif skip:
            state = AgentState.SKIPPED
        else:
            state = AgentState.READY
        rep = ReadinessReport(
            agent_id=self.agent_id,
            state=state,
            missing=missing,
            missing_capabilities=caps,
            skip_reason=skip if state is AgentState.SKIPPED else None,
            checked_utc=now(),
        )
        self.status = state
        return rep

    # ------------------------------------------------------------------ execution
    @abstractmethod
    def run(self, ctx: AgentContext, tools: ToolSession, outcome: Outcome) -> None:
        """Call the allowed tools and fill ``outcome``; raise ``Skip`` when the agent does not apply."""

    def default_confidence(self, ctx: AgentContext, outcome: Outcome) -> None:
        if outcome.confidence is not None or outcome.confidence_unavailable_reason:
            return
        runs = [Path(p) for p in outcome.outputs.values() if isinstance(p, Path) and Path(p).is_dir()]
        if runs:
            from .inspect import summarise_runs

            outcome.confidence = summarise_runs(runs, self.spec.validation_evidence)
        else:
            outcome.confidence_unavailable_reason = "the agent produced no record files"

    def execute(
        self, ctx: AgentContext, params: dict | None = None, capability: str | None = None, task_id: str | None = None
    ) -> AgentResult:
        """Run the agent (or one capability, in task mode). ``task_id`` makes the task idempotent: the orchestrator
        derives it from the plan; standalone calls derive it from the resolved inputs."""
        started = now()
        rd = self.check(ctx, capability)
        tid = task_id or "atk_" + _b32(hashlib.sha256(json.dumps(
            [self.agent_id, self.spec.version, capability, ctx.survey_id, getattr(self, "_resolved", {}),
             sorted((params or {}).items(), key=str)], default=str).encode()).digest())  # fmt: skip
        task = AgentTask(
            task_id=tid,
            agent_id=self.agent_id,
            survey_id=ctx.survey_id,
            inputs=dict(getattr(self, "_resolved", {})),
            params={k: v for k, v in (params or {}).items() if isinstance(v, str | int | float | bool | type(None))},
            created_utc=started,
        )
        base = dict(
            inputs=dict(task.inputs),
            task_id=task.task_id,
            capability=capability,
            agent_id=self.agent_id,
            agent_version=self.spec.version,
            margatlas_version=__version__,
            survey_id=ctx.survey_id,
            readiness=rd,
            missing_capabilities=rd.missing_capabilities,
            started_utc=started,
        )
        if rd.state is not AgentState.READY:
            res = AgentResult(**base, state=rd.state, skip_reason=rd.skip_reason, finished_utc=now(),
                              confidence_unavailable_reason="not executed")  # fmt: skip
            return self._finish(ctx, res)
        self.status = AgentState.RUNNING
        allowed = self.capability(capability).tools if capability else self.spec.allowed_tools
        session = self.tools.session(self.agent_id, allowed)
        out = Outcome(missing_capabilities=list(rd.missing_capabilities))
        err: AgentError | None = None
        try:
            self.run(ctx, session, out)
        except Skip as s:
            res = AgentResult(**(base | {"missing_capabilities": out.missing_capabilities}), state=AgentState.SKIPPED,
                              skip_reason=s.reason, tool_calls=session.calls, details=out.details, finished_utc=now(),
                              confidence_unavailable_reason="skipped")  # fmt: skip
            return self._finish(ctx, res)
        except SubagentFailure as e:
            err = AgentError(code="SUBAGENT_FAILED", message=str(e)[:4000])
        except ToolFailure as e:
            err = AgentError(code="TOOL_FAILED", message=str(e)[:4000], tool=e.tool,
                             exception_type=type(e.exc).__name__, trace_tail=e.trace)  # fmt: skip
        except ToolNotAllowed as e:
            err = AgentError(code="TOOL_NOT_ALLOWED", message=str(e), tool=e.tool)
        except ToolUnavailable as e:
            err = AgentError(code="TOOL_UNAVAILABLE", message=str(e), tool=e.tool)
        except Exception as e:  # noqa: BLE001 - an adapter bug is a FAILED result, never a crash of the orchestrator
            err = AgentError(code="AGENT_ERROR", message=f"{type(e).__name__}: {e}"[:4000],
                             exception_type=type(e).__name__, trace_tail=traceback.format_exc()[-2000:])  # fmt: skip
        if err is not None:
            res = AgentResult(**(base | {"missing_capabilities": out.missing_capabilities}), state=AgentState.FAILED,
                              errors=[err], tool_calls=session.calls, details=out.details, finished_utc=now(),
                              confidence_unavailable_reason="execution failed")  # fmt: skip
            return self._finish(ctx, res)
        outputs: dict[str, str] = {}
        evidence = list(out.evidence)
        for name, val in out.outputs.items():
            if isinstance(val, Path) and val.is_dir():
                with ctx.lock:
                    ctx.artefacts[name] = val
                outputs[name] = val.name
                rj = val / "run.json"
                from ..package.validate import sha256_file

                evidence.append(AgentEvidence(kind="run_directory", ref=val.name,
                                              sha256=sha256_file(rj) if rj.is_file() else None,
                                              note=f"{name}; sha256 of run.json" if rj.is_file() else name))  # fmt: skip
            elif isinstance(val, Path):
                outputs[name] = val.name
                from ..package.validate import sha256_file

                evidence.append(AgentEvidence(kind="report", ref=val.name, sha256=sha256_file(val)))
            else:
                outputs[name] = str(val)
        self.default_confidence(ctx, out)
        state = AgentState.REVIEW_REQUIRED if out.review_reasons else AgentState.COMPLETED
        res = AgentResult(
            **(base | {"missing_capabilities": out.missing_capabilities}),
            state=state,
            outputs=outputs,
            evidence=evidence,
            confidence=out.confidence,
            confidence_unavailable_reason=None if out.confidence else out.confidence_unavailable_reason,
            tool_calls=session.calls,
            review_reasons=out.review_reasons,
            details=out.details,
            finished_utc=now(),
        )
        return self._finish(ctx, res)

    def _finish(self, ctx: AgentContext, res: AgentResult) -> AgentResult:
        self.status = res.state
        self.last_result = res
        cap = self.capability(res.capability) if res.capability else None
        names = (
            (cap.outputs if cap and cap.outputs else [o.name for o in self.spec.outputs])
            if cap
            else [o.name for o in self.spec.outputs]
        )
        with ctx.lock:
            ctx.results[self.agent_id] = res
            for n in names:
                ctx.output_status[n] = res
        return res
