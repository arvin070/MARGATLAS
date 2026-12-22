"""Backend pipeline regression (found by the M17 MVP-readiness run): a detection model that finds nothing on a
survey (a road without visible defects, or synthetic frames) must not fail the whole job; tracking and geolocation
are skipped with the reason and the later stages still run. Synthetic data only."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime

import pytest


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required to synthesise video")
def test_empty_detections_do_not_fail_the_pipeline(tmp_path, monkeypatch):
    import margatlas.damage.registry as registry
    from margatlas.backend.pipeline import PipelineConfig, run_pipeline
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.common import derived_id
    from margatlas.package.synthetic import generate

    run = "run_" + "C" * 26
    tmp = tmp_path
    pkg = generate(tmp / "pkg", seed=41, duration_s=20, with_video=True, video_size=(640, 360))
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", run, "dev"),
        device_manufacturer="SYNTHETIC",
        device_model="SIM",
        camera_id="back",
        intrinsics=CameraIntrinsics(
            width_px=640, height_px=360, fx_px=500, fy_px=500, cx_px=320, cy_px=180, source="nominal_fov"
        ),
        calibrated_utc=now,
    )
    mc = MountCalibration(
        calibration_id=derived_id("cal", run, "mount"),
        device_calibration_id=dc.calibration_id,
        display_rotation_deg=90,
        height_m=1.1,
        sigma_height_m=0.02,
        height_method="measured_tape",
        pitch_deg=-15.0,
        roll_deg=0.0,
        sigma_pitch_deg=0.3,
        sigma_roll_deg=0.3,
        orientation_method="imu_gravity_at_rest",
        scale_verified=False,
        grade="acceptable",
        grade_reasons=["synthetic"],
        calibrated_utc=now,
    )
    (tmp / "dev.json").write_text(dc.model_dump_json())
    (tmp / "mount.json").write_text(mc.model_dump_json())

    def fake_detect(pkg_, ingest_run, model_dir, runs_dir):  # a model run that detected nothing
        sid = json.loads((pkg_ / "manifest.json").read_text())["survey_id"]
        d = runs_dir / sid / ("run_" + "E" * 26)
        d.mkdir(parents=True)
        (d / "detections.jsonl").write_text("")
        (d / "run.json").write_text(
            json.dumps({"run_id": d.name, "module": "processing.damage", "status": "succeeded"})
        )
        return d

    monkeypatch.setattr(registry, "detect_survey", fake_detect)
    # since M22 the orchestrator verifies the model directory (card + weights hash) before dispatching detection
    import hashlib

    mdir = tmp / "model_test_double"
    mdir.mkdir()
    (mdir / "model.pt").write_bytes(b"test double")
    (mdir / "model_card.json").write_text(
        json.dumps({"model_id": "test-double", "weights_sha256": hashlib.sha256(b"test double").hexdigest()})
    )
    st = run_pipeline(
        pkg,
        tmp / "runs",
        PipelineConfig(device_cal=tmp / "dev.json", mount_cal=tmp / "mount.json", damage_model_dir=mdir),
    )
    by = {s["stage"]: s for s in st}
    assert by["damage_detection"]["status"] == "ran"
    assert by["tracking"]["status"] == "skipped" and "no detections" in by["tracking"]["reason"]
    assert by["geolocation"]["status"] == "skipped"
    assert by["hazards"]["status"] == "ran" and by["assessment"]["status"] == "ran"
    assert by["width"]["status"] == "ran"
