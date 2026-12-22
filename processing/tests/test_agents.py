"""M21 agent framework: registration, capability discovery, input validation, tool invocation, missing prerequisites,
failed execution, parity with the backend pipeline, and the database-backed agents (history, reports and the
existing M20 CoWorker) on SYNTHETIC surveys. Detector outputs in these tests come from a labelled test double
(projected synthetic targets), never from a model run presented as real."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.agents import AgentContext, AgentRegistry, BaseAgent, default_registry
from margatlas.agents.adapters import default_tools
from margatlas.agents.base import Outcome
from margatlas.agents.registry import RegistrationError
from margatlas.agents.tools import ToolNotAllowed
from margatlas.contracts.agents import (
    AgentResult,
    AgentSpec,
    AgentState,
    Capability,
    InputKind,
    InputSpec,
    OutputSpec,
    ReadinessReport,
    ResourceRequirements,
    ToolSpec,
    new_task_id,
)

ROSTER = {
    1: "Master Survey Orchestrator",
    2: "Computer Vision Agent",
    3: "Road Geometry Agent",
    4: "Sensor Fusion Agent",
    5: "Geospatial Intelligence Agent",
    6: "Road Damage Agent",
    7: "Infrastructure Asset Agent",
    8: "Evidence Verification Agent",
    9: "Uncertainty Assessment Agent",
    10: "Road Condition Analysis Agent",
    11: "Historical Monitoring Agent",
    12: "Maintenance Planning Agent",
    13: "Report Generation Agent",
    14: "AI Government CoWorker",
}
RES = ResourceRequirements(peak_ram_basis="test")
FFMPEG = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required to synthesise video")


def _spec(agent_id, number, **kw) -> AgentSpec:
    base = dict(
        agent_id=agent_id,
        number=number,
        name=agent_id,
        version="0.0.1",
        role="test agent",
        capabilities=[Capability(name="c", description="d", tools=kw.pop("cap_tools", ["validate_package"]))],
        allowed_tools=["validate_package"],
        resources=RES,
        validation_evidence="none",
    )
    return AgentSpec(**(base | kw))


# ================================================================ registration
def test_all_14_roles_registered_with_complete_specs():
    reg = default_registry()
    assert len(reg) == 14
    assert {a.spec.number: a.spec.name for a in reg.agents()} == ROSTER
    for sp in reg.specs():
        assert sp.version and sp.role and sp.capabilities and sp.resources.peak_ram_basis
        assert sp.resources.network is False
        assert sp.validation_evidence in ("public_dataset", "synthetic_only", "none")
        AgentSpec.model_validate_json(sp.model_dump_json())  # round trip through the contract
    plan = reg.plan()
    assert len(plan) == 13 and "master_survey_orchestrator" not in plan
    pos = {a: i for i, a in enumerate(plan)}
    for a in plan:  # dependencies always run first
        for d in (*reg.get(a).spec.requires, *reg.get(a).spec.after):
            assert pos[d] < pos[a]
    cw = reg.get("government_coworker").spec
    assert cw.allowed_tools == ["coworker_ask"] and "M20" in cw.reuses
    assert reg.get("government_coworker").tools.get("coworker_ask").spec.engine == "margatlas.coworker.service.ask"


def test_registration_rejects_inconsistent_agents():
    tools = default_tools()

    def make(spec):
        return type("T", (BaseAgent,), {"spec": spec, "run": lambda self, c, t, o: None})(tools)

    reg = AgentRegistry(tools)
    reg.register(make(_spec("aaa", 20)))
    with pytest.raises(RegistrationError, match="already registered"):
        reg.register(make(_spec("aaa", 21)))
    with pytest.raises(RegistrationError, match="role number"):
        reg.register(make(_spec("bbb", 20)))
    with pytest.raises(RegistrationError, match="unknown tools"):
        reg.register(make(_spec("ccc", 22, allowed_tools=["rm_rf"], cap_tools=["rm_rf"])))
    with pytest.raises(RegistrationError, match="unknown contracts"):
        reg.register(make(_spec("ddd", 23, outputs=[OutputSpec(name="o", kind="summary", contracts=["Nope"],
                                                                description="x")])))  # fmt: skip
    reg.register(make(_spec("eee", 24, requires=["ghost"])))
    with pytest.raises(RegistrationError, match="unregistered agent"):
        reg.validate()

    reg2 = AgentRegistry(tools)
    reg2.register(make(_spec("xxx", 30, requires=["yyy"])))
    reg2.register(make(_spec("yyy", 31, requires=["xxx"])))
    with pytest.raises(RegistrationError, match="cycle"):
        reg2.validate()

    reg3 = AgentRegistry(tools)
    reg3.register(make(_spec("zzz", 32, inputs=[InputSpec(name="nobody_run", kind=InputKind.run, description="x")])))
    with pytest.raises(RegistrationError, match="produced by no agent"):
        reg3.validate()


def test_contract_rules_for_specs_readiness_and_results():
    with pytest.raises(ValidationError, match="not allowed"):
        _spec("fff", 40, cap_tools=["align_survey"])
    with pytest.raises(ValidationError, match="depend on itself"):
        _spec("fff", 40, requires=["fff"])
    with pytest.raises(ValidationError, match="needs a reference"):
        _spec("fff", 40, validation_evidence="synthetic_only")
    with pytest.raises(ValidationError, match="must say what it writes"):
        ToolSpec(name="t", engine="x.y", module="M01", read_only=False, description="d")
    now = datetime.now(UTC)
    with pytest.raises(ValidationError, match="BLOCKED needs"):
        ReadinessReport(agent_id="fff", state=AgentState.BLOCKED, checked_utc=now)
    rd = ReadinessReport(agent_id="fff", state=AgentState.READY, checked_utc=now)
    common = dict(task_id=new_task_id(), agent_id="fff", agent_version="0.0.1", margatlas_version="x", readiness=rd,
                  started_utc=now, finished_utc=now)  # fmt: skip
    with pytest.raises(ValidationError, match="FAILED needs"):
        AgentResult(**common, state=AgentState.FAILED)
    with pytest.raises(ValidationError, match="REVIEW_REQUIRED needs"):
        AgentResult(**common, state=AgentState.REVIEW_REQUIRED, confidence_unavailable_reason="x")
    with pytest.raises(ValidationError, match="BLOCKED result"):
        AgentResult(**common, state=AgentState.BLOCKED)
    with pytest.raises(ValidationError, match="final state"):
        AgentResult(**common, state=AgentState.RUNNING)
    with pytest.raises(ValidationError, match="confidence metadata"):
        AgentResult(**common, state=AgentState.COMPLETED)


# ================================================================ discovery
def test_capability_discovery_and_honest_availability():
    reg = default_registry()
    d = reg.discover(capability="tracking")
    assert [x["agent_id"] for x in d] == ["computer_vision"] and d[0]["modules"] == ["M09"]
    assert {x["agent_id"] for x in reg.discover(contract="HazardRecord")} == {"road_condition_analysis"}
    assert [x["agent_id"] for x in reg.discover(tool="coworker_ask")] == ["government_coworker"]
    av = {a.agent_id: a for a in reg.availability()}
    assert all(a.last_state is None for a in av.values())  # nothing has run: no agent is reported as working
    assert "damage model" in av["road_damage"].needs_configuration
    assert {"device calibration", "mount calibration"} <= set(av["road_geometry"].needs_configuration)

    tools = default_tools()  # a tool whose dependency is missing on this machine
    tools.register(
        ToolSpec(name="needs_missing", engine="x.y", module="M01", read_only=True, description="d",
                 python_modules=["margatlas_module_that_does_not_exist"]),
        lambda: None,
    )  # fmt: skip

    class Needy(BaseAgent):
        spec = _spec("needy", 50, allowed_tools=["needs_missing"], cap_tools=["needs_missing"])

        def run(self, ctx, t, out):
            raise AssertionError("must not run")

    reg2 = AgentRegistry(tools)
    agent = reg2.register(Needy(tools))
    a = reg2.availability()[0]
    assert a.environment == "tools_unavailable" and "not installed" in a.unavailable[0].reason
    r = agent.execute(AgentContext())
    assert r.state is AgentState.BLOCKED and r.readiness.missing[0].name == "tool:needs_missing"
    assert reg2.availability()[0].last_state is AgentState.BLOCKED


# ================================================================ input validation
@FFMPEG
def test_input_validation_blocks_with_reasons(tmp_path):
    from margatlas.package.synthetic import generate

    reg = default_registry()
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "manifest.json").write_text('{"survey_id": "nope"}')
    r = reg.get("sensor_fusion").execute(AgentContext(package=bad, runs_dir=tmp_path / "runs"))
    assert r.state is AgentState.BLOCKED and "SurveyManifest" in r.readiness.missing[0].reason
    assert r.tool_calls == []  # nothing ran

    vid = generate(tmp_path / "vid", seed=5, duration_s=6, with_video=True, video_size=(64, 36))
    (tmp_path / "dev.json").write_text("{not json")
    ctx = AgentContext(package=vid, device_cal=tmp_path / "dev.json", damage_model_dir=tmp_path / "model")
    agent = reg.get("road_geometry")
    miss = {m.name: m for m in agent.check(ctx).missing}
    assert "DeviceCalibration" in miss["device_cal"].reason and "no mount calibration" in miss["mount_cal"].reason
    assert "ingest_run" in miss

    m = tmp_path / "model"
    m.mkdir()
    dmg = reg.get("road_damage")
    assert "no model_card.json" in {x.name: x for x in dmg.check(ctx).missing}["damage_model"].reason
    (m / "model_card.json").write_text(json.dumps({"kind": "asset_detector"}))
    assert "is an asset model" in {x.name: x for x in dmg.check(ctx).missing}["damage_model"].reason
    (m / "model_card.json").write_text(json.dumps({"weights_sha256": "0" * 64}))
    assert "model.pt missing" in {x.name: x for x in dmg.check(ctx).missing}["damage_model"].reason
    (m / "model.pt").write_bytes(b"weights")
    assert "does not match" in {x.name: x for x in dmg.check(ctx).missing}["damage_model"].reason


def test_visual_agents_do_not_apply_without_video(tmp_path):
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=3, duration_s=10)
    reg = default_registry()
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs", damage_model_dir=tmp_path)
    for a in ("road_damage", "infrastructure_asset", "computer_vision", "road_geometry", "geospatial_intelligence"):
        r = reg.get(a).execute(ctx)
        assert r.state is AgentState.SKIPPED and "no camera video" in r.skip_reason and not r.tool_calls


# ================================================================ tool invocation
def test_tool_invocation_is_allow_listed_and_logged(tmp_path):
    from margatlas.package.synthetic import generate

    tools = default_tools()
    pkg = generate(tmp_path / "pkg", seed=3, duration_s=20)
    s = tools.session("x", ["validate_package"])
    out = s.call("validate_package", pkg)
    assert out["valid"] and "SYNTHETIC_DATA" in out["info"]
    with pytest.raises(ToolNotAllowed):
        s.call("align_survey", pkg)
    assert [(c.tool, c.status) for c in s.calls] == [("validate_package", "ok"), ("align_survey", "refused")]

    s2 = tools.session("y", ["ingest_survey"])
    a = s2.call("ingest_survey", pkg, tmp_path / "runs")
    b = s2.call("ingest_survey", pkg, tmp_path / "runs")  # deterministic run id: reused, as in the backend pipeline
    assert a == b and [c.status for c in s2.calls] == ["ok", "reused"]

    class Rogue(BaseAgent):  # an agent that tries a tool it is not allowed
        spec = _spec("rogue", 60)

        def run(self, ctx, t, out: Outcome):
            t.call("assess_hazards")

    r = Rogue(tools).execute(AgentContext())
    assert r.state is AgentState.FAILED and r.errors[0].code == "TOOL_NOT_ALLOWED"


# ================================================================ missing prerequisites (sensors-only survey)
def test_sensors_only_survey_states_and_reasons(tmp_path):
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=9, duration_s=60)
    reg = default_registry()
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs")
    res = reg.get("master_survey_orchestrator").execute(ctx)
    st = res.details["states"]
    assert res.state is AgentState.COMPLETED and res.details["result_state"] == "partial"
    done = {a for a, s in st.items() if s == "COMPLETED"}
    assert done == {"ingest", "align", "motion", "hazards", "assessment", "hazard_verification",
                    "evidence_verification", "uncertainty_assessment"}  # fmt: skip
    assert res.details["blocked"] == {"orient": "mount_calibration: no mount calibration registered"}
    visual = {"width", "damage_detection", "asset_detection", "tracking", "geolocation"}
    assert set(res.details["skipped"]) == visual and all(
        "no camera video" in v for v in res.details["skipped"].values()
    )
    caps = {c["capability"]: c for c in res.details["missing_capabilities"]["hazards"]}
    assert set(caps) == {"hazard_evidence_fusion.width_evidence", "hazard_evidence_fusion.camera_evidence"}
    assert "no camera video" in caps["hazard_evidence_fusion.width_evidence"]["reason"]
    sf = ctx.results["sensor_fusion"]  # last task of the agent: alignment
    assert sf.capability == "gnss_alignment" and [c.tool for c in sf.tool_calls] == ["align_survey"]
    assert sf.confidence and "synthetic" in [d.value for d in sf.confidence.data_status]
    assert all(e.sha256 for e in sf.evidence)
    ev = ctx.results["evidence_verification"].details
    assert ev["package"]["valid"] and ev["records"]["issue_count"] == 0 and not ev["evidence"]["missing_files"]
    for r in ctx.results.values():  # every result is a valid contract record
        AgentResult.model_validate_json(r.model_dump_json())


# ================================================================ failed execution
def test_failed_tool_blocks_only_its_dependants(tmp_path):
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=9, duration_s=40)
    tools = default_tools()

    def broken(*a, **k):
        raise RuntimeError("simulated engine failure")

    tools.replace("fuse_hazards", broken)
    reg = default_registry(tools)
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs")
    res = reg.get("master_survey_orchestrator").execute(ctx)
    assert res.state is AgentState.FAILED and res.errors[0].code == "SUBAGENT_FAILED"
    st = res.details["states"]
    assert st["hazards"] == "FAILED" and "simulated engine failure" in res.details["failed"]["hazards"]
    rc = ctx.results["road_condition_analysis"]
    assert rc.errors[0].code == "TOOL_FAILED" and rc.errors[0].tool == "fuse_hazards"
    assert (
        st["assessment"] == "BLOCKED"
        and "needs task hazards, which ended FAILED" in res.details["blocked"]["assessment"]
    )
    for a in ("ingest", "align", "motion", "evidence_verification", "uncertainty_assessment"):  # independent tasks ran
        assert st[a] == "COMPLETED"
    assert "hazards_run" not in ctx.artefacts  # outputs of a failed task are not published


# ================================================================ full file-based run + parity with the pipeline
def _calibrations(tmp: Path):
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.common import derived_id

    run = "run_" + "C" * 26
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", run, "dev"), device_manufacturer="SYNTHETIC", device_model="SIM",
        camera_id="back", calibrated_utc=now,
        intrinsics=CameraIntrinsics(width_px=640, height_px=360, fx_px=500, fy_px=500, cx_px=320, cy_px=180,
                                    source="nominal_fov"),
    )  # fmt: skip
    mc = MountCalibration(
        calibration_id=derived_id("cal", run, "mount"), device_calibration_id=dc.calibration_id,
        display_rotation_deg=90, height_m=1.1, sigma_height_m=0.02, height_method="measured_tape", pitch_deg=-15.0,
        roll_deg=0.0, sigma_pitch_deg=0.3, sigma_roll_deg=0.3, orientation_method="imu_gravity_at_rest",
        scale_verified=False, grade="acceptable", grade_reasons=["synthetic"], calibrated_utc=now,
    )  # fmt: skip
    (tmp / "dev.json").write_text(dc.model_dump_json())
    (tmp / "mount.json").write_text(mc.model_dump_json())
    return tmp / "dev.json", tmp / "mount.json"


def _synthetic_detections(pkg: Path, tmp: Path, out: dict | None = None) -> str:
    """VisualDetection rows of two synthetic potholes projected with the calibrated camera (test double)."""
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.projection import GroundProjector, MountState
    from margatlas.contracts.common import derived_id
    from margatlas.contracts.derived import VisualDetection
    from margatlas.contracts.ingest import FrameQuality
    from margatlas.fusion.geoloc import PoseTrack
    from margatlas.ingest.pipeline import ProcessParams, process_survey

    runs = tmp / "prep_runs"
    ing = process_survey(pkg, runs, ProcessParams(sample_interval_s=0.5, save_frames=True))
    ali = align_survey(pkg, runs, ingest_run=ing)
    proj = GroundProjector(np.array([[500.0, 0, 320], [0, 500.0, 180], [0, 0, 1]]), np.zeros(5),
                           MountState(1.1, -15.0, 0.0))  # fmt: skip
    poses = PoseTrack.from_alignment_run(ali)
    man = json.loads((pkg / "manifest.json").read_text())
    seg = man["video_segments"][0]
    fq = [FrameQuality.model_validate_json(x)
          for x in (ing / "video" / seg["segment_id"] / "frame_quality.jsonl").read_text().splitlines()]  # fmt: skip
    mid = next(q for q in fq if q.t_mono_ns and poses.at(q.t_mono_ns) and poses.at(q.t_mono_ns)["speed"] > 5)
    p0 = poses.at(mid.t_mono_ns)
    psi = np.radians(p0["heading_deg"])
    f0, l0 = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
    base = np.array([p0["e"], p0["n"]]) + 14 * f0
    targets = {"A": base + 0.4 * l0, "B": base - 2.6 * l0}
    if out is not None:  # scenario tests (M24) need the ground truth
        out |= {"targets": targets, "poses": poses, "alignment_run": ali}
    run = "run_" + "D" * 26
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    prov = dict(data_status="synthetic", producer_module="test.double", producer_version="0", algorithm="projection",
                model={"name": "test-double", "version": "0", "license": "test"}, run_id=run, created_utc=now)  # fmt: skip
    rows = []
    for q in fq:
        ps = poses.at(q.t_mono_ns) if q.t_mono_ns else None
        if ps is None:
            continue
        h = np.radians(ps["heading_deg"])
        for name, tg in targets.items():
            d = tg - np.array([ps["e"], ps["n"]])
            x, y = float(d @ np.array([np.sin(h), np.cos(h)])), float(d @ np.array([-np.cos(h), np.sin(h)]))
            px = proj.to_pixel(x, y) if 3 < x < 18 else None
            if px is None or not (0 <= px[0] < 640 and 0 <= px[1] < 360):
                continue
            u, v = px
            rows.append(
                VisualDetection(
                    detection_id=derived_id("det", run, q.frame_index, name), survey_id=man["survey_id"],
                    segment_id=seg["segment_id"], frame_index=q.frame_index, t_mono_ns=q.t_mono_ns, category="defect",
                    class_label="pothole", bbox_px=(u - 6, v - 4, u + 6, v + 4), score=0.8, provenance=prov,
                    quality_flags=["SYNTHETIC_INPUT", "MODEL_UNVALIDATED"],
                    evidence=[dict(evidence_id=derived_id("evd", run, q.frame_index, name), kind="video_frame",
                                   survey_id=man["survey_id"], path=seg["video_path"], frame_index=q.frame_index)],
                )
            )  # fmt: skip
    assert len(rows) >= 9
    return "".join(r.model_dump_json() + "\n" for r in rows)


def _fake_detect(rows: str):
    from margatlas.package.validate import sha256_file

    def detect(pkg, ingest_run, model_dir, runs_dir, device="cpu"):  # the detect_damage adapter signature
        sid = json.loads((pkg / "manifest.json").read_text())["survey_id"]
        d = runs_dir / sid / ("run_" + "D" * 26)
        if d.exists():
            raise FileExistsError(f"{d} exists")
        d.mkdir(parents=True)
        (d / "detections.jsonl").write_text(rows)
        (d / "run.json").write_text(json.dumps({"run_id": d.name, "module": "test.double",
                                                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")}}))  # fmt: skip
        return d

    return detect


def _test_model(tmp: Path) -> Path:
    m = tmp / "model_test_double"
    m.mkdir()
    (m / "model.pt").write_bytes(b"test double, not a model")
    card = {"model_id": "test-double", "status": "test_double_not_a_model",
            "weights_sha256": hashlib.sha256(b"test double, not a model").hexdigest()}  # fmt: skip
    (m / "model_card.json").write_text(json.dumps(card))
    return m


@FFMPEG
def test_full_file_run_executes_every_file_engine_and_matches_the_pipeline(tmp_path, monkeypatch):
    import margatlas.damage.registry as registry
    from margatlas.backend.pipeline import PipelineConfig, run_pipeline
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360),
                   video_fps=10)  # fmt: skip
    dev, mount = _calibrations(tmp_path)
    rows = _synthetic_detections(pkg, tmp_path)
    model = _test_model(tmp_path)

    tools = default_tools()
    tools.replace("detect_damage", _fake_detect(rows))
    reg = default_registry(tools)
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "agent_runs", device_cal=dev, mount_cal=mount,
                       damage_model_dir=model)  # fmt: skip
    res = reg.get("master_survey_orchestrator").execute(ctx)
    st = res.details["states"]
    ran = {a for a, s in st.items() if s in ("COMPLETED", "REVIEW_REQUIRED")}
    assert ran == set(st) - {"asset_detection"}, st
    assert st["asset_detection"] == "BLOCKED" and "no asset model" in res.details["blocked"]["asset_detection"]
    assert st["damage_detection"] == "REVIEW_REQUIRED"  # detections from an unvalidated model
    assert ctx.results["computer_vision"].details["tracks"]["confirmed"] >= 2
    assert ctx.results["geospatial_intelligence"].details["object_locations"] >= 1
    hz = ctx.results["road_condition_analysis"]
    assert hz.capability == "hazard_evidence_fusion" and hz.missing_capabilities == []  # all evidence present
    unc = ctx.results["uncertainty_assessment"]
    assert unc.confidence.uncertainty and unc.details["caution_flags"].get("MODEL_UNVALIDATED")
    assert ctx.results["evidence_verification"].details["evidence"]["references_checked"] > 0

    monkeypatch.setattr(registry, "detect_survey", _fake_detect(rows))
    stages = run_pipeline(pkg, tmp_path / "pipe_runs",
                          PipelineConfig(device_cal=dev, mount_cal=mount, damage_model_dir=model))  # fmt: skip
    pipe = {s["stage"]: s.get("run_id") for s in stages if s["status"] in ("ran", "reused")}
    agent = {
        "ingest": ctx.artefacts["ingest_run"].name, "align": ctx.artefacts["alignment_run"].name,
        "orient": ctx.artefacts["orientation_run"].name, "motion": ctx.artefacts["motion_run"].name,
        "width": ctx.artefacts["width_run"].name, "damage_detection": ctx.artefacts["damage_detection_run"].name,
        "tracking": ctx.artefacts["tracking_run"].name, "geolocation": ctx.artefacts["positioning_run"].name,
        "hazards": ctx.artefacts["hazards_run"].name, "assessment": ctx.artefacts["assessment_run"].name,
    }  # fmt: skip
    assert pipe == agent  # same deterministic runs as the backend pipeline


@FFMPEG
def test_zero_detections_skip_tracking_like_the_pipeline(tmp_path):
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=41, duration_s=20, with_video=True, video_size=(640, 360))
    dev, mount = _calibrations(tmp_path)
    tools = default_tools()
    tools.replace("detect_damage", _fake_detect(""))
    reg = default_registry(tools)
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs", device_cal=dev, mount_cal=mount,
                       damage_model_dir=_test_model(tmp_path))  # fmt: skip
    reg.get("master_survey_orchestrator").execute(ctx)
    assert ctx.results["road_damage"].state is AgentState.COMPLETED
    assert "not evidence" in ctx.results["road_damage"].details["note"]
    cv = ctx.results["computer_vision"]
    assert cv.state is AgentState.SKIPPED and cv.skip_reason == "detection ran but produced no detections"
    assert "geospatial_intelligence" not in ctx.results  # never dispatched: its prerequisite was skipped


def test_evidence_verification_detects_tampering(tmp_path):
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=9, duration_s=40)
    reg = default_registry()
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs")
    reg.get("master_survey_orchestrator").execute(ctx)
    imu = pkg / "imu.csv"
    imu.write_text(imu.read_text() + "\n")  # tamper with raw evidence after processing
    ev = reg.get("evidence_verification").execute(ctx)
    assert ev.state is AgentState.REVIEW_REQUIRED
    assert any("does not validate" in r for r in ev.review_reasons)
