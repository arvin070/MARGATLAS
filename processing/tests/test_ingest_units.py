"""M03 unit tests: timing synchronisation, clock drift, sensor association, gap handling."""

import numpy as np
import pytest

from margatlas.ingest.align import (
    AlignConfig,
    GnssArrays,
    ImuArrays,
    associate_gnss,
    gaps,
    imu_window_stats,
    resample_uniform,
)
from margatlas.ingest.timing import estimate_gnss_clock, estimate_video_sync

NS = 1_000_000_000
FPS = 30
IV = NS / FPS


def _scenario(seed=1, n=1500, drift_ppm=0.0, cam_drops=30, jitter_ns=200_000):
    rng = np.random.default_rng(seed)
    full = (50 * NS + np.arange(n + 200) * IV * (1 + drift_ppm * 1e-6) + rng.normal(0, jitter_ns, n + 200)).astype(
        np.int64
    )
    anchors = full[np.sort(rng.choice(len(full), len(full) - cam_drops, replace=False))]
    enc = np.sort(rng.choice(np.arange(3, len(anchors)), n, replace=False))
    t0 = int(anchors[enc[0]])
    pts = np.round((anchors[enc] - t0) / (1 + drift_ppm * 1e-6)).astype(np.int64)
    return pts, anchors, t0


def test_sync_verified_recovers_offset_and_drift():
    pts, anchors, t0 = _scenario(drift_ppm=50.0)
    r = estimate_video_sync(pts, anchors, t0 - 40_000_000, t0 - 40_000_000, 250_000_000, FPS)
    assert r.status == "anchor_verified"
    assert abs(r.t0_ns - t0) < 1_000_000
    assert r.drift_ppm == pytest.approx(50.0, abs=2.0)
    assert r.uncertainty_ns >= 1_000_000  # never claims zero uncertainty
    assert r.matched_frames == len(pts)


def test_sync_regular_stream_is_ambiguous_and_uncertainty_covers_truth():
    pts = (np.arange(600) * IV).astype(np.int64)
    anchors = (10 * NS + np.arange(700) * IV).astype(np.int64)
    true_t0 = int(anchors[3])  # encoder actually started 3 frames after the prior
    r = estimate_video_sync(pts, anchors, int(anchors[0]), int(anchors[0]), 250_000_000, FPS)
    assert r.status == "anchor_ambiguous"
    assert r.indistinguishable_offsets > 1
    assert abs(r.t0_ns - true_t0) <= r.uncertainty_ns
    assert any("fit equally well" in n for n in r.notes)


def test_sync_without_anchors_uses_manifest_with_its_uncertainty():
    pts = (np.arange(100) * IV).astype(np.int64)
    r = estimate_video_sync(pts, None, 5 * NS, 5 * NS + 10, 250_000_000, FPS)
    assert (r.status, r.t0_ns, r.uncertainty_ns) == ("event_only", 5 * NS + 10, 250_000_000)


def test_sync_with_nothing_is_unknown():
    r = estimate_video_sync((np.arange(100) * IV).astype(np.int64), None, None, None, None, FPS)
    assert r.status == "unknown" and r.t0_ns is None and r.frame_times(np.array([0])) is None


def test_sync_anchors_outside_window_fall_back():
    pts = (np.arange(100) * IV).astype(np.int64)
    anchors = (500 * NS + np.arange(200) * IV).astype(np.int64)  # mismatched clock: far away
    r = estimate_video_sync(pts, anchors, 5 * NS, 5 * NS, 250_000_000, FPS)
    assert r.status == "event_only"
    assert any("no camera anchors within the search window" in n for n in r.notes)


def test_gnss_clock_drift_recovered():
    t = (np.arange(600) * NS + 1000 * NS).astype(np.int64)
    utc = (1_768_000_000_000 + np.round((t - t[0]) / 1e6 * (1 + 100e-6))).astype(np.int64)
    c = estimate_gnss_clock(t, utc)
    assert c.status == "estimated"
    assert c.drift_ppm == pytest.approx(100.0, abs=5.0)


def test_gnss_clock_insufficient():
    assert estimate_gnss_clock(np.arange(5, dtype=np.int64), np.arange(5, dtype=np.int64)).status == "insufficient_data"


def _gnss(t_s, lat, lon, hacc=3.0, speed=10.0, good=None):
    n = len(t_s)
    return GnssArrays(
        (np.asarray(t_s) * NS).astype(np.int64),
        np.asarray(lat, float),
        np.asarray(lon, float),
        np.full(n, hacc, float),
        np.full(n, speed, float),
        np.ones(n, bool) if good is None else np.asarray(good, bool),
    )


def test_interpolation_midpoint_and_uncertainty_grows_with_time_uncertainty():
    g = _gnss([0, 1, 2], [13.0, 13.0001, 13.0002], [80.0, 80.0, 80.0])
    t = np.array([int(0.5 * NS)])
    a = associate_gnss(t, np.array([0]), g, AlignConfig())
    b = associate_gnss(t, np.array([200_000_000]), g, AlignConfig())
    assert a["status"][0] == 1
    assert a["lat"][0] == pytest.approx(13.00005)
    assert b["unc"][0] == pytest.approx(a["unc"][0] + 10.0 * 0.2)  # speed x time uncertainty


def test_long_gap_not_interpolated():
    g = _gnss([0, 10], [13.0, 13.001], [80.0, 80.0])
    r = associate_gnss(np.array([5 * NS, int(0.3 * NS)]), np.array([0, 0]), g, AlignConfig())
    assert r["status"][0] == 0 and np.isnan(r["lat"][0])
    assert "gap" in r["reason"][0]
    assert r["status"][1] == 2  # nearest fix within 0.5 s


def test_outside_coverage_and_bad_fixes_excluded():
    g = _gnss([0, 1, 2], [13.0, 13.0001, 13.0002], [80, 80, 80], good=[True, False, True])
    r = associate_gnss(np.array([int(0.5 * NS), 10 * NS]), np.array([0, 0]), g, AlignConfig(max_gnss_gap_s=2.5))
    assert r["status"][0] == 1 and r["gap"][0] == pytest.approx(2.0)  # bracket skips the bad fix
    assert r["reason"][1] == "frame outside GNSS coverage"
    none = associate_gnss(np.array([0]), np.array([0]), _gnss([0], [13], [80], good=[False]), AlignConfig())
    assert none["status"][0] == 0 and none["reason"][0] == "no good GNSS fixes"


def test_resample_interpolates_only_short_gaps():
    t = np.array([0, 10, 20, 30, 200, 210], dtype=np.int64) * 1_000_000
    v = np.arange(6, dtype=float).reshape(-1, 1).repeat(3, axis=1)
    grid, out, flag = resample_uniform(t, v, 100.0, 0.05)
    assert out[1, 0] == pytest.approx(1.0)
    long = (grid > 30_000_000) & (grid < 200_000_000)
    assert np.all(np.isnan(out[long, 0])) and np.all(flag[long] == 1)


def test_imu_window_counts_and_gap_listing():
    t = (np.arange(100) * 10_000_000).astype(np.int64)
    imu = ImuArrays(t, np.tile([0, 0, 9.81], (100, 1)), np.array([], dtype=np.int64), np.empty((0, 3)))
    s = imu_window_stats(np.array([500_000_000]), np.array([50_000_000]), imu, AlignConfig())
    assert s["acc_n"][0] == 11 and s["acc_mean"][0] == pytest.approx(9.81) and s["gyr_n"][0] == 0
    assert gaps(np.array([0, NS, 5 * NS]), 2.0) == [(NS, 5 * NS, 4.0)]
