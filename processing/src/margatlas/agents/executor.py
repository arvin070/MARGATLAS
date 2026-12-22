"""Plan execution (M22 steps 7-12): dispatch to agents, monitoring, dependent triggering, failures, checkpoints.

* **Dependency enforcement:** the plan is validated first (``validate_plan``); at dispatch time a task runs only if
  every prerequisite task succeeded (else it is BLOCKED with the reason, without calling its agent), and the agent
  re-checks its own inputs (BaseAgent.check) before any tool runs.
* **Bounded parallelism:** at most ``max_workers`` tasks at once (default 1 on this laptop); exclusive slots keep
  large models (detectors, the local LLM), the GPU and the database session to one task each, and each agent runs
  one task at a time. Large models are therefore never loaded simultaneously.
* **Retries:** a FAILED task is retried up to ``max_attempts``; engines are deterministic, so retries help only
  transient faults, and finished engine runs are reused.
* **Timeouts are soft:** a task over its timeout is recorded FAILED (TIMEOUT) and its dependants are blocked, but
  Python cannot kill a running thread: the abandoned thread finishes in the background, keeps its resource slots
  until then, and its late result is discarded (a finished engine run directory may still appear and be reused).
  The backend worker's job lease is the hard limit for a stuck worker process.
* **Cancellation is cooperative:** no new task is dispatched; running tasks finish; the rest are CANCELLED.
* **Checkpoints:** each finished task is appended to ``<checkpoint_dir>/<plan_id>.jsonl``. Re-running the same plan
  restores successful tasks whose run directories still exist instead of executing them again (idempotent task ids).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from ..contracts.agents import SUCCESS_STATES, AgentError, AgentResult, AgentState
from ..contracts.orchestration import ExecutionPlan, PlannedTask, SurveyResult, TaskRecord, TaskTelemetry
from ..obs.logs import event
from .base import AgentContext, now
from .graph import BY_NAME

SLOTS = {"large_model": 1, "gpu": 1, "database": 1}


class PlanViolation(ValueError):
    def __init__(self, violations: list[str]):
        super().__init__("plan violates the task graph: " + "; ".join(violations))
        self.violations = violations


@dataclass
class ExecutionOptions:
    max_workers: int | None = None  # None: the plan's value
    cancel: Callable[[], bool] | None = None
    progress: Callable[[list[TaskRecord]], None] | None = None
    checkpoint_dir: Path | None = None
    inject_failure: str | None = None  # testing hook (the backend's fail_at_stage)
    retry_backoff_s: float = 0.0
    poll_s: float = 0.05
    on_start: Callable[[str], None] | None = None  # task name, when dispatched (live "active tasks")
    measure_gpu: bool | None = None  # None: when nvidia-smi exists


@dataclass
class _Run:
    task: PlannedTask
    attempts: int = 0
    started: object = None
    future: Future | None = None
    deadline: float | None = None
    record: TaskRecord | None = None
    held: list[str] = field(default_factory=list)
    ready_at: float | None = None
    dispatched_at: float | None = None
    mon: list[dict] = field(default_factory=list)
    concurrent: int = 1


def _observed(fn, *args):
    """Run one attempt inside a ResourceMonitor; never raises (the exception is returned)."""
    from ..obs.resources import ResourceMonitor

    with ResourceMonitor(gpu=_GPU[0]) as m:
        try:
            res, exc = fn(*args), None
        except Exception as e:  # noqa: BLE001
            res, exc = None, e
    return res, m.result, exc


_GPU: list[bool | None] = [None]


def _telemetry(t: PlannedTask, r: TaskRecord, run: _Run | None, registry) -> TaskTelemetry:
    from .. import __version__

    agent = registry.get(t.agent_id)
    res = r.result
    calls = []
    for c in res.tool_calls if res else []:
        spec = agent.tools.get(c.tool).spec if c.tool in agent.tools else None
        calls.append({"tool": c.tool, "module": spec.module if spec else None, "engine": spec.engine if spec else None,
                      "status": c.status, "duration_s": round(c.duration_s, 3), "output": c.output})  # fmt: skip
    models = {k: str(v) for k, v in ((res.details if res else {}) or {}).items()
              if k in ("model_id", "model_status", "device") and v is not None}  # fmt: skip
    mon = run.mon if run else []
    agg: dict = {}
    if mon:
        agg = {"attempts": mon, "wall_s": round(sum(m["wall_s"] for m in mon), 3),
               "cpu_s": round(sum(m["cpu_s"] + m["cpu_children_s"] for m in mon), 3),
               "rss_peak_mib": max(m["rss_peak_mib"] for m in mon),
               "gpu_process_peak_mib": max((m["gpu_process_peak_mib"] or 0 for m in mon), default=None)
               if any(m["gpu_process_peak_mib"] is not None for m in mon) else None,
               "gpu_device_used_peak_mib": max((m["gpu_device_used_peak_mib"] or 0 for m in mon), default=None)
               if any(m["gpu_device_used_peak_mib"] is not None for m in mon) else None}  # fmt: skip
    err = r.errors[0] if r.errors else None
    return TaskTelemetry(
        agent_id=t.agent_id, agent_version=agent.spec.version, margatlas_version=__version__, state=r.state.value,
        attempts=r.attempts, depends_on=list(t.depends_on), uses_if_available=list(t.uses_if_available),
        inputs=dict(res.inputs) if res else {}, outputs=dict(r.outputs),
        evidence=[e.ref for e in res.evidence] if res else [], tool_calls=calls, model_versions=models,
        device=t.device,
        queue_wait_s=round(run.dispatched_at - run.ready_at, 3) if run and run.ready_at and run.dispatched_at else None,
        duration_s=agg.get("wall_s"), resources=agg, concurrent_tasks=run.concurrent if run else 1,
        failure_reason=r.reason if r.state.value in ("FAILED", "BLOCKED", "CANCELLED", "SKIPPED") else None,
        failure_code=err.code if err else None,
    )  # fmt: skip


def _rec(t: PlannedTask, state: AgentState, attempts: int, *, reason=None, errors=(), result: AgentResult | None = None,
         started=None, restored=False) -> TaskRecord:  # fmt: skip
    return TaskRecord(
        task_id=t.task_id, task=t.task, agent_id=t.agent_id, capability=t.capability, state=state, attempts=attempts,
        restored_from_checkpoint=restored, started_utc=started, finished_utc=now(),
        outputs=dict(result.outputs) if result else {}, reason=reason, errors=list(errors), result=result,
    )  # fmt: skip


def _reason(res: AgentResult) -> str | None:
    if res.state is AgentState.SKIPPED:
        return res.skip_reason
    if res.state is AgentState.BLOCKED:
        return "; ".join(f"{m.name}: {m.reason}" for m in res.readiness.missing)
    if res.errors:
        return res.errors[0].message
    return None


def _load_checkpoint(plan: ExecutionPlan, ctx: AgentContext, d: Path | None) -> dict[str, TaskRecord]:
    if d is None:
        return {}
    f = Path(d) / f"{plan.plan_id}.jsonl"
    if not f.is_file():
        return {}
    ok: dict[str, TaskRecord] = {}
    ids = {t.task: t.task_id for t in plan.tasks}
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            r = TaskRecord.model_validate_json(line)
        except ValueError:
            continue  # a torn last line from an interrupted write
        if ids.get(r.task) != r.task_id:
            continue
        if r.state in SUCCESS_STATES and all(
            (Path(ctx.runs_dir) / plan.survey_id / rid).is_dir() for rid in r.outputs.values() if rid.startswith("run_")
        ):
            ok[r.task] = r
        else:
            ok.pop(r.task, None)
    return ok


def execute_plan(
    plan: ExecutionPlan, ctx: AgentContext, registry, opts: ExecutionOptions | None = None
) -> SurveyResult:
    from .planner import validate_plan

    opts = opts or ExecutionOptions()
    bad = validate_plan(plan)
    if bad:
        raise PlanViolation(bad)
    started = now()
    ctx.producers = registry.producers()
    ck = Path(opts.checkpoint_dir) if opts.checkpoint_dir else None
    if ck:
        ck.mkdir(parents=True, exist_ok=True)
    done: dict[str, TaskRecord] = {}

    unblock = {t.task: (t.reasons[0].unblock if t.reasons else "none: not applicable to this survey")
               for t in plan.tasks}  # fmt: skip

    by_task = {t.task: t for t in plan.tasks}

    def finish(r: TaskRecord, run: _Run | None = None) -> None:
        if r.telemetry is None and not r.restored_from_checkpoint:
            r = r.model_copy(update={"telemetry": _telemetry(by_task[r.task], r, run, registry)})
        tel = r.telemetry
        event("task_finished", task=r.task, task_id=r.task_id, agent=r.agent_id, state=r.state.value,
              attempts=r.attempts, duration_s=tel.duration_s if tel else None,
              failure_code=tel.failure_code if tel else None, plan_id=plan.plan_id, survey_id=plan.survey_id)  # fmt: skip
        done[r.task] = r
        if r.state not in SUCCESS_STATES and r.result is None:
            for name in BY_NAME[r.task].outputs:
                ctx.unavailable[name] = (f"task {r.task} ended {r.state.value}: {r.reason}", unblock[r.task])
        if ck:
            with (ck / f"{plan.plan_id}.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(r.model_dump_json() + "\n")
        if opts.progress:
            opts.progress([done[t.task] for t in plan.tasks if t.task in done])

    for task, r in _load_checkpoint(plan, ctx, ck).items():  # restore, do not re-run
        if task == opts.inject_failure:  # the test hook must reach the task
            continue
        for name, rid in r.outputs.items():
            if rid.startswith("run_"):
                ctx.artefacts[name] = Path(ctx.runs_dir) / plan.survey_id / rid
        if r.result is not None:
            ctx.results[r.agent_id] = r.result
            for name in BY_NAME[task].outputs:
                ctx.output_status[name] = r.result
        done[task] = r.model_copy(update={"restored_from_checkpoint": True})
    if opts.progress and done:
        opts.progress([done[t.task] for t in plan.tasks if t.task in done])

    workers = max(1, opts.max_workers or plan.max_workers)
    if workers > 1:
        from ..obs.resources import bounded_workers

        workers, why = bounded_workers(workers)
        event("concurrency_bounded", workers=workers, reason=why, plan_id=plan.plan_id)
    _GPU[0] = opts.measure_gpu
    event("plan_started", plan_id=plan.plan_id, survey_id=plan.survey_id, tasks=len(plan.tasks), workers=workers)
    free = dict(SLOTS)
    busy_agents: set[str] = set()
    pending = [_Run(t) for t in plan.tasks if t.task not in done]
    running: list[_Run] = []
    abandoned: list[_Run] = []
    cancelled = False
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="margatlas-task")

    def release(run: _Run) -> None:
        for s in run.held:
            free[s] += 1
        busy_agents.discard(run.task.agent_id)
        run.held = []

    def dispatch(run: _Run) -> None:
        t = run.task
        run.attempts += 1
        run.started = run.started or now()
        run.held = [s for s in t.resources if s in free]
        for s in run.held:
            free[s] -= 1
        busy_agents.add(t.agent_id)
        run.deadline = time.monotonic() + t.timeout_s if t.timeout_s else None
        run.dispatched_at = time.monotonic()
        run.concurrent = len(running) + 1
        ctx.params[f"device:{t.task}"] = t.device
        if opts.inject_failure == t.task:

            def boom():  # noqa: E306
                raise RuntimeError("injected failure (test)")

            run.future = pool.submit(_observed, boom)
        else:
            agent = registry.get(t.agent_id)
            run.future = pool.submit(_observed, agent.execute, ctx, ctx.params, t.capability, t.task_id)
        running.append(run)
        event("task_dispatched", task=t.task, task_id=t.task_id, agent=t.agent_id, attempt=run.attempts,
              device=t.device, concurrent=run.concurrent, plan_id=plan.plan_id)  # fmt: skip
        if opts.on_start:
            opts.on_start(t.task)

    try:
        while pending or running:
            if not cancelled and opts.cancel is not None and opts.cancel():
                cancelled = True
            if cancelled:
                for run in pending:
                    finish(_rec(run.task, AgentState.CANCELLED, run.attempts, reason="run cancelled before start",
                                errors=[AgentError(code="CANCELLED", message="cancelled before start")]))  # fmt: skip
                pending = []
            progressed = False
            for run in list(pending):
                t, g = run.task, BY_NAME[run.task.task]
                prereq = (*g.depends_on, *g.uses_if_available, *g.any_of)
                if any(d not in done for d in prereq if d in {x.task for x in plan.tasks}):
                    continue  # wait for prerequisites to finish
                if run.ready_at is None:
                    run.ready_at = time.monotonic()
                if t.predicted_state is AgentState.SKIPPED:
                    finish(_rec(t, AgentState.SKIPPED, 0, reason=t.skip_reason))
                elif t.predicted_state is AgentState.BLOCKED:
                    finish(_rec(t, AgentState.BLOCKED, 0, reason="; ".join(f"{m.name}: {m.reason}" for m in t.reasons)))
                else:
                    failed_deps = [d for d in g.depends_on if done[d].state not in SUCCESS_STATES]
                    no_det = g.any_of and not any(d in done and done[d].state in SUCCESS_STATES for d in g.any_of)
                    if failed_deps or no_det:  # dependency violation prevented: the agent is never called
                        why = "; ".join(f"needs task {d}, which ended {done[d].state.value}" for d in failed_deps)
                        if no_det:
                            why = (
                                (why + "; " if why else "")
                                + "no detection task succeeded: "
                                + ", ".join(f"{d} {done[d].state.value}" for d in g.any_of if d in done)
                            )
                        finish(_rec(t, AgentState.BLOCKED, 0, reason=why))
                    elif (len(running) < workers and t.agent_id not in busy_agents
                          and all(free.get(s, 1) > 0 for s in t.resources)):  # fmt: skip
                        dispatch(run)
                    else:
                        continue
                pending.remove(run)
                progressed = True
            if not running:
                if not progressed and pending:
                    raise RuntimeError(f"scheduler stalled with pending tasks {[r.task.task for r in pending]}")
                continue
            ready, _ = wait([r.future for r in running], timeout=opts.poll_s, return_when=FIRST_COMPLETED)
            for run in list(running):
                t = run.task
                if run.future in ready:
                    running.remove(run)
                    release(run)
                    res, mon, exc = run.future.result()
                    run.mon.append(mon)
                    err = None
                    if exc is not None:  # injected failure or an executor bug
                        err = AgentError(code="INJECTED_FAILURE" if "injected" in str(exc) else "AGENT_ERROR",
                                         message=f"{type(exc).__name__}: {exc}"[:4000])  # fmt: skip
                    failed = err is not None or res.state is AgentState.FAILED
                    if failed and run.attempts < t.max_attempts and not cancelled:
                        event("task_retry", task=t.task, task_id=t.task_id, attempt=run.attempts,
                              max_attempts=t.max_attempts, plan_id=plan.plan_id)  # fmt: skip
                        time.sleep(opts.retry_backoff_s)
                        pending.insert(0, run)
                        continue
                    if err is not None:
                        finish(_rec(t, AgentState.FAILED, run.attempts, reason=err.message, errors=[err],
                                    started=run.started), run)  # fmt: skip
                    else:
                        finish(_rec(t, res.state, run.attempts, reason=_reason(res), errors=res.errors, result=res,
                                    started=run.started), run)  # fmt: skip
                elif run.deadline is not None and time.monotonic() > run.deadline:
                    running.remove(run)
                    abandoned.append(run)  # keeps its slots until the thread really ends
                    run.future.add_done_callback(lambda _f, r=run: release(r))
                    finish(_rec(t, AgentState.FAILED, run.attempts, reason=f"timed out after {t.timeout_s} s",
                                errors=[AgentError(code="TIMEOUT", message=f"task exceeded {t.timeout_s} s; "
                                                   "the running thread cannot be killed and was abandoned")],
                                started=run.started), run)  # fmt: skip
    finally:
        pool.shutdown(wait=not abandoned, cancel_futures=True)
    return _consolidate(plan, ctx, [done[t.task] for t in plan.tasks if t.task in done], started)


def _consolidate(plan: ExecutionPlan, ctx: AgentContext, recs: list[TaskRecord], started) -> SurveyResult:
    by_state: dict[AgentState, list[TaskRecord]] = {}
    for r in recs:
        by_state.setdefault(r.state, []).append(r)
    review = [f"{r.task}: {x}" for r in recs if r.result for x in r.result.review_reasons]
    if by_state.get(AgentState.CANCELLED):
        state = "cancelled"
    elif by_state.get(AgentState.FAILED):
        state = "failed"
    elif by_state.get(AgentState.BLOCKED):
        state = "partial"
    elif review:
        state = "review_required"
    else:
        state = "completed"
    return SurveyResult(
        plan_id=plan.plan_id,
        survey_id=plan.survey_id,
        state=state,
        tasks=recs,
        artefacts={k: Path(v).name for k, v in sorted(ctx.artefacts.items())},
        completed=[r.task for r in recs if r.state in SUCCESS_STATES],
        skipped={r.task: r.reason or "" for r in by_state.get(AgentState.SKIPPED, [])},
        blocked={r.task: r.reason or "" for r in by_state.get(AgentState.BLOCKED, [])},
        failed={r.task: r.reason or "" for r in by_state.get(AgentState.FAILED, [])},
        cancelled=[r.task for r in by_state.get(AgentState.CANCELLED, [])],
        review_reasons=review,
        data_status=plan.inspection.data_status,
        started_utc=started,
        finished_utc=now(),
    )


def write_result(result: SurveyResult, plan: ExecutionPlan, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{plan.plan_id}.result.json"
    p.write_text(json.dumps({"plan": plan.model_dump(mode="json"), "result": result.model_dump(mode="json")}, indent=1))
    return p
