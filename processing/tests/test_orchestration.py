"""M22 Master Survey Orchestrator: deterministic planning, dependency validation, complete / partial surveys, missing
models, unavailable or mismatched calibration, agent failure with retry, timeouts, cancellation, interrupted
processing with checkpoint resume, bounded parallelism with exclusive model slots, and the API. SYNTHETIC data;
detector outputs come from labelled test doubles."""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest

from margatlas.agents import AgentContext, default_registry
from margatlas.agents.adapters import default_tools
from margatlas.agents.executor import ExecutionOptions, PlanViolation, execute_plan
from margatlas.agents.orchestrator import orchestrate
from margatlas.agents.planner import plan_survey, validate_plan
from margatlas.contracts.agents import AgentState
from test_agents import _calibrations, _fake_detect, _synthetic_detections, _test_model

FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required to synthesise video")
VISUAL = {"width", "damage_detection", "asset_detection", "tracking", "geolocation"}


@pytest.fixture(scope="module")
def sensors_pkg(tmp_path_factory):
    from margatlas.package.synthetic import generate

    return generate(tmp_path_factory.mktemp("s") / "pkg", seed=9, duration_s=40)


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    from margatlas.package.synthetic import generate

    tmp = tmp_path_factory.mktemp("v")
    pkg = generate(tmp / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360),
                   video_fps=10)  # fmt: skip
    dev, mount = _calibrations(tmp)
    return {"pkg": pkg, "dev": dev, "mount": mount, "rows": _synthetic_detections(pkg, tmp),
            "model": _test_model(tmp), "tmp": tmp}  # fmt: skip


def _states(plan):
    return {t.task: t.predicted_state.value for t in plan.tasks}


# ================================================================ planning
def test_gnss_imu_only_plan_runs_alignment_motion_hazards_only(sensors_pkg, tmp_path):
    reg = default_registry()
    ctx = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "runs")
    plan = plan_survey(ctx, reg)
    st = _states(plan)
    assert {k for k, v in st.items() if v == "READY"} == {"ingest", "align", "motion", "hazards", "assessment",
                                                           "evidence_verification", "uncertainty_assessment", "hazard_verification"}  # fmt: skip
    assert {k for k, v in st.items() if v == "SKIPPED"} == VISUAL
    assert st["orient"] == "BLOCKED"
    ins = plan.inspection
    assert not ins.camera.present and ins.gnss.rows > 0 and ins.imu.rows > 0
    assert ins.device_calibration.status == "missing" and ins.damage_model.status == "not_configured"
    assert validate_plan(plan) == []
    plan2 = plan_survey(AgentContext(package=sensors_pkg, runs_dir=tmp_path / "other"), reg)
    assert plan2.plan_id == plan.plan_id and [t.task_id for t in plan2.tasks] == [t.task_id for t in plan.tasks]


@FFMPEG
def test_complete_survey_plan_enables_visual_tasks_and_detects_mismatches(video, tmp_path):
    reg = default_registry()
    ctx = AgentContext(package=video["pkg"], runs_dir=tmp_path, device_cal=video["dev"], mount_cal=video["mount"],
                       damage_model_dir=video["model"])  # fmt: skip
    plan = plan_survey(ctx, reg)
    st = _states(plan)
    assert all(st[t] == "READY" for t in ("orient", "width", "damage_detection", "tracking", "geolocation"))
    assert st["asset_detection"] == "BLOCKED"  # no asset model: missing model
    by = {t.task: t for t in plan.tasks}
    assert by["damage_detection"].resources == ["large_model"] and by["damage_detection"].device == "cpu"
    assert "CPU" in plan.inspection.gpu_reason or plan.inspection.gpu == "cuda"

    no_model = plan_survey(AgentContext(package=video["pkg"], runs_dir=tmp_path, device_cal=video["dev"],
                                        mount_cal=video["mount"]), reg)  # fmt: skip
    nm = {t.task: t for t in no_model.tasks}
    assert nm["damage_detection"].predicted_state is AgentState.BLOCKED
    assert (
        nm["tracking"].predicted_state is AgentState.BLOCKED and "no detection task" in nm["tracking"].reasons[0].reason
    )
    assert nm["width"].predicted_state is AgentState.READY  # geometry does not need a detector

    from margatlas.contracts.capture import DeviceCalibration

    d = DeviceCalibration.model_validate_json(video["dev"].read_text())
    wrong = d.model_copy(update={"intrinsics": d.intrinsics.model_copy(update={"width_px": 1280, "height_px": 720})})
    (tmp_path / "wrong.json").write_text(wrong.model_dump_json())
    mm = plan_survey(AgentContext(package=video["pkg"], runs_dir=tmp_path, device_cal=tmp_path / "wrong.json",
                                  mount_cal=video["mount"], damage_model_dir=video["model"]), reg)  # fmt: skip
    assert mm.inspection.device_calibration.status == "mismatch"
    for t in mm.tasks:
        if t.task in ("width", "tracking", "geolocation"):
            assert t.predicted_state is AgentState.BLOCKED and "resolution differs" in t.reasons[0].reason


def test_dependency_violations_are_rejected_before_anything_runs(sensors_pkg, tmp_path):
    reg = default_registry()
    ctx = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "runs")
    plan = plan_survey(ctx, reg)
    tasks = [t.model_copy(update={"predicted_state": AgentState.READY, "reasons": [], "skip_reason": None})
             if t.task in ("width", "orient") else t for t in plan.tasks]  # fmt: skip
    forged = plan.model_copy(update={"tasks": tasks})
    v = validate_plan(forged)
    assert any("width: visual task READY without camera data" in x for x in v)
    assert any("orient: READY without a valid mount calibration" in x for x in v)
    reordered = plan.model_copy(update={"tasks": [plan.tasks[1], plan.tasks[0], *plan.tasks[2:]]})
    assert any("runs before its prerequisite ingest" in x for x in validate_plan(reordered))
    with pytest.raises(PlanViolation):
        execute_plan(forged, ctx, reg)
    assert not (tmp_path / "runs").exists()  # nothing was dispatched

    sub = plan_survey(ctx, reg, ["hazards"])  # a requested subset keeps its prerequisites
    names = [t.task for t in sub.tasks]
    assert names[:2] == ["ingest", "align"] and "motion" in names and "assessment" not in names


# ================================================================ execution
def test_partial_survey_executes_and_reports_reasons(sensors_pkg, tmp_path):
    reg = default_registry()
    ctx = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "runs")
    plan, res = orchestrate(ctx, reg)
    assert res.state == "partial"
    assert set(res.completed) == {"ingest", "align", "motion", "hazards", "assessment", "evidence_verification",
                                  "uncertainty_assessment", "hazard_verification"}  # fmt: skip
    assert set(res.skipped) == VISUAL and res.blocked == {
        "orient": "mount_calibration: no mount calibration registered"
    }
    assert not any(k in res.artefacts for k in ("width_run", "damage_detection_run", "tracking_run", "positioning_run"))
    assert all(r.task_id == t.task_id for r, t in zip(res.tasks, plan.tasks, strict=True))


def test_agent_failure_retry_and_timeout(sensors_pkg, tmp_path):
    from margatlas.agents.adapters import motion as real_motion

    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("transient I/O error")
        return real_motion(*a, **k)

    tools = default_tools()
    tools.replace("motion_survey", flaky)
    reg = default_registry(tools)
    ctx = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "r1")
    _, res = orchestrate(ctx, reg, max_attempts=2)
    rec = {r.task: r for r in res.tasks}
    assert rec["motion"].state is AgentState.COMPLETED and rec["motion"].attempts == 2

    tools2 = default_tools()
    tools2.replace("fuse_hazards", lambda *a, **k: time.sleep(1.5))
    reg2 = default_registry(tools2)
    ctx2 = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "r2")
    _, res2 = orchestrate(ctx2, reg2, timeouts={"hazards": 0.3})
    rec2 = {r.task: r for r in res2.tasks}
    assert res2.state == "failed" and rec2["hazards"].errors[0].code == "TIMEOUT"
    assert rec2["assessment"].state is AgentState.BLOCKED and "hazards" in rec2["assessment"].reason
    assert rec2["motion"].state is AgentState.COMPLETED


def test_interrupted_processing_resumes_from_checkpoint(sensors_pkg, tmp_path):
    reg = default_registry()
    ck = tmp_path / "ck"
    ctx = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "runs")
    stop = {"after": False}

    def progress(recs):
        if any(r.task == "align" for r in recs):
            stop["after"] = True  # "the worker is interrupted" once alignment has finished

    plan, res = orchestrate(ctx, reg, options=ExecutionOptions(checkpoint_dir=ck, progress=progress,
                                                               cancel=lambda: stop["after"]))  # fmt: skip
    assert res.state == "cancelled"
    assert {"ingest", "align"} <= set(res.completed) and "assessment" in res.cancelled
    with (ck / f"{plan.plan_id}.jsonl").open("a") as f:
        f.write('{"torn": ')  # a half-written line from a killed process is ignored

    counted = default_tools()
    seen: list[str] = []
    for name in ("ingest_survey", "align_survey", "motion_survey", "fuse_hazards", "assess_hazards"):
        fn = counted.get(name).fn
        counted.replace(name, lambda *a, _n=name, _f=fn, **k: (seen.append(_n), _f(*a, **k))[1])
    reg2 = default_registry(counted)
    ctx2 = AgentContext(package=sensors_pkg, runs_dir=tmp_path / "runs")
    plan2, res2 = orchestrate(ctx2, reg2, options=ExecutionOptions(checkpoint_dir=ck))
    assert plan2.plan_id == plan.plan_id and res2.state == "partial"
    rec = {r.task: r for r in res2.tasks}
    assert rec["ingest"].restored_from_checkpoint and rec["align"].restored_from_checkpoint
    assert "ingest_survey" not in seen and "align_survey" not in seen  # not executed again
    assert {"motion_survey", "fuse_hazards", "assess_hazards"} <= set(seen)


@FFMPEG
def test_bounded_parallelism_never_loads_two_large_models_at_once(video, tmp_path):
    lock = threading.Lock()
    live: dict[str, int] = {"model": 0, "max_model": 0, "all": 0, "max_all": 0}

    def track(kind, fn):
        def inner(*a, **k):
            with lock:
                live["all"] += 1
                live["max_all"] = max(live["max_all"], live["all"])
                if kind == "model":
                    live["model"] += 1
                    live["max_model"] = max(live["max_model"], live["model"])
            try:
                time.sleep(0.4)
                return fn(*a, **k)
            finally:
                with lock:
                    live["all"] -= 1
                    if kind == "model":
                        live["model"] -= 1

        return inner

    asset = video["tmp"] / "asset_double"
    asset.mkdir(exist_ok=True)
    import hashlib

    (asset / "model.pt").write_bytes(b"asset double")
    (asset / "model_card.json").write_text(json.dumps({"kind": "asset_detector", "model_id": "asset-double",
                                                       "validated_classes": [],
                                                       "weights_sha256": hashlib.sha256(b"asset double").hexdigest()}))  # fmt: skip

    def fake_assets(pkg, ingest_run, model_dir, runs_dir):
        sid = json.loads((pkg / "manifest.json").read_text())["survey_id"]
        d = runs_dir / sid / ("run_" + "A" * 26)
        d.mkdir(parents=True, exist_ok=True)
        (d / "visual_detections.jsonl").write_text("")
        from margatlas.package.validate import sha256_file

        (d / "run.json").write_text(json.dumps({"run_id": d.name,
                                                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")}}))  # fmt: skip
        return d

    tools = default_tools()
    tools.replace("detect_damage", track("model", _fake_detect(video["rows"])))
    tools.replace("observe_assets", track("model", fake_assets))
    tools.replace("measure_width", track("light", tools.get("measure_width").fn))
    reg = default_registry(tools)
    ctx = AgentContext(package=video["pkg"], runs_dir=tmp_path / "runs", device_cal=video["dev"],
                       mount_cal=video["mount"], damage_model_dir=video["model"], asset_model_dir=asset)  # fmt: skip
    _, res = orchestrate(ctx, reg, max_workers=3)
    assert live["max_model"] == 1  # the two detectors never overlapped
    assert live["max_all"] >= 2  # but independent tasks did run in parallel
    st = {r.task: r.state.value for r in res.tasks}
    assert st["damage_detection"] == "REVIEW_REQUIRED" and st["asset_detection"] == "COMPLETED"
    assert st["tracking"] in ("COMPLETED", "REVIEW_REQUIRED") and st["geolocation"] in ("COMPLETED", "REVIEW_REQUIRED")


# ================================================================ backend integration (job queue + API)
pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401


def _zip(p: Path) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in sorted(p.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(p).as_posix())
    return buf.getvalue()


def test_backend_plan_execution_status_and_cancellation(env, tmp_path):  # noqa: F811
    import hashlib

    from margatlas.backend.jobs import claim, run_job, work_once
    from margatlas.backend.models import ProcessingJob
    from margatlas.package.synthetic import generate

    c, h = env["c"], env["h"]
    data = _zip(generate(tmp_path / "pkg", seed=21, duration_s=40))
    sid = upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"]

    plan = c.get(f"/surveys/{sid}/plan", headers=h["eng"]).json()
    st = {t["task"]: t["predicted_state"] for t in plan["tasks"]}
    assert st["width"] == "SKIPPED" and st["hazards"] == "READY" and plan["planner"] == "deterministic"

    j = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m22-a"}, json={}).json()["job_id"]
    assert work_once(env["S"], 600) == "succeeded"
    ex = c.get(f"/jobs/{j}/execution", headers=h["eng"]).json()
    assert ex["plan"]["plan_id"] == plan["plan_id"] and ex["result"]["state"] == "partial"
    tasks = {t["task"]: t for t in ex["tasks"]}
    assert tasks["width"]["state"] == "SKIPPED" and "no camera video" in tasks["width"]["reason"]
    stages = {s["stage"]: s for s in c.get(f"/jobs/{j}", headers=h["eng"]).json()["stages"]}
    assert stages["width"]["status"] == "skipped" and "no camera video" in stages["width"]["reason"]
    assert stages["hazards"]["status"] in ("ran", "reused")

    q = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m22-b"}, json={}).json()["job_id"]
    assert c.post(f"/jobs/{q}/cancel", headers=h["view"]).status_code == 403
    assert c.post(f"/jobs/{q}/cancel", headers=h["eng"]).json()["status"] == "cancelled"
    assert work_once(env["S"], 600) is None  # a cancelled job is never claimed

    r = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m22-c"}, json={}).json()["job_id"]
    with env["S"]() as s:
        got = claim(s, 600, "w")
        assert got.id == r
        s.get(ProcessingJob, r).cancel_requested = True  # cancellation requested while running
        s.commit()
    assert run_job(env["S"], r) == "cancelled"
    assert c.get(f"/jobs/{r}/execution", headers=h["eng"]).json()["result"]["state"] == "cancelled"
