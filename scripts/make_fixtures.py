#!/usr/bin/env python3
"""Regenerate the committed fixtures deterministically.

    cd processing && uv run python ../scripts/make_fixtures.py [--check]

ALL fixtures are SYNTHETIC. Invalid fixtures are mutations of the valid one, each listed in
fixtures/invalid/cases.json with the error code it must produce. --check regenerates into a temp
directory and fails if any committed byte differs (reproducibility gate used in CI).
"""

from __future__ import annotations

import argparse
import filecmp
import json
import shutil
import sys
import tempfile
from pathlib import Path

from margatlas.contracts.common import derived_id
from margatlas.package.synthetic import generate
from margatlas.package.validate import sha256_file

ROOT = Path(__file__).resolve().parents[1]
RUN = "run_5YNTHET1C00000000000000000"


def _rehash(pkg: Path) -> None:
    m = json.loads((pkg / "manifest.json").read_text())
    for f in m["files"]:
        p = pkg / f["path"]
        if p.is_file():
            f["sha256"], f["size_bytes"] = sha256_file(p), p.stat().st_size
    (pkg / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")


def _edit_manifest(pkg: Path, fn) -> None:
    m = json.loads((pkg / "manifest.json").read_text())
    fn(m)
    (pkg / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")


def _edit_lines(pkg: Path, name: str, fn, rehash: bool = True) -> None:
    p = pkg / name
    lines = p.read_text().splitlines()
    fn(lines)
    p.write_text("\n".join(lines) + "\n")
    if rehash:
        _rehash(pkg)


def _set_cell(lines: list[str], row: int, col: int, value: str) -> None:
    cells = lines[row].split(",")
    cells[col] = value
    lines[row] = ",".join(cells)


def _flip_last_digit(lines: list[str]) -> None:
    """Change one digit of a latitude without changing the file size (pure content tamper)."""
    cells = lines[2].split(",")
    d = cells[2][-1]
    cells[2] = cells[2][:-1] + ("1" if d != "1" else "2")
    lines[2] = ",".join(cells)


def _make_recorded_with_mock(m: dict) -> None:
    m["data_status"] = "recorded"
    m.pop("synthetic")


def package_cases() -> dict[str, tuple[str, str, callable]]:
    """case -> (expected error code, description, mutation)."""
    swap = lambda ls: ls.__setitem__(slice(3, 5), [ls[4], ls[3]])  # noqa: E731
    return {
        "hash_mismatch": (
            "FILE_HASH_MISMATCH",
            "gnss.csv modified after the manifest was written",
            lambda p: _edit_lines(p, "gnss.csv", _flip_last_digit, rehash=False),
        ),
        "gnss_time_backwards": (
            "TIME_NOT_MONOTONIC",
            "two GNSS rows out of order",
            lambda p: _edit_lines(p, "gnss.csv", swap),
        ),
        "gnss_latitude_out_of_range": (
            "ROW_INVALID",
            "lat_deg 100.2 (lon/lat confused or corrupt)",
            lambda p: _edit_lines(p, "gnss.csv", lambda ls: _set_cell(ls, 2, 2, "100.2")),
        ),
        "imu_time_float_seconds": (
            "ROW_INVALID",
            "t_mono_ns written as float seconds",
            lambda p: _edit_lines(p, "imu.csv", lambda ls: _set_cell(ls, 1, 0, "5000.02")),
        ),
        "gyro_degrees_per_second": (
            "ROW_INVALID",
            "gyroscope sample in deg/s instead of rad/s",
            lambda p: _edit_lines(p, "imu.csv", lambda ls: _set_cell(ls, 2, 2, "90.0")),
        ),
        "mount_height_centimetres": (
            "MANIFEST_INVALID",
            "camera_height_m given in cm (110)",
            lambda p: _edit_manifest(p, lambda m: m["mount"].__setitem__("camera_height_m", 110)),
        ),
        "naive_utc_timestamp": (
            "MANIFEST_INVALID",
            "capture.started_utc without timezone",
            lambda p: _edit_manifest(p, lambda m: m["capture"].__setitem__("started_utc", "2026-01-15T04:30:00")),
        ),
        "missing_stream_file": ("FILE_MISSING", "imu.csv listed but absent", lambda p: (p / "imu.csv").unlink()),
        "duplicate_file_entry": (
            "MANIFEST_INVALID",
            "same path listed twice",
            lambda p: _edit_manifest(p, lambda m: m["files"].append(dict(m["files"][0]))),
        ),
        "duplicate_survey_prefix_wrong": (
            "MANIFEST_INVALID",
            "survey_id uses a non-survey prefix",
            lambda p: _edit_manifest(p, lambda m: m.__setitem__("survey_id", m["survey_id"].replace("svy_", "det_"))),
        ),
        "path_traversal": (
            "MANIFEST_INVALID",
            "file path escapes the package with '..'",
            lambda p: _edit_manifest(p, lambda m: m["files"][0].__setitem__("path", "../events.csv")),
        ),
        "synthetic_unlabelled": (
            "MANIFEST_INVALID",
            "data_status synthetic but no synthetic block",
            lambda p: _edit_manifest(p, lambda m: m.pop("synthetic")),
        ),
        "mock_gnss_claimed_recorded": (
            "MOCK_LOCATION_IN_RECORDED",
            "synthetic data relabelled 'recorded' with mock fixes (must be rejected)",
            lambda p: (
                _edit_lines(p, "gnss.csv", lambda ls: _set_cell(ls, 1, 12, "true")),
                _edit_manifest(p, _make_recorded_with_mock),
            ),
        ),
        "no_recording_stop": (
            "RECORDING_WINDOW_INVALID",
            "complete session without recording_stop",
            lambda p: _edit_lines(p, "events.csv", lambda ls: ls.pop()),
        ),
    }


def _pt(lon, lat):
    return {"type": "Point", "coordinates": [lon, lat]}


def record_fixtures(survey_id: str) -> dict[str, list[dict]]:
    created = "2026-01-15T05:00:00Z"
    prov = {
        "data_status": "synthetic",
        "producer_module": "fixtures",
        "producer_version": "0.1.0",
        "algorithm": "hand_written_fixture",
        "algorithm_version": "0.1.0",
        "run_id": RUN,
        "created_utc": created,
    }

    def evd(k):
        return {
            "evidence_id": derived_id("evd", RUN, k),
            "kind": "gnss_window",
            "survey_id": survey_id,
            "path": "gnss.csv",
            "t_mono_start_ns": 5_001_000_000_000,
            "t_mono_end_ns": 5_003_000_000_000,
        }

    m_unc = {"value": 3.0, "unit": "m", "kind": "accuracy_radius", "confidence_level": 0.68, "method": "android_h_acc"}
    flags = ["SYNTHETIC_INPUT"]
    rseg = derived_id("rseg", RUN, 0)
    pose = {
        "contract": "margatlas.PoseEstimate",
        "contract_version": "0.1.0",
        "pose_id": derived_id("pose", RUN, 0),
        "survey_id": survey_id,
        "t_mono_ns": 5_002_000_000_000,
        "position": _pt(80.2001, 13.0001),
        "local_crs_epsg": 32644,
        "easting_m": 413_000.0,
        "northing_m": 1_437_500.0,
        "heading_deg": 45.0,
        "speed_mps": 8.0,
        "horizontal_uncertainty": m_unc,
        "source": "gnss_only",
        "provenance": prov,
        "quality_flags": flags,
        "evidence": [evd("pose")],
    }
    road = {
        "contract": "margatlas.RoadSegment",
        "contract_version": "0.1.0",
        "road_segment_id": rseg,
        "survey_id": survey_id,
        "geometry": {"type": "LineString", "coordinates": [[80.2, 13.0], [80.2005, 13.0005]]},
        "local_crs_epsg": 32644,
        "chainage_start_m": 0.0,
        "chainage_end_m": 76.0,
        "length_m": 76.0,
        "length_uncertainty": {**m_unc, "value": 1.5, "kind": "std_dev", "method": "synthetic"},
        "provenance": prov,
        "quality_flags": flags,
        "evidence": [evd("road")],
    }
    width = {
        "contract": "margatlas.WidthSample",
        "contract_version": "0.1.0",
        "width_sample_id": derived_id("wid", RUN, 0),
        "survey_id": survey_id,
        "road_segment_id": rseg,
        "chainage_m": 10.0,
        "t_mono_ns": 5_002_000_000_000,
        "position": _pt(80.20007, 13.00007),
        "width_m": None,
        "width_unavailable_reason": "no calibrated mount",
        "method": "monocular_ground_plane",
        "provenance": prov,
        "quality_flags": flags + ["MOUNT_UNCALIBRATED"],
        "evidence": [evd("width")],
    }
    review = {
        "contract": "margatlas.ReviewEvent",
        "contract_version": "0.1.0",
        "review_event_id": derived_id("rev", RUN, 0),
        "target_id": rseg,
        "target_contract": "margatlas.RoadSegment",
        "reviewer_id": "ENG-SYNTH-01",
        "reviewer_role": "engineer",
        "action": "comment",
        "previous_status": "unreviewed",
        "new_status": "unreviewed",
        "comment": "synthetic fixture comment",
        "reviewed_utc": created,
    }
    valid = [pose, road, width, review]

    def mutate(rec: dict, path: list, value) -> dict:
        r = json.loads(json.dumps(rec))
        tgt = r
        for k in path[:-1]:
            tgt = tgt[k]
        if value is _DELETE:
            del tgt[path[-1]]
        else:
            tgt[path[-1]] = value
        return r

    return {
        "valid_records": valid,
        "invalid_duplicate_id": [pose, mutate(pose, ["t_mono_ns"], 5_002_100_000_000)],
        "invalid_missing_evidence": [mutate(road, ["evidence"], [])],
        "invalid_uncertainty_wrong_unit": [mutate(pose, ["horizontal_uncertainty", "unit"], "deg")],
        "invalid_latlon_order": [mutate(pose, ["position", "coordinates"], [13.0001, 95.2001])],
        "invalid_naive_review_time": [mutate(review, ["reviewed_utc"], "2026-01-15T05:00:00")],
        "invalid_width_without_reason": [mutate(width, ["width_unavailable_reason"], _DELETE)],
        "invalid_evidence_time_reversed": [mutate(pose, ["evidence", 0, "t_mono_end_ns"], 5_000_000_000_000)],
    }


_DELETE = object()


def build(out: Path) -> None:
    valid = generate(out / "synthetic" / "valid_minimal", seed=11, duration_s=8.0, imu_hz=50.0)
    survey_id = json.loads((valid / "manifest.json").read_text())["survey_id"]
    inv = out / "invalid"
    cases = {}
    for name, (code, desc, fn) in package_cases().items():
        dst = inv / "packages" / name
        shutil.copytree(valid, dst)
        fn(dst)
        cases[name] = {"expected_error_code": code, "description": desc}
    (inv / "cases.json").write_text(json.dumps(cases, indent=2, sort_keys=True) + "\n")
    recs = out / "records"
    recs.mkdir(parents=True)
    for name, rows in record_fixtures(survey_id).items():
        (recs / f"{name}.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def _same_tree(a: Path, b: Path) -> list[str]:
    diffs = []
    cmp = filecmp.dircmp(a, b)
    diffs += [f"only in one: {x}" for x in cmp.left_only + cmp.right_only]
    _, mismatch, errors = filecmp.cmpfiles(a, b, cmp.common_files, shallow=False)
    diffs += [str(a / x) for x in mismatch + errors]
    for d in cmp.common_dirs:
        diffs += _same_tree(a / d, b / d)
    return diffs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    target = ROOT / "fixtures"
    generated = ("synthetic", "invalid", "records")
    if a.check:
        with tempfile.TemporaryDirectory() as td:
            build(Path(td))
            diffs = [d for g in generated for d in _same_tree(target / g, Path(td) / g)]
        if diffs:
            print("fixtures differ from regeneration:\n  " + "\n  ".join(diffs))
            return 1
        print("fixtures reproduce byte-for-byte")
        return 0
    for g in generated:
        shutil.rmtree(target / g, ignore_errors=True)
    build(target)
    print(f"fixtures written to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
