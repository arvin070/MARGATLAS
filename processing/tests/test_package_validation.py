"""Survey package validator against committed fixtures and freshly generated packages."""

import json
import shutil

import pytest

from margatlas.contracts.records import validate_jsonl
from margatlas.package.synthetic import generate
from margatlas.package.validate import ValidationConfig, validate_package


def test_valid_fixture_passes(fixtures_dir):
    rep = validate_package(fixtures_dir / "synthetic" / "valid_minimal")
    assert rep.valid, [i for i in rep.issues if i.severity != "info"]
    assert rep.data_status == "synthetic"
    assert "SYNTHETIC_DATA" in rep.codes("info")
    assert not rep.codes("warning")
    assert rep.stats["imu"]["gyroscope"]["measured_rate_hz"] == pytest.approx(50, rel=0.01)


def _cases(fixtures_dir):
    return json.loads((fixtures_dir / "invalid" / "cases.json").read_text())


@pytest.mark.parametrize(
    "case",
    sorted(
        json.loads(
            (__import__("pathlib").Path(__file__).resolve().parents[2] / "fixtures/invalid/cases.json").read_text()
        )
    ),
)
def test_invalid_fixture_fails_with_expected_code(fixtures_dir, case):
    expected = _cases(fixtures_dir)[case]["expected_error_code"]
    rep = validate_package(fixtures_dir / "invalid" / "packages" / case, ValidationConfig(probe_video=False))
    assert not rep.valid
    assert expected in rep.codes("error"), rep.issues
    err = next(i for i in rep.issues if i.code == expected)
    assert err.message  # useful, non-empty message
    if err.code in ("ROW_INVALID", "TIME_NOT_MONOTONIC"):
        assert err.file and err.row  # points at file and line


def test_valid_records_fixture(fixtures_dir):
    rep = validate_jsonl(fixtures_dir / "records" / "valid_records.jsonl")
    assert rep.valid, rep.issues
    assert rep.records == 4


@pytest.mark.parametrize(
    "name,code,needle",
    [
        ("invalid_duplicate_id", "DUPLICATE_ID", "already defined"),
        ("invalid_missing_evidence", "RECORD_INVALID", "evidence"),
        ("invalid_uncertainty_wrong_unit", "RECORD_INVALID", "does not match quantity unit"),
        ("invalid_latlon_order", "RECORD_INVALID", "coordinates.1"),
        ("invalid_naive_review_time", "RECORD_INVALID", "timezone-aware"),
        ("invalid_width_without_reason", "RECORD_INVALID", "unavailable_reason"),
        ("invalid_evidence_time_reversed", "RECORD_INVALID", "before"),
    ],
)
def test_invalid_record_fixtures(fixtures_dir, name, code, needle):
    rep = validate_jsonl(fixtures_dir / "records" / f"{name}.jsonl")
    assert not rep.valid
    assert any(i.code == code and needle in i.message for i in rep.issues), rep.issues


def test_duplicate_ids_across_files(fixtures_dir):
    p = fixtures_dir / "records" / "valid_records.jsonl"
    known = set()
    first = validate_jsonl(p, known)
    assert first.valid
    known |= {
        json.loads(line)[k]
        for line in p.read_text().splitlines()
        for k in ("pose_id", "road_segment_id", "width_sample_id", "review_event_id")
        if k in json.loads(line)
    }
    again = validate_jsonl(p, known)
    assert {i.code for i in again.issues} == {"DUPLICATE_ID"}


def test_validator_does_not_modify_package(fixtures_dir, tmp_path):
    src = fixtures_dir / "synthetic" / "valid_minimal"
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    validate_package(src)
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before


def test_not_a_directory(tmp_path):
    rep = validate_package(tmp_path / "nope")
    assert not rep.valid and "PACKAGE_NOT_DIRECTORY" in rep.codes("error")


def test_manifest_not_json(tmp_path):
    (tmp_path / "manifest.json").write_text("{not json")
    rep = validate_package(tmp_path)
    assert "MANIFEST_NOT_JSON" in rep.codes("error")


def test_undeclared_file_is_warning(fixtures_dir, tmp_path):
    pkg = shutil.copytree(fixtures_dir / "synthetic" / "valid_minimal", tmp_path / "p")
    (pkg / "stray.txt").write_text("x")
    rep = validate_package(pkg)
    assert rep.valid and "UNDECLARED_FILE" in rep.codes("warning")


def test_symlink_escape_rejected(fixtures_dir, tmp_path):
    pkg = shutil.copytree(fixtures_dir / "synthetic" / "valid_minimal", tmp_path / "p")
    outside = tmp_path / "outside.csv"
    shutil.move(pkg / "imu.csv", outside)
    (pkg / "imu.csv").symlink_to(outside)
    rep = validate_package(pkg)
    assert "FILE_PATH_ESCAPES_PACKAGE" in rep.codes("error")


def test_issue_examples_are_capped(fixtures_dir, tmp_path):
    pkg = shutil.copytree(fixtures_dir / "synthetic" / "valid_minimal", tmp_path / "p")
    lines = (pkg / "imu.csv").read_text().splitlines()
    lines = [lines[0]] + [",".join(["bad"] + line.split(",")[1:]) for line in lines[1:]]
    (pkg / "imu.csv").write_text("\n".join(lines) + "\n")
    _rehash(pkg)
    rep = validate_package(pkg, ValidationConfig(max_issue_examples_per_code=5))
    assert sum(1 for i in rep.issues if i.code == "ROW_INVALID") == 5
    assert rep.suppressed_issue_counts["ROW_INVALID"] == len(lines) - 1 - 5
    assert not rep.valid


def _rehash(pkg):
    from margatlas.package.validate import sha256_file

    m = json.loads((pkg / "manifest.json").read_text())
    for f in m["files"]:
        f["sha256"], f["size_bytes"] = sha256_file(pkg / f["path"]), (pkg / f["path"]).stat().st_size
    (pkg / "manifest.json").write_text(json.dumps(m))


def test_motion_at_start_flagged(tmp_path):
    pkg = generate(tmp_path / "p", seed=3, duration_s=30)
    ev = pkg / "events.csv"
    rows = ev.read_text().splitlines()
    # move recording_start into the cruise phase (~15 s after boot offset)
    cells = rows[2].split(",")
    cells[0] = str(5_000 * 10**9 + 15 * 10**9)
    rows[2] = ",".join(cells)
    ev.write_text("\n".join(rows) + "\n")
    _rehash(pkg)
    rep = validate_package(pkg)
    assert "SAFETY_START_IN_MOTION" in rep.codes("warning")


def test_generator_is_deterministic(tmp_path):
    a = generate(tmp_path / "a", seed=5, duration_s=10)
    b = generate(tmp_path / "b", seed=5, duration_s=10)
    for name in ("gnss.csv", "imu.csv", "events.csv", "manifest.json"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_generator_refuses_nonempty_dir(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "f").write_text("1")
    with pytest.raises(FileExistsError):
        generate(tmp_path / "x")


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg not installed")
def test_package_with_video_and_camera_anchors(tmp_path):
    pkg = generate(tmp_path / "v", seed=2, duration_s=6, with_video=True)
    rep = validate_package(pkg)
    assert rep.valid, rep.issues
    seg = next(iter(rep.stats["video_segments"].values()))
    assert seg["probe"]["width"] == 160
    assert seg["measured_fps_median"] == pytest.approx(10, rel=0.05)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_large_pts_uncertainty_flagged(tmp_path):
    pkg = generate(tmp_path / "v", seed=4, duration_s=6, with_video=True)
    assert "FRAME_TIME_UNCERTAIN" not in validate_package(pkg).codes("warning")  # 33 ms < 2 x 100 ms
    m = json.loads((pkg / "manifest.json").read_text())
    m["video_segments"][0]["pts_mapping"]["uncertainty_ns"] = 250_000_000
    (pkg / "manifest.json").write_text(json.dumps(m))
    assert "FRAME_TIME_UNCERTAIN" in validate_package(pkg).codes("warning")
