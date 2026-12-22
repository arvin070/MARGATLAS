"""Backend processing of one stored survey package, executed by the M22 Master Survey Orchestrator.

Stage order (each records ran / reused / skipped / failed with the reason):
  M03 ingest -> M04 align -> M05 orient (mount calibration given) -> M11 motion -> M08 width (device + mount
  calibration + orientation + video) -> M06 damage detection / M07 assets (model ids given) -> M09 tracking ->
  M10 geolocation -> M12 hazard fusion -> M13 assessment.

Since M22 these stages are tasks of the validated agent task graph (``agents/graph.py``) and are dispatched by the
orchestrator; ``run_pipeline`` keeps its stage record so the importer, the job queue and the dashboard are
unchanged. Reproducibility: every module derives its run id from the package manifest hash, its parameters and its
inputs, so re-running reuses finished runs ("reused") - this is also how an interrupted job resumes. Stages whose
prerequisites are missing are skipped with the reason, never faked. A failed stage blocks only the stages that need
its output; the job still fails (and is retried) when any stage failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


class StageCancelled(RuntimeError):
    def __init__(self, stages: list[dict]):
        super().__init__("processing cancelled")
        self.stages = stages


class StageFailed(RuntimeError):
    def __init__(self, stage: str, error: str, stages: list[dict]):
        super().__init__(f"stage {stage} failed: {error}")
        self.stage, self.error, self.stages = stage, error, stages


@dataclass
class PipelineConfig:
    device_cal: Path | None = None
    mount_cal: Path | None = None
    damage_model_dir: Path | None = None
    asset_model_dir: Path | None = None
    review_events: Path | None = None
    sample_interval_s: float = 0.5
    fail_at_stage: str | None = None  # testing hook: inject a failure (recovery tests)
    extra: dict = field(default_factory=dict)
    # M22 orchestration
    targets: list[str] | None = None  # None: every processing task
    max_workers: int = 1  # bounded parallelism (1 = sequential; this laptop has a 6 GB GPU)
    task_attempts: int = 1  # per-task attempts; the job queue adds whole-job retries
    timeouts: dict | None = None
    checkpoint_dir: Path | None = None
    cancel: object = None  # callable -> bool
    progress: object = None  # callable(list[TaskRecord])
    on_plan: object = None  # callable(ExecutionPlan)
    on_start: object = None  # callable(task name): a task was dispatched


def _existing(e: FileExistsError) -> Path:
    return Path(str(e.args[0]).split(" exists")[0])


def _count_detections(run: Path) -> int:
    n = 0
    for name in ("detections.jsonl", "visual_detections.jsonl"):
        f = run / name
        if f.is_file():
            n += sum(1 for x in f.read_text().splitlines() if x.strip())
    return n


def _legacy_stages(plan, result, runs_dir: Path) -> list[dict]:
    from ..agents.graph import PIPELINE_STAGES

    by = {r.task: r for r in result.tasks}
    out: list[dict] = []
    for name in PIPELINE_STAGES:
        r = by.get(name)
        if r is None:
            continue
        st = r.state.value
        if st in ("COMPLETED", "REVIEW_REQUIRED"):
            calls = r.result.tool_calls if r.result else []
            reused = r.restored_from_checkpoint or (calls and all(c.status == "reused" for c in calls))
            rid = next(iter(r.outputs.values()), None)
            d = runs_dir / plan.survey_id / rid if rid else None
            out.append({"stage": name, "status": "reused" if reused else "ran", "run_dir": str(d), "run_id": rid})
        elif st == "FAILED":
            e = r.errors[0] if r.errors else None
            out.append({"stage": name, "status": "failed", "error": r.reason or (e.message if e else "failed"),
                        "trace": (e.trace_tail if e else None)})  # fmt: skip
        else:  # SKIPPED (not applicable), BLOCKED (missing input), CANCELLED
            out.append({"stage": name, "status": "skipped", "reason": f"{st.lower()}: {r.reason}"})
    return out


def run_orchestrated(pkg: Path, runs_dir: Path, cfg: PipelineConfig, *, session=None, user=None):
    """Plan + execute through the orchestrator. Returns (stages, plan, result)."""
    from ..agents import AgentContext, default_registry
    from ..agents.executor import ExecutionOptions, execute_plan
    from ..agents.planner import plan_survey

    ctx = AgentContext(
        package=pkg, runs_dir=runs_dir, device_cal=cfg.device_cal, mount_cal=cfg.mount_cal,
        damage_model_dir=cfg.damage_model_dir, asset_model_dir=cfg.asset_model_dir, review_events=cfg.review_events,
        params={"sample_interval_s": cfg.sample_interval_s}, session=session, user=user,
    )  # fmt: skip
    reg = default_registry()
    plan = plan_survey(ctx, reg, cfg.targets, max_workers=cfg.max_workers, max_attempts=cfg.task_attempts,
                       timeouts=cfg.timeouts)  # fmt: skip
    if cfg.on_plan:
        cfg.on_plan(plan)
    opts = ExecutionOptions(cancel=cfg.cancel, progress=cfg.progress, checkpoint_dir=cfg.checkpoint_dir,
                            inject_failure=cfg.fail_at_stage, on_start=cfg.on_start)  # fmt: skip
    result = execute_plan(plan, ctx, reg, opts)
    return _legacy_stages(plan, result, runs_dir), plan, result


def run_pipeline(pkg: Path, runs_dir: Path, cfg: PipelineConfig) -> list[dict]:
    stages, _plan, result = run_orchestrated(pkg, runs_dir, cfg)
    failed = [s for s in stages if s["status"] == "failed"]
    if failed:
        raise StageFailed(failed[0]["stage"], failed[0]["error"], stages)
    if result.state == "cancelled":
        raise StageCancelled(stages)
    return stages
