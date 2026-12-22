"""Survey inspection, deterministic execution planning and plan validation (M22).

Planning is deterministic: the same package, calibrations, models, targets and agent versions give the same plan id
and task ids. An optional LLM-assisted planning mode is *not* provided: every planning decision here follows from
inspected facts (which streams exist, whether calibrations and models are valid) and the scientific prerequisites
in ``graph.TASKS``; there is no ambiguous choice for a language model to improve, and none was measured to add value
(docs/ORCHESTRATION.md).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

from ..contracts.agents import AgentState, MissingInput
from ..contracts.common import _b32
from ..contracts.orchestration import (
    CalibrationCheck,
    ExecutionPlan,
    ModelCheck,
    PlannedTask,
    StreamInfo,
    SurveyInspection,
)
from .base import AgentContext, _check_model, now
from .graph import BY_NAME, GRAPH_VERSION, PROCESSING_TASKS, closure

NO_VIDEO = "not applicable: the survey package has no camera video (visual analysis needs video)"
UNBLOCK = {
    "device": "run the device calibration (OPERATOR_GUIDE §2) and register it for this survey",
    "mount": "run the mount calibration (OPERATOR_GUIDE §2) and register it for this survey",
    "damage": "configure a damage model directory (docs/MODELS.md); the engineer chooses the model",
    "asset": "configure an asset model directory (docs/MODELS.md); the engineer chooses the model",
}


def _sha(p: Path) -> str:
    from ..package.validate import sha256_file

    return sha256_file(p)


def _rows(p: Path) -> int:
    if not p.is_file():
        return 0
    with p.open("rb") as f:
        return max(sum(1 for _ in f) - 1, 0)  # header line


def _calibrations(ctx: AgentContext, man: dict) -> tuple[CalibrationCheck, CalibrationCheck]:
    from pydantic import ValidationError

    from ..contracts.calibration import MountCalibration
    from ..contracts.capture import DeviceCalibration

    def load(kind, path, cls):
        if path is None:
            return CalibrationCheck(kind=kind, status="missing", reasons=[f"no {kind} calibration registered"]), None
        p = Path(path)
        if not p.is_file():
            return CalibrationCheck(kind=kind, status="missing", reasons=[f"{kind} calibration file not found"]), None
        try:
            rec = cls.model_validate_json(p.read_text())
        except (ValidationError, ValueError) as e:
            return CalibrationCheck(kind=kind, status="invalid", sha256=_sha(p),
                                    reasons=[f"does not validate as {cls.__name__}: {str(e)[:300]}"]), None  # fmt: skip
        return CalibrationCheck(kind=kind, status="valid", calibration_id=rec.calibration_id, sha256=_sha(p)), rec

    dev, drec = load("device", ctx.device_cal, DeviceCalibration)
    mnt, mrec = load("mount", ctx.mount_cal, MountCalibration)
    if drec is not None:
        bad = [
            f"{s['segment_id']}: video {s['width_px']}x{s['height_px']} px, calibration "
            f"{drec.intrinsics.width_px}x{drec.intrinsics.height_px} px"
            for s in man.get("video_segments", [])
            if (s["width_px"], s["height_px"]) != (drec.intrinsics.width_px, drec.intrinsics.height_px)
        ]
        if bad:
            dev = dev.model_copy(update={"status": "mismatch",
                                         "reasons": ["camera resolution differs from the calibration: " + "; ".join(bad)]})  # fmt: skip
    if mrec is not None:
        reasons = [f"mount calibration grade '{mrec.grade}'"] if mrec.grade == "poor" else []
        if drec is not None and mrec.device_calibration_id != drec.calibration_id:
            mnt = mnt.model_copy(update={"status": "mismatch", "reasons": [
                f"mount calibration belongs to device calibration {mrec.device_calibration_id}, "
                f"not {drec.calibration_id}"]})  # fmt: skip
        elif reasons:
            mnt = mnt.model_copy(update={"reasons": reasons})
    return dev, mnt


def _model(kind: str, d: Path | None) -> ModelCheck:
    if d is None:
        return ModelCheck(kind=kind, status="not_configured", reason=f"no {kind} model configured")
    why = _check_model(Path(d), kind == "asset")
    if why:
        return ModelCheck(kind=kind, status="invalid", reason=why)
    card = json.loads((Path(d) / "model_card.json").read_text())
    return ModelCheck(kind=kind, status="valid", model_id=card.get("model_id"),
                      weights_sha256=card.get("weights_sha256"), card_status=card.get("status"))  # fmt: skip


def inspect_survey(ctx: AgentContext) -> SurveyInspection:
    """Steps 1-4 of the brief: package, available camera / GNSS / IMU data, calibrations, models."""
    from ..package.validate import ValidationConfig, validate_package

    pkg = Path(ctx.package)
    man = json.loads((pkg / "manifest.json").read_text())
    # hashes and the video probe were checked at upload (M14) and are re-checked by the Evidence Verification Agent
    rep = validate_package(pkg, ValidationConfig(verify_hashes=False, probe_video=False))
    files = {f["role"]: pkg / f["path"] for f in man.get("files", [])}
    segs = man.get("video_segments", [])
    seg_missing = [s["video_path"] for s in segs if not (pkg / s["video_path"]).is_file()]
    camera = StreamInfo(present=bool(segs) and not seg_missing, segments=len(segs),
                        note=("video files missing: " + ", ".join(seg_missing)) if seg_missing else None)  # fmt: skip
    gnss = _rows(files["gnss"]) if "gnss" in files else 0
    imu = _rows(files["imu"]) if "imu" in files else 0
    dev, mnt = _calibrations(ctx, man)
    dmg, ast = _model("damage", ctx.damage_model_dir), _model("asset", ctx.asset_model_dir)
    runtime = all(importlib.util.find_spec(m) for m in ("torch", "torchvision")) and shutil.which("ffprobe")
    gpu, gpu_reason = "cpu", "no detection model configured"
    if runtime and (dmg.status == "valid" or ast.status == "valid"):
        import torch

        if torch.cuda.is_available():
            gpu, gpu_reason = "cuda", f"CUDA device: {torch.cuda.get_device_name(0)}"
        else:
            gpu_reason = f"torch {torch.__version__} has no usable CUDA device (the locked build is CPU-only)"
    return SurveyInspection(
        survey_id=man["survey_id"],
        data_status=man.get("data_status", "unknown"),
        manifest_sha256=_sha(pkg / "manifest.json"),
        package_valid=rep.valid,
        package_errors=[f"{i.code}: {i.message}" for i in rep.issues if i.severity == "error"][:20],
        camera=camera,
        gnss=StreamInfo(present=gnss > 0, rows=gnss),
        imu=StreamInfo(present=imu > 0, rows=imu),
        device_calibration=dev,
        mount_calibration=mnt,
        damage_model=dmg,
        asset_model=ast,
        database=ctx.session is not None,
        detector_runtime="available" if runtime else "unavailable",
        detector_runtime_reason=None if runtime else "torch / torchvision or ffprobe not installed",
        gpu=gpu,
        gpu_reason=gpu_reason,
        inspected_utc=now(),
    )


def _id(prefix: str, *parts) -> str:
    return f"{prefix}_" + _b32(hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).digest())


def plan_survey(
    ctx: AgentContext,
    registry,
    targets: list[str] | None = None,
    *,
    max_workers: int = 1,
    max_attempts: int = 1,
    allow_gpu: bool = False,
    timeouts: dict[str, float] | None = None,
    inspection: SurveyInspection | None = None,
) -> ExecutionPlan:
    """Steps 5-6: which tasks can run, and the execution plan (deterministic)."""
    ins = inspection or inspect_survey(ctx)
    names = closure(list(targets) if targets else list(PROCESSING_TASKS))
    versions = {t: registry.get(BY_NAME[t].agent_id).spec.version for t in names}
    plan_id = _id("apl", ins.manifest_sha256, ins.device_calibration.sha256, ins.mount_calibration.sha256,
                  ins.damage_model.weights_sha256, ins.asset_model.weights_sha256, names, GRAPH_VERSION, versions,
                  ctx.params.get("sample_interval_s", 0.5), bool(ctx.question))  # fmt: skip
    planned: dict[str, PlannedTask] = {}
    cal = {"device": ins.device_calibration, "mount": ins.mount_calibration}
    mdl = {"damage": ins.damage_model, "asset": ins.asset_model}
    for n in names:
        t = BY_NAME[n]
        reasons: list[MissingInput] = []
        skip = None
        if t.visual and not ins.camera.present:
            skip = NO_VIDEO
        elif n == "government_coworker" and not (ctx.question or "").strip():
            skip = "no question asked"
        else:
            for st in t.streams:
                info = getattr(ins, st)
                if not info.present:
                    reasons.append(MissingInput(name=st, reason=f"no {st.upper()} data in the package",
                                                unblock="record a survey with this sensor"))  # fmt: skip
            for c in t.calibrations:
                if cal[c].status != "valid":
                    reasons.append(MissingInput(name=f"{c}_calibration", reason="; ".join(cal[c].reasons)
                                                or f"{c} calibration {cal[c].status}", unblock=UNBLOCK[c]))  # fmt: skip
            if t.model:
                m = mdl[t.model]
                if m.status != "valid":
                    reasons.append(MissingInput(name=f"{t.model}_model", reason=m.reason or m.status,
                                                unblock=UNBLOCK[t.model]))  # fmt: skip
                if ins.detector_runtime != "available":
                    reasons.append(MissingInput(name="detector_runtime", reason=ins.detector_runtime_reason or "",
                                                unblock="uv sync --extra vision; install ffmpeg"))  # fmt: skip
            if t.database and not ins.database:
                reasons.append(MissingInput(name="database", reason="no database session",
                                            unblock="run through the backend with a database configured"))  # fmt: skip
            for d in t.depends_on:
                p = planned[d]
                if p.predicted_state is not AgentState.READY:
                    why = p.skip_reason or "; ".join(r.reason for r in p.reasons)
                    reasons.append(MissingInput(name=f"task:{d}", reason=f"needs task {d}, which is "
                                                f"{p.predicted_state.value}: {why}",
                                                unblock=(p.reasons[0].unblock if p.reasons else "none possible")))  # fmt: skip
            if t.any_of and not any(planned[d].predicted_state is AgentState.READY for d in t.any_of):
                reasons.append(MissingInput(name="detection", reason="no detection task can run ("
                                            + "; ".join(f"{d}: {planned[d].predicted_state.value}" for d in t.any_of)
                                            + ")", unblock="configure a damage or asset model"))  # fmt: skip
        state = AgentState.SKIPPED if skip else AgentState.BLOCKED if reasons else AgentState.READY
        device = "none"
        res = list(t.resources)
        if t.model:
            if t.gpu_capable and allow_gpu and ins.gpu == "cuda":
                device = "cuda"
                res.append("gpu")
            else:
                device = "cpu"
        planned[n] = PlannedTask(
            task_id=_id("atk", plan_id, n),
            task=n,
            agent_id=t.agent_id,
            capability=t.capability,
            depends_on=list(t.depends_on),
            uses_if_available=list(t.uses_if_available) + list(t.any_of),
            predicted_state=state,
            reasons=reasons if state is AgentState.BLOCKED else [],
            skip_reason=skip,
            visual=t.visual,
            resources=sorted(set(res)),
            device=device,
            timeout_s=(timeouts or {}).get(n, t.timeout_s),
            max_attempts=max_attempts,
        )
    return ExecutionPlan(
        plan_id=plan_id,
        survey_id=ins.survey_id,
        graph_version=GRAPH_VERSION,
        planner="deterministic",
        targets=list(targets or []),
        inspection=ins,
        tasks=[planned[n] for n in names],
        max_workers=max_workers,
        created_utc=now(),
    )


def validate_plan(plan: ExecutionPlan) -> list[str]:
    """Dependency and scientific-prerequisite violations in a plan (empty = valid). A plan from any source (an
    edited plan, a future assisted planner) must pass before anything is dispatched."""
    out: list[str] = []
    pos = {t.task: i for i, t in enumerate(plan.tasks)}
    by = {t.task: t for t in plan.tasks}
    ins = plan.inspection
    for t in plan.tasks:
        if t.task not in BY_NAME:
            out.append(f"{t.task}: not a task of the graph")
            continue
        g = BY_NAME[t.task]
        if set(t.depends_on) != set(g.depends_on):
            out.append(f"{t.task}: dependencies differ from the validated graph")
        for d in (*g.depends_on, *g.uses_if_available, *g.any_of):
            if d not in by:
                out.append(f"{t.task}: prerequisite task {d} is missing from the plan")
            elif pos[d] > pos[t.task]:
                out.append(f"{t.task}: runs before its prerequisite {d}")
        if t.predicted_state is not AgentState.READY:
            continue
        for d in g.depends_on:
            if d in by and by[d].predicted_state is not AgentState.READY:
                out.append(f"{t.task}: READY although its prerequisite {d} is {by[d].predicted_state.value}")
        if g.any_of and not any(d in by and by[d].predicted_state is AgentState.READY for d in g.any_of):
            out.append(f"{t.task}: READY although no detection task is READY")
        if g.visual and not ins.camera.present:
            out.append(f"{t.task}: visual task READY without camera data")
        for c in g.calibrations:
            if getattr(ins, f"{c}_calibration").status != "valid":
                out.append(f"{t.task}: READY without a valid {c} calibration")
        if g.model and getattr(ins, f"{g.model}_model").status != "valid":
            out.append(f"{t.task}: READY without a valid {g.model} model")
        for st in g.streams:
            if not getattr(ins, st).present:
                out.append(f"{t.task}: READY without {st} data")
    return out
