"""DB-backed processing job queue (PostgreSQL row locks; no extra broker).

* enqueue: idempotent - the idempotency key (client header, or a hash of survey + package + parameters) is UNIQUE;
  a repeated request returns the existing job.
* claim: ``SELECT ... FOR UPDATE SKIP LOCKED`` of the oldest queued job, or a running job whose lease expired
  (worker crashed: failure recovery); the claim sets a lease and increments ``attempts``.
* finish / fail: a failed attempt is re-queued until ``max_attempts``, then the job is ``failed`` with the error
  and the per-stage record; the survey status follows. Finished stages are reused on retry (deterministic runs).
"""

from __future__ import annotations

import hashlib
import json
import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import AuditLog, DeviceCalibrationRow, ProcessingJob, Survey
from .pipeline import PipelineConfig, StageCancelled, StageFailed, run_orchestrated
from .settings_holder import get_settings
from .storage import Storage


def now():
    return datetime.now(UTC)


def audit(s: Session, user_id, action, otype=None, oid=None, details=None, client=None):
    s.add(
        AuditLog(
            at=now(),
            user_id=user_id,
            action=action,
            object_type=otype,
            object_id=oid,
            details=details or {},
            client=client,
        )
    )


def enqueue(
    s: Session, survey: Survey, params: dict, user_id: int, key: str | None, max_attempts: int
) -> tuple[ProcessingJob, bool]:
    k = (
        key
        or hashlib.sha256(
            json.dumps(
                {"survey": survey.survey_id, "package": survey.package_sha256, "params": params}, sort_keys=True
            ).encode()
        ).hexdigest()
    )
    ex = s.scalar(select(ProcessingJob).where(ProcessingJob.idempotency_key == k))
    if ex is not None:
        if ex.survey_id != survey.survey_id:
            raise ValueError("idempotency key already used for another survey")
        return ex, False
    j = ProcessingJob(
        id=str(uuid.uuid4()),
        survey_id=survey.survey_id,
        idempotency_key=k,
        params=params,
        status="queued",
        attempts=0,
        max_attempts=max_attempts,
        requested_by=user_id,
        created_at=now(),
    )
    s.add(j)
    audit(s, user_id, "job.enqueue", "processing_job", j.id, {"survey_id": survey.survey_id, "params": params})
    return j, True


def claim(s: Session, lease_s: int, worker: str | None = None) -> ProcessingJob | None:
    t = now()
    q = (
        select(ProcessingJob)
        .where(
            or_(ProcessingJob.status == "queued", (ProcessingJob.status == "running") & (ProcessingJob.lease_until < t))
        )
        .order_by(ProcessingJob.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    j = s.scalar(q)
    if j is None:
        return None
    if j.status == "running":
        audit(s, None, "job.recovered_stale_lease", "processing_job", j.id, {"previous_worker": j.worker})
    j.status, j.worker, j.attempts = "running", worker or socket.gethostname(), j.attempts + 1
    j.started_at, j.lease_until = t, t + timedelta(seconds=lease_s)
    sv = s.get(Survey, j.survey_id)
    sv.status = "processing"
    s.commit()
    return j


def _calibration_files(s: Session, survey_id: str, work: Path) -> tuple[Path | None, Path | None]:
    dev = mount = None
    from .models import SurveyCalibration

    linked = select(SurveyCalibration.calibration_id).where(SurveyCalibration.survey_id == survey_id)
    for c in s.scalars(select(DeviceCalibrationRow).where(DeviceCalibrationRow.calibration_id.in_(linked))):
        p = work / f"{c.kind}_{c.calibration_id}.json"
        p.write_text(json.dumps(c.record))
        if c.kind == "device":
            dev = p
        elif c.kind == "mount":
            mount = p
    return dev, mount


def _collaborate(sessions, pkg: Path, runs_dir: Path, plan, result, dev, mount) -> dict:
    """M23: agents share the survey's evidence through the persistent message log and shared records (PostgreSQL).
    A failure here is recorded, not hidden, and does not discard the processing result."""
    from ..agents.collab import run_collaboration
    from ..agents.shared import SharedStore

    try:
        with sessions() as s:
            engine = s.get_bind()
        arte = {k: runs_dir / plan.survey_id / v for k, v in result.artefacts.items()}
        return run_collaboration(SharedStore(engine), plan.survey_id, plan.plan_id, pkg, arte, device_cal=dev,
                                 mount_cal=mount, config={"tasks": [t.task for t in plan.tasks]})  # fmt: skip
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"[:2000]}


def _summary(details: dict, cap: int = 4000) -> dict:
    """Agent result summary for the Control Centre: redacted (no questions, comments, secrets) and size-capped."""
    from ..obs.logs import redact

    d = redact(json.loads(json.dumps(details or {}, default=str)))
    if len(json.dumps(d)) <= cap:
        return d
    return {k: (v if len(json.dumps(v)) <= 300 else "[truncated]") for k, v in d.items()}


def job_config(p: dict, dev: Path | None, mount: Path | None, models: Path) -> PipelineConfig:
    """Pipeline configuration from job parameters (shared by the worker and the plan endpoint).

    Models are named by registered id (``damage_model`` / ``asset_model``) and resolved under ``models``; a server
    path is never accepted (audit finding F1). Raises ModelNotRegistered for an unknown id or a legacy path key."""
    from .model_store import ModelNotRegistered, resolve_model

    for legacy in ("damage_model_dir", "asset_model_dir"):
        if p.get(legacy):
            raise ModelNotRegistered(f"'{legacy}' (a server path) is no longer accepted; name a registered model id")
    return PipelineConfig(
        device_cal=dev,
        mount_cal=mount,
        damage_model_dir=resolve_model(models, p["damage_model"]) if p.get("damage_model") else None,
        asset_model_dir=resolve_model(models, p["asset_model"]) if p.get("asset_model") else None,
        fail_at_stage=p.get("fail_at_stage"),
        max_workers=int(p.get("max_workers") or 1),
        task_attempts=int(p.get("task_attempts") or 1),
    )


def run_job(sessions, job_id: str) -> str:
    """Execute a claimed job: pipeline + import. Returns the final status."""
    from .importer import import_stages
    from .model_store import ModelNotRegistered, model_root

    st = get_settings()
    storage = Storage(st.storage_root)
    with sessions() as s:
        j = s.get(ProcessingJob, job_id)
        sv = s.get(Survey, j.survey_id)
        pkg = storage.package_dir(sv.package_sha256)
        work = st.data_dir / "calibrations" / j.id
        work.mkdir(parents=True, exist_ok=True)
        dev, mount = _calibration_files(s, sv.survey_id, work)
        p = j.params or {}
        survey_id = sv.survey_id
        try:
            cfg = job_config(p, dev, mount, model_root(st))
        except ModelNotRegistered as e:  # permanent: retrying cannot make the model appear
            j.status, j.error, j.finished_at, j.lease_until = "failed", str(e)[:4000], now(), None
            sv.status = "failed"
            audit(s, None, "job.attempt_failed", "processing_job", j.id, {"error": str(e)[:500], "final": True})
            s.commit()
            return "failed"
    exec_state: dict = {"plan": None, "tasks": [], "running": [], "result": None}

    def save(**kw) -> None:  # live progress on the job row (own session: visible to the API while running)
        exec_state.update(kw)
        with sessions() as s2:
            jj2 = s2.get(ProcessingJob, job_id)
            jj2.execution = json.loads(json.dumps(exec_state, default=str))
            s2.commit()

    def cancelled() -> bool:
        with sessions() as s2:
            return bool(s2.get(ProcessingJob, job_id).cancel_requested)

    from ..obs.logs import configure, event

    configure(st.data_dir / "logs" / "agents.jsonl")
    event("job_started", job_id=job_id, survey_id=survey_id)
    running: list[str] = []

    def on_start(task: str) -> None:
        running.append(task)
        save(running=list(running))

    def on_progress(recs) -> None:
        for r in recs:
            if r.task in running:
                running.remove(r.task)
        save(running=list(running), tasks=[{k: v for k, v in r.model_dump(mode="json").items() if k != "result"}
                                           | {"review_reasons": r.result.review_reasons if r.result else [],
                                              "summary": _summary(r.result.details if r.result else {})}
                                           for r in recs])  # fmt: skip

    cfg.on_start = on_start
    cfg.on_plan = lambda plan: save(plan=plan.model_dump(mode="json"))
    cfg.progress = on_progress
    cfg.cancel = cancelled
    cfg.checkpoint_dir = st.data_dir / "orchestration" / survey_id
    try:
        stages, _plan, result = run_orchestrated(pkg, st.data_dir / "runs", cfg)
        save(result={k: v for k, v in result.model_dump(mode="json").items() if k != "tasks"})
        failed = [x for x in stages if x["status"] == "failed"]
        if failed:
            raise StageFailed(failed[0]["stage"], failed[0]["error"], stages)
        if result.state == "cancelled":
            raise StageCancelled(stages)
        save(collaboration=_collaborate(sessions, pkg, st.data_dir / "runs", _plan, result, dev, mount))
        with sessions() as s:
            counts = import_stages(s, j.survey_id, j.id, stages)
            jj = s.get(ProcessingJob, job_id)
            jj.status, jj.stages, jj.finished_at, jj.lease_until, jj.error = "succeeded", stages, now(), None, None
            s.get(Survey, jj.survey_id).status = "processed"
            audit(s, None, "job.succeeded", "processing_job", job_id, {"imported": counts})
            s.commit()
        return "succeeded"
    except StageCancelled as e:
        with sessions() as s:
            jj = s.get(ProcessingJob, job_id)
            jj.status, jj.stages, jj.finished_at, jj.lease_until = "cancelled", e.stages, now(), None
            jj.error = "cancelled on request"
            s.get(Survey, jj.survey_id).status = "validated"
            audit(s, None, "job.cancelled", "processing_job", job_id, {"attempt": jj.attempts})
            s.commit()
        return "cancelled"
    except Exception as e:  # noqa: BLE001 - failure recovery path
        stages = e.stages if isinstance(e, StageFailed) else []
        with sessions() as s:
            jj = s.get(ProcessingJob, job_id)
            jj.error = str(e)[:4000]
            jj.stages = stages
            jj.lease_until = None
            if jj.attempts >= jj.max_attempts:
                jj.status, jj.finished_at = "failed", now()
                s.get(Survey, jj.survey_id).status = "failed"
            else:
                jj.status = "queued"  # retried by the next claim; finished stages are reused
                s.get(Survey, jj.survey_id).status = "validated"
            audit(
                s,
                None,
                "job.attempt_failed",
                "processing_job",
                job_id,
                {"attempt": jj.attempts, "error": str(e)[:500], "final": jj.status == "failed"},
            )
            s.commit()
            return jj.status


def work_once(sessions, lease_s: int, worker: str | None = None) -> str | None:
    with sessions() as s:
        j = claim(s, lease_s, worker)
        jid = j.id if j else None
    return run_job(sessions, jid) if jid else None
