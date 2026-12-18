"""M04 tests: geodesy, validation, outliers, stationary drift, smoothing, chainage, segments, map matching, pipeline."""

import csv
import json
import shutil

import numpy as np
import pytest

from margatlas.alignment import simulate as S
from margatlas.alignment.core import AlignParams, ImuInput, align
from margatlas.alignment.geo import GEOD, Projector, geodesic_length, utm_epsg_for
from margatlas.alignment.gnss import RawGnss, imu_stationary_at, validate_samples
from margatlas.alignment.matching import ReferenceError_
from margatlas.alignment.pipeline import AlignmentError, align_survey, verify_alignment
from margatlas.contracts.alignment import AlignedGnssSample, AlignmentSummary
from margatlas.contracts.records import validate_jsonl
from margatlas.ingest.importer import tree_sha256
from margatlas.ingest.pipeline import ProcessParams, process_survey
from margatlas.package.synthetic import generate

NS = 1_000_000_000
P = Projector(32644)
E0, N0 = 410_000.0, 1_437_000.0
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")


def raw_from_sim(s, mock_idx=(), bad_acc_idx=()):
    lon, lat = P.to_wgs84(s.e + E0, s.n + N0)
    n = len(s.t_ns)
    h = s.h_acc.copy()
    h[list(bad_acc_idx)] = 80.0
    m = np.zeros(n, bool)
    m[list(mock_idx)] = True
    return RawGnss(
        s.t_ns,
        np.arange(n, dtype=np.int64) * 1000 + 1_768_000_000_000,
        lat,
        lon,
        h,
        s.speed,
        np.full(n, 0.3),
        s.bearing,
        np.full(n, 3.0),
        m,
    )


def run_sim(path, prm=AlignParams(), **kw):
    s = S.simulate(path, **kw)
    return s, align(raw_from_sim(s), None, prm, epsg=32644)


def rel_err(r, s, key="smoothed_geodesic_m"):
    return r.lengths[key] / s.true_length_m - 1


# ------------------------------------------------------------------ geodesy (known reference distances)


def test_geodesic_reference_distances():
    assert GEOD.inv(0, 0, 0, 1)[2] == pytest.approx(110_574.3886, abs=1e-3)  # WGS84 meridian arc 0..1 deg
    assert GEOD.inv(0, 0, 1, 0)[2] == pytest.approx(111_319.4908, abs=1e-3)  # equatorial 1 deg = a * pi / 180
    assert geodesic_length(np.array([80.0, 80.0, 80.0]), np.array([13.0, 13.5, 14.0])) == pytest.approx(
        GEOD.inv(80, 13, 80, 14)[2], rel=1e-9
    )


def test_utm_zone_and_round_trip():
    assert utm_epsg_for(80.27, 13.08) == 32644
    assert utm_epsg_for(-43.2, -22.9) == 32723
    lon, lat = P.to_wgs84(*P.to_local(np.array([80.2]), np.array([13.0])))
    assert abs(lon[0] - 80.2) < 1e-9 and abs(lat[0] - 13.0) < 1e-9


# ------------------------------------------------------------------ validation and outliers


def test_sample_validation_reasons():
    s = S.simulate(S.straight(300), seed=1)
    g = raw_from_sim(s, mock_idx=(3,), bad_acc_idx=(5,))
    g.t[8] = g.t[7]  # duplicate timestamp
    g.h_acc[10] = np.nan
    st = validate_samples(g, 25.0, (int(g.t[0]), int(g.t[-6])))  # last fix 5 s after window end (> 2 s tolerance)
    assert st[3] == "rejected:mock" and st[5] == "rejected:low_accuracy" and st[8] == "rejected:duplicate_time"
    assert st[10] == "rejected:no_accuracy" and st[-1] == "rejected:outside_recording"


def test_outliers_rejected_and_length_protected():
    s, r = run_sim(S.straight(1000), outliers=6, outlier_m=80, seed=5)
    rejected = int(np.sum((r.status == "rejected:spike") | (r.status == "rejected:gate")))
    assert rejected >= 6
    assert r.lengths["raw_valid_fixes_geodesic_m"] > 1.5 * s.true_length_m  # raw is badly inflated
    assert abs(rel_err(r, s)) < 0.015


def test_too_few_fixes():
    s = S.simulate(S.straight(5), seed=1)
    g = raw_from_sim(s)
    g.mock[:] = True
    with pytest.raises(ValueError, match="fewer than 2 valid"):
        align(g, None, AlignParams(), epsg=32644)


# ------------------------------------------------------------------ stationary drift


def test_stationary_drift_collapsed():
    n = 300
    rng = np.random.default_rng(3)
    e = np.cumsum(rng.normal(0, 0.3, n)) + rng.normal(0, 1.5, n)  # wandering drift
    nn = np.cumsum(rng.normal(0, 0.3, n)) + rng.normal(0, 1.5, n)
    lon, lat = P.to_wgs84(e + E0, nn + N0)
    g = RawGnss(
        (np.arange(n) * NS).astype(np.int64),
        np.arange(n, dtype=np.int64),
        lat,
        lon,
        np.full(n, 4.0),
        np.zeros(n),
        np.full(n, 0.2),
        np.full(n, np.nan),
        np.full(n, np.nan),
        np.zeros(n, bool),
    )
    r = align(g, None, AlignParams(), epsg=32644)
    assert r.lengths["raw_valid_fixes_geodesic_m"] > 300  # drift accumulates hundreds of metres of fake length
    assert r.lengths["smoothed_geodesic_m"] < 2.0
    assert len(r.stops) == 1 and r.stops[0]["raw_drift_radius_m"] > 1 and not r.stops[0]["imu_confirmed"]


def test_stop_and_go_length_and_imu_stationarity():
    s, r = run_sim(S.straight(800), stop_start_s=60, stop_end_s=60, stops_mid=((400, 90),), seed=4)
    assert len(r.stops) == 3 and not r.path.gaps
    assert r.lengths["raw_valid_fixes_geodesic_m"] > 1.2 * s.true_length_m
    assert abs(rel_err(r, s)) < 0.015
    t = np.arange(0, 10 * NS, 10_000_000, dtype=np.int64)
    still = imu_stationary_at(np.array([5 * NS]), t, np.full(len(t), 9.81), t, np.full(len(t), 0.01))
    moving = imu_stationary_at(
        np.array([5 * NS]), t, 9.81 + np.tile([1.0, -1.0], len(t) // 2), t, np.full(len(t), 0.01)
    )
    none = imu_stationary_at(
        np.array([5 * NS]), np.array([], np.int64), np.array([]), np.array([], np.int64), np.array([])
    )
    assert (still[0], moving[0], none[0]) == (1, 0, -1)


def test_imu_vetoes_false_gnss_stationarity():
    s = S.simulate(S.straight(500), seed=6)
    g = raw_from_sim(s)
    g.speed[:] = 0.0  # GNSS (wrongly) reports zero speed, but the IMU shows vibration (moving)
    t = np.arange(g.t[0] - NS, g.t[-1] + NS, 10_000_000, dtype=np.int64)
    rng = np.random.default_rng(0)
    imu = ImuInput(t, 9.81 + rng.normal(0, 0.8, len(t)), t, np.abs(rng.normal(0.2, 0.05, len(t))))
    r = align(g, imu, AlignParams(), epsg=32644)
    assert not r.stops and r.imu_used


# ------------------------------------------------------------------ smoothing, curves, heading


def test_noisy_straight_known_length():
    s, r = run_sim(S.straight(1000), seed=1)
    assert abs(rel_err(r, s)) < 0.01
    assert abs(rel_err(r, s)) < abs(rel_err(r, s, "raw_valid_fixes_geodesic_m"))
    h = r.heading[~np.isnan(r.heading)]
    assert np.median(h) == pytest.approx(30.0, abs=1.0)  # true azimuth (grid 30 deg minus small convergence)


def test_curved_roads():
    s, r = run_sim(S.arc(200, 120), seed=2)
    assert abs(rel_err(r, s)) < 0.02
    s2, r2 = run_sim(S.s_curve(60, 90), speed_mps=8, seed=3)
    assert abs(rel_err(r2, s2)) < 0.03  # tight 60 m radius at 1 Hz: larger shape error, measured not hidden


def test_missing_gps_gap_and_chainage():
    s, r = run_sim(S.straight(2000), dropouts=((60, 90),), seed=6)
    assert len(r.path.gaps) == 1 and r.path.gaps[0]["duration_s"] > 10
    assert np.all(np.diff(r.path.chainage) >= 0)
    assert r.lengths["smoothed_geodesic_m"] == pytest.approx(
        r.lengths["smoothed_parts_geodesic_m"] + r.lengths["gap_chords_m"], abs=0.01
    )  # chords stored to 0.01 m
    assert any(seg.after_gap for seg in r.segments)
    lens = [seg.length_geodesic_m for seg in r.segments]
    assert max(lens) == pytest.approx(100.0, abs=0.6)
    assert sum(lens) == pytest.approx(r.lengths["smoothed_parts_geodesic_m"], rel=0.002)


def test_short_gap_bridged_by_smoother():
    s, r = run_sim(S.straight(1000), dropouts=((40, 46),), seed=8)
    assert not r.path.gaps and abs(rel_err(r, s)) < 0.01


# ------------------------------------------------------------------ pipeline + map matching


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory):
    root = tmp_path_factory.mktemp("m04")
    pkg = generate(
        root / "pkg", seed=21, duration_s=90, cruise_mps=10, with_video=True, video_fps=10, gnss_dropout_s=(40, 55)
    )
    before = tree_sha256(pkg)
    ing = process_survey(pkg, root / "runs", ProcessParams(save_frames=False))
    out = align_survey(pkg, root / "runs")
    return pkg, ing, out, before, root


@needs_ffmpeg
def test_pipeline_outputs_validate(surveyed):
    pkg, ing, out, before, _ = surveyed
    assert tree_sha256(pkg) == before
    s = AlignmentSummary.model_validate_json((out / "alignment_summary.json").read_text())
    assert s.geometry_kind == "travelled_path" and s.ingest_run_id == ing.name and s.data_status == "synthetic"
    rows = list(csv.DictReader(open(out / "aligned_gnss.csv")))
    for r in rows[:50]:
        AlignedGnssSample.model_validate({k: (None if v == "" else v) for k, v in r.items()})
    rep = validate_jsonl(out / "road_segments.jsonl")
    assert rep.valid, rep.issues
    segs = [json.loads(line) for line in (out / "road_segments.jsonl").read_text().splitlines()]
    assert all(x["geometry_kind"] == "travelled_path" for x in segs)
    gap = [x for x in segs if x["length_m"] is None]
    assert len(gap) == 1 and "GNSS gap" in gap[0]["length_unavailable_reason"]
    assert all("SYNTHETIC_INPUT" in x["quality_flags"] for x in segs)
    gj = json.loads((out / "segments.geojson").read_text())
    lon, lat = gj["features"][0]["geometry"]["coordinates"][0]
    assert 79 < lon < 81 and 12 < lat < 14  # [lon, lat] order
    assert s.lengths_m["raw_valid_fixes_geodesic_m"] > s.lengths_m["smoothed_parts_geodesic_m"]


@needs_ffmpeg
def test_pipeline_reproducible_and_guarded(surveyed, tmp_path):
    pkg, ing, out, _, root = surveyed
    ok, diffs = verify_alignment(out, pkg)
    assert ok, diffs
    with pytest.raises(FileExistsError):
        align_survey(pkg, root / "runs")
    with pytest.raises(AlignmentError, match="no M03 ingest run"):
        align_survey(pkg, tmp_path / "empty_runs")
    other = generate(tmp_path / "other", seed=22, duration_s=20)
    with pytest.raises(AlignmentError, match="different package"):
        align_survey(other, tmp_path / "r", ingest_run=ing)


@needs_ffmpeg
def test_reference_matching(surveyed, tmp_path):
    pkg, ing, out, _, _ = surveyed
    rows = [r for r in csv.DictReader(open(out / "aligned_gnss.csv")) if r["path_vertex"] == "true"]
    coords = [[float(r["smoothed_lon_deg"]), float(r["smoothed_lat_deg"])] for r in rows]
    ref = tmp_path / "ref.geojson"
    ref.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
                "features": [
                    {"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": coords}}
                ],
            }
        )
    )
    meta = tmp_path / "meta.json"
    meta.write_text(
        json.dumps(
            {
                "source": "SYNTHETIC test reference",
                "licence": "test-only",
                "authorised": True,
                "verified": False,
                "date": "2026-12-18",
            }
        )
    )
    o = align_survey(pkg, tmp_path / "runs", ingest_run=ing, reference=ref, reference_meta=meta)
    m = json.loads((o / "alignment_summary.json").read_text())["reference_match"]
    assert m["status"] == "matched_unverified_reference" and m["matched_fraction"] > 0.95
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"source": "x", "licence": "y", "authorised": False, "verified": False, "date": "z"}))
    with pytest.raises(ReferenceError_, match="authorised"):
        align_survey(pkg, tmp_path / "runs2", ingest_run=ing, reference=ref, reference_meta=bad)
    far = tmp_path / "far.geojson"
    far.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "LineString", "coordinates": [[c[0] + 0.01, c[1]] for c in coords]},
                    }
                ],
            }
        )
    )
    o2 = align_survey(pkg, tmp_path / "runs3", ingest_run=ing, reference=far, reference_meta=meta)
    assert json.loads((o2 / "alignment_summary.json").read_text())["reference_match"]["status"] == "not_matched"
