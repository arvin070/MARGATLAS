"""M03 integration tests: import, corrupted inputs, processing, association, reproducibility."""

import csv
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path

import pytest

from margatlas.contracts.capture import FramePTS
from margatlas.contracts.ingest import FrameAssociation, FrameQuality, SurveyQualityReport, SyncEstimate
from margatlas.ingest.importer import import_package, tree_sha256
from margatlas.ingest.pipeline import ProcessingError, ProcessParams, process_survey, verify_run
from margatlas.package.synthetic import generate
from margatlas.package.validate import sha256_file

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg missing"
)
FIX = Path(__file__).resolve().parents[2] / "fixtures"


def _rehash(pkg: Path):
    m = json.loads((pkg / "manifest.json").read_text())
    for f in m["files"]:
        f["sha256"], f["size_bytes"] = sha256_file(pkg / f["path"]), (pkg / f["path"]).stat().st_size
    (pkg / "manifest.json").write_text(json.dumps(m))


# ------------------------------------------------------------------ importer


def test_import_valid_fixture_read_only_and_idempotent(tmp_path):
    r = import_package(FIX / "synthetic" / "valid_minimal", tmp_path / "data")
    assert r.status == "imported", r.reasons
    dest = Path(r.dest)
    assert not os.access(dest / "gnss.csv", os.W_OK) or os.geteuid() == 0
    assert stat.S_IMODE((dest / "gnss.csv").stat().st_mode) == 0o444
    rec = json.loads((tmp_path / "data" / "imports" / f"{r.survey_id}.json").read_text())
    assert rec["manifest_sha256"] == sha256_file(dest / "manifest.json")
    assert tree_sha256(dest) == tree_sha256(FIX / "synthetic" / "valid_minimal")
    assert import_package(FIX / "synthetic" / "valid_minimal", tmp_path / "data").status == "already_imported"


@pytest.mark.parametrize(
    "case",
    [
        "hash_mismatch",
        "missing_stream_file",
        "naive_utc_timestamp",
        "gnss_time_backwards",
        "mock_gnss_claimed_recorded",
        "path_traversal",
    ],
)
def test_corrupted_or_invalid_packages_rejected_and_not_stored(tmp_path, case):
    r = import_package(FIX / "invalid" / "packages" / case, tmp_path / "data")
    assert r.status == "rejected"
    assert r.reasons
    assert not (tmp_path / "data" / "surveys").exists() or not any((tmp_path / "data" / "surveys").iterdir())
    assert not any((tmp_path / "data" / ".incoming").iterdir())  # staging cleaned


def test_import_zip_and_conflicting_survey_id(tmp_path):
    src = FIX / "synthetic" / "valid_minimal"
    z = tmp_path / "pkg.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in src.rglob("*"):
            zf.write(p, "svy/" + p.relative_to(src).as_posix())
    assert import_package(z, tmp_path / "data").status == "imported"
    other = shutil.copytree(src, tmp_path / "other")
    (other / "events.csv").write_text((other / "events.csv").read_text() + "")
    m = json.loads((other / "manifest.json").read_text())
    m["capture"]["notes"] = "different content, same survey id"
    (other / "manifest.json").write_text(json.dumps(m))
    r = import_package(other, tmp_path / "data")
    assert r.status == "rejected" and "different package" in r.reasons[0]


def test_zip_traversal_symlink_and_garbage_rejected(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../escape.txt", "x")
    assert import_package(z, tmp_path / "data").status == "rejected"
    z2 = tmp_path / "link.zip"
    with zipfile.ZipFile(z2, "w") as zf:
        info = zipfile.ZipInfo("pkg/manifest.json")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    r = import_package(z2, tmp_path / "data")
    assert r.status == "rejected" and "symlink" in r.reasons[0]
    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"not a zip")
    assert import_package(junk, tmp_path / "data").status == "rejected"


# ------------------------------------------------------------------ pipeline


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    """Synthetic package with known truth: camera drops, encoder drops, wrong manifest t0 (-90 ms), 40 ppm
    video drift, blur + dark windows, a 6 s GNSS dropout."""
    root = tmp_path_factory.mktemp("m03")
    pkg = generate(
        root / "pkg",
        seed=3,
        duration_s=30,
        with_video=True,
        video_size=(320, 180),
        video_fps=30,
        camera_drop_frames=(17, 140, 401, 733),
        encoder_drop_frames=(55, 300),
        true_t0_error_ns=-90_000_000,
        video_drift_ppm=40,
        video_effects=True,
        gnss_dropout_s=(14, 20),
    )
    before = tree_sha256(pkg)
    run = process_survey(pkg, root / "runs", ProcessParams(sample_interval_s=0.5))
    return pkg, run, before, root


def _seg_dir(run: Path) -> Path:
    return next((run / "video").iterdir())


def _rows(path: Path, model):
    return [model.model_validate_json(line) for line in path.read_text().splitlines()]


@needs_ffmpeg
def test_outputs_validate_and_raw_data_unchanged(scenario):
    pkg, run, before, _ = scenario
    assert tree_sha256(pkg) == before
    rec = json.loads((run / "run.json").read_text())
    assert rec["status"] == "succeeded" and rec["outputs"]
    for rel, sha in rec["outputs"].items():
        assert sha256_file(run / rel) == sha
    sd = _seg_dir(run)
    assert len(_rows(sd / "frame_pts.jsonl", FramePTS)) == len(_rows(sd / "frame_association.jsonl", FrameAssociation))
    SurveyQualityReport.model_validate_json((run / "survey_quality.json").read_text())


@needs_ffmpeg
def test_sync_recovers_truth_and_flags_manifest_mismatch(scenario):
    pkg, run, _, _ = scenario
    s = SyncEstimate.model_validate_json((_seg_dir(run) / "sync.json").read_text())
    first_anchor = int(next(csv.DictReader(open(pkg / "video" / "seg_000_camera_ts.csv")))["t_sensor_ns"])
    assert s.status == "anchor_verified"
    assert abs(s.t0_ns - first_anchor) < 1_000_000
    assert s.drift_ppm == pytest.approx(40, abs=3)
    assert s.manifest_disagreement_ns == pytest.approx(-90_000_000, abs=2_000_000)
    assert any("disagrees with manifest" in n for n in s.notes)
    assert "FRAME_TIME_ESTIMATED" in [f.value for f in s.quality_flags]


@needs_ffmpeg
def test_dropped_frames_and_gnss_dropout_reported_not_interpolated(scenario):
    _, run, _, _ = scenario
    q = json.loads((run / "survey_quality.json").read_text())
    seg = next(iter(q["metrics"]["video_segments"].values()))
    assert seg["pts_gaps_over_1_5x_median"] >= 5  # 4 camera + 2 encoder drops (adjacent drops may merge)
    assert seg["encoded_frames"] == 29 * 30 - 6
    rows = _rows(_seg_dir(run) / "frame_association.jsonl", FrameAssociation)
    t_start = min(r.t_mono_ns for r in rows)
    in_gap = [r for r in rows if 15e9 < r.t_mono_ns - t_start + 0.5e9 < 19e9]
    assert in_gap and all(r.gnss_status == "unavailable" and r.lat_deg is None for r in in_gap)
    assert all("GNSS gap" in r.gnss_unavailable_reason for r in in_gap)
    gaps = json.loads((run / "sensor_gaps.json").read_text())
    assert any(g["duration_s"] > 5 for g in gaps["gnss"])
    ok = [r for r in rows if r.gnss_status == "interpolated"]
    assert all(r.position_uncertainty_m >= 3.0 for r in ok)
    assert all(r.imu_status == "ok" for r in rows)  # IMU covers the whole recording in this scenario


@needs_ffmpeg
def test_blur_and_low_light_detected(scenario):
    _, run, _, _ = scenario
    rows = _rows(_seg_dir(run) / "frame_quality.jsonl", FrameQuality)
    blur = sum("MOTION_BLUR" in [f.value for f in r.quality_flags] for r in rows) / len(rows)
    dark = sum("LOW_LIGHT" in [f.value for f in r.quality_flags] for r in rows) / len(rows)
    assert blur == pytest.approx(0.2, abs=0.06)
    assert dark == pytest.approx(0.2, abs=0.06)
    assert all(r.image_path and (run / r.image_path).is_file() for r in rows)


@needs_ffmpeg
def test_reproducible_and_existing_run_protected(scenario):
    pkg, run, _, root = scenario
    with pytest.raises(FileExistsError):
        process_survey(pkg, root / "runs", ProcessParams(sample_interval_s=0.5))
    ok, diffs = verify_run(run, pkg)
    assert ok, diffs


@needs_ffmpeg
def test_missing_gyro_and_missing_anchors(tmp_path):
    pkg = generate(
        tmp_path / "p", seed=8, duration_s=12, with_video=True, video_fps=10, omit_gyro=True, omit_anchors=True
    )
    run = process_survey(pkg, tmp_path / "runs", ProcessParams(save_frames=False))
    s = json.loads((_seg_dir(run) / "sync.json").read_text())
    assert s["status"] == "event_only" and s["uncertainty_ns"] == 33_000_000
    q = json.loads((run / "survey_quality.json").read_text())
    assert q["grade"] == "limited"
    assert "IMU_UNAVAILABLE" in q["quality_flags"]
    assert any("event only" in r for r in q["grade_reasons"])
    rows = _rows(_seg_dir(run) / "frame_association.jsonl", FrameAssociation)
    assert all(r.gyro_samples == 0 for r in rows)


@needs_ffmpeg
def test_clock_drift_in_clock_model(tmp_path):
    pkg = generate(tmp_path / "p", seed=9, duration_s=60, gnss_clock_drift_ppm=200)
    run = process_survey(pkg, tmp_path / "runs")
    c = json.loads((run / "clock_model.json").read_text())
    assert c["status"] == "estimated" and c["drift_ppm"] == pytest.approx(200, abs=40)


def test_invalid_package_not_processed(tmp_path):
    with pytest.raises(ProcessingError, match="FILE_HASH_MISMATCH"):
        process_survey(FIX / "invalid" / "packages" / "hash_mismatch", tmp_path / "runs")
    assert not any(p for p in (tmp_path / "runs").glob("*/*") if p.is_dir())


@needs_ffmpeg
def test_corrupted_video_rejected(tmp_path):
    pkg = generate(tmp_path / "p", seed=5, duration_s=8, with_video=True)
    v = pkg / "video" / "seg_000.mp4"
    v.write_bytes(v.read_bytes()[:400])  # truncate container
    _rehash(pkg)
    with pytest.raises(ProcessingError, match="VIDEO_UNREADABLE"):
        process_survey(pkg, tmp_path / "runs")
    assert import_package(pkg, tmp_path / "data").status == "rejected"
