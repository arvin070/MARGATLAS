"""M26 agent observability, fault recovery and optimisation: per-task telemetry (measured), structured logs without
sensitive content, health checks, the Agent Control Centre API (registered vs operational vs field validated),
model caching, VRAM-aware device choice with CPU fallback, bounded concurrency and sandboxed evidence paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from margatlas.agents import AgentContext, default_registry
from margatlas.agents.adapters import default_tools
from margatlas.agents.executor import ExecutionOptions
from margatlas.agents.orchestrator import orchestrate
from margatlas.obs.logs import configure, event, redact
from margatlas.obs.resources import ResourceMonitor, bounded_workers, system_snapshot


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    from margatlas.package.synthetic import generate

    return generate(tmp_path_factory.mktemp("o") / "pkg", seed=9, duration_s=40)


def test_every_task_has_measured_telemetry(pkg, tmp_path):
    from margatlas.agents.adapters import motion as real_motion

    n = {"i": 0}

    def flaky(*a, **k):
        n["i"] += 1
        if n["i"] == 1:
            raise OSError("transient")
        return real_motion(*a, **k)

    tools = default_tools()
    tools.replace("motion_survey", flaky)
    reg = default_registry(tools)
    _, res = orchestrate(AgentContext(package=pkg, runs_dir=tmp_path / "runs"), reg, max_attempts=2)
    rec = {r.task: r for r in res.tasks}
    al = rec["align"].telemetry
    assert al.agent_id == "sensor_fusion" and al.state == "COMPLETED" and al.duration_s > 0
    assert al.resources["rss_peak_mib"] > 0 and al.resources["cpu_s"] >= 0
    assert al.tool_calls[0]["tool"] == "align_survey" and al.tool_calls[0]["module"] == "M04"
    assert al.inputs.get("ingest_run", "").startswith("run_") and al.outputs["alignment_run"].startswith("run_")
    assert al.depends_on == ["ingest"] and al.evidence and al.queue_wait_s is not None
    mo = rec["motion"].telemetry
    assert mo.attempts == 2 and len(mo.resources["attempts"]) == 2  # each attempt measured
    w = rec["width"].telemetry
    assert w.state == "SKIPPED" and "no camera video" in w.failure_reason and w.duration_s is None  # never ran
    for r in res.tasks:  # GPU memory is measured (nvidia-smi) or explicitly unknown, never invented
        if r.telemetry.resources:
            m = r.telemetry.resources["attempts"][0]
            assert m["gpu_process_peak_mib"] is None or m["gpu_process_peak_mib"] >= 0
            assert m["gpu_note"] is None or "not measured" in m["gpu_note"]


def test_structured_logs_contain_no_sensitive_content(pkg, tmp_path):
    log = tmp_path / "agents.jsonl"
    configure(log)
    _, res = orchestrate(AgentContext(package=pkg, runs_dir=tmp_path / "runs"), default_registry(),
                         options=ExecutionOptions())  # fmt: skip
    event("coworker_question", question="Where is the school of ravi@example.org?", comment="private note",
          detail="Authorization: Bearer abcdefghijklmnop password=hunter2 /home/alice/surveys/x")  # fmt: skip
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    kinds = {x.get("event") for x in lines}
    assert {"plan_started", "task_dispatched", "task_finished"} <= kinds
    fin = [x for x in lines if x.get("event") == "task_finished" and x.get("task") == "align"][-1]
    assert fin["state"] == "COMPLETED" and fin["duration_s"] > 0
    text = log.read_text()
    for secret in (
        "ravi@example.org",
        "private note",
        "abcdefghijklmnop",
        "hunter2",
        "/home/alice",
        "Where is the school",
    ):
        assert secret not in text
    assert redact({"answer_markdown": "x", "nested": {"token": "t"}}) == {"answer_markdown": "[REDACTED]",
                                                                         "nested": {"token": "[REDACTED]"}}  # fmt: skip


def test_resource_measurement_and_bounded_concurrency(tmp_path):
    with ResourceMonitor(interval_s=0.01, gpu=False) as m:
        buf = bytearray(64 * 2**20)  # 64 MiB, touched
        for i in range(0, len(buf), 4096):
            buf[i] = 1
    assert m.result["rss_peak_mib"] >= m.result["rss_start_mib"] + 50 and m.result["samples"] > 0
    assert m.result["gpu_note"] and "not measured" in m.result["gpu_note"]
    del buf
    snap = system_snapshot(tmp_path)
    assert snap["ram_total_mib"] and snap["cpu_count"] and "devices" in snap["gpu"]
    n, why = bounded_workers(64)
    assert 1 <= n <= 64 and "available RAM" in why


def test_model_cache_keeps_one_large_model(tmp_path, monkeypatch):
    import margatlas.damage.model as dm

    made = []

    class Dummy:
        def __init__(self, weights, *a, **k):
            made.append(str(weights))

    monkeypatch.setattr(dm, "TorchvisionDetector", Dummy)
    dm.release_models()
    a, b = tmp_path / "a.pt", tmp_path / "b.pt"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    kw = dict(classes=("x",), backbone="m")
    d1 = dm.cached_detector(a, 1, 2, **kw)
    assert dm.cached_detector(a, 1, 2, **kw) is d1  # hit: not reloaded
    dm.cached_detector(b, 1, 2, **kw)  # another model evicts the first: never two resident
    assert made == [str(a), str(b)] and len(dm._CACHE) == 1
    dm.release_models()


def test_device_choice_inspects_the_gpu_and_falls_back_to_cpu(tmp_path, monkeypatch):
    import margatlas.agents.adapters as ad
    import margatlas.damage.registry as reg
    import margatlas.obs.gpu as g

    cfg = g.choose_detector_config(tmp_path, allow_gpu=True)
    assert cfg["device"] in ("cpu", "cuda") and cfg["reason"] and "nvidia_smi" in cfg
    assert g.choose_detector_config(tmp_path, allow_gpu=False)["device"] == "cpu"
    calls = []

    def fake_detect(pkg, ingest_run, model_dir, runs_dir, **kw):
        calls.append(kw.get("device", "cpu"))
        if kw.get("device") == "cuda":
            raise RuntimeError("CUDA out of memory. Tried to allocate 512 MiB")
        return Path("cpu-run")

    monkeypatch.setattr(reg, "detect_survey", fake_detect)
    monkeypatch.setattr(g, "choose_detector_config", lambda d, allow_gpu=True: {"device": "cuda", "batch_size": 4,
                                                                                 "reason": "test"})  # fmt: skip
    assert ad.detect_damage(Path("p"), Path("i"), tmp_path, Path("r"), device="cuda") == Path("cpu-run")
    assert calls == ["cuda", "cpu"]  # CUDA failure -> GPU released -> CPU


def test_evidence_paths_are_sandboxed_to_the_package(pkg, tmp_path):
    from margatlas.agents.inspect import verify_evidence

    d = tmp_path / "run_X"
    d.mkdir()
    evd = {"evidence_id": "evd_1", "kind": "video_frame", "path": "../../../etc/passwd"}
    (d / "r.jsonl").write_text(json.dumps({"evidence": [evd]}) + "\n")
    out = verify_evidence(pkg, [d])
    assert out["outside_package"] == ["../../../etc/passwd"] and out["files_hashed"] == 0


# ================================================================ API: Control Centre, health, permissions
pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401


def test_control_centre_api(env, tmp_path):  # noqa: F811
    import hashlib

    from margatlas.backend.jobs import work_once
    from margatlas.package.synthetic import generate
    from test_orchestration import _zip

    c, h = env["c"], env["h"]
    data = _zip(generate(tmp_path / "pkg", seed=31, duration_s=30))
    sid = upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"]
    c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m26"}, json={})
    assert work_once(env["S"], 600) == "succeeded"
    ag = c.get("/agents", headers=h["view"]).json()
    by = {a["agent_id"]: a for a in ag["agents"]}
    assert ag["counts"]["registered"] == 14 and ag["counts"]["field_validated"] == 0
    assert by["sensor_fusion"]["operational"] and "successful task" in by["sensor_fusion"]["operational_basis"]
    assert (
        not by["infrastructure_asset"]["operational"]
        and "registered only" in by["infrastructure_asset"]["operational_basis"]
    )
    sv = c.get(f"/surveys/{sid}/agents", headers=h["view"]).json()
    tasks = {t["task"]: t for t in sv["tasks"]}
    assert sv["job"]["status"] == "succeeded" and sv["running"] == [] and sv["graph"]
    assert tasks["align"]["telemetry"]["resources"]["rss_peak_mib"] > 0
    assert tasks["width"]["state"] == "SKIPPED" and tasks["width"]["reason"]
    assert c.get(f"/surveys/{sid}/agents", headers=h["sur"]).status_code == 200  # the uploader
    assert c.get("/agents/health", headers=h["view"]).status_code == 403
    hl = c.get("/agents/health", headers=h["eng"]).json()
    assert {x["check"] for x in hl["checks"]} >= {"database", "memory", "gpu", "ffmpeg", "agents"}
    other = c.post("/auth/token", json={"username": "ana", "password": PW}).json()  # analyst sees all surveys
    assert other.get("access_token")


def test_reprocessing_is_idempotent_across_run_directories(pkg, tmp_path):
    """Regression (found by the M26 benchmark): the M24 verification run id hashed timestamped run.json files."""
    _, a = orchestrate(AgentContext(package=pkg, runs_dir=tmp_path / "a"), default_registry())
    _, b = orchestrate(AgentContext(package=pkg, runs_dir=tmp_path / "b"), default_registry())
    assert a.artefacts == b.artefacts and "verification_run" in a.artefacts
