"""M18 evaluation framework: known-answer metric tests, invalid inputs, target comparison rules (no target is
'met' without field evidence), a quick reproducible run of two suites, and the offline / performance measurement."""

from __future__ import annotations

import json
import math
import shutil

import numpy as np
import pytest

from margatlas.evaluation.framework import Metric, Run, report_markdown, write
from margatlas.evaluation.metrics import (
    coverage,
    detection_metrics,
    duplicate_and_merge_rates,
    error_summary,
    geodesic_errors,
    length_pct_error,
    mae_rmse,
    precision_recall_f1,
    segmentation_iou,
    uncertainty_calibration,
)


def test_precision_recall_f1_known_answers_and_invalid():
    r = precision_recall_f1(8, 2, 4)
    assert (
        r["precision"] == 0.8
        and r["recall"] == pytest.approx(2 / 3)
        and r["f1"] == pytest.approx(2 * 0.8 * (2 / 3) / (0.8 + 2 / 3))
    )
    assert precision_recall_f1(0, 0, 0)["precision"] is None
    assert precision_recall_f1(0, 5, 5)["f1"] == 0.0
    with pytest.raises(ValueError):
        precision_recall_f1(-1, 0, 0)


def test_detection_metrics_perfect_and_partial():
    gt = [
        [{"label": "D40", "x0": 0, "y0": 0, "x1": 10, "y1": 10}],
        [{"label": "D40", "x0": 20, "y0": 20, "x1": 30, "y1": 30}],
    ]
    perfect = [[dict(gt[0][0], score=0.9)], [dict(gt[1][0], score=0.8)]]
    r = detection_metrics(perfect, gt, ["D40"], {"D40": 0.5})
    assert r["per_class"]["D40"]["ap50"] == pytest.approx(1.0) and r["per_class"]["D40"]["recall"] == 1.0
    half = [[dict(gt[0][0], score=0.9)], [{"label": "D40", "x0": 50, "y0": 50, "x1": 60, "y1": 60, "score": 0.95}]]
    r2 = detection_metrics(half, gt, ["D40"], {"D40": 0.5})
    assert r2["per_class"]["D40"]["precision"] == 0.5 and r2["per_class"]["D40"]["recall"] == 0.5
    with pytest.raises(ValueError):
        detection_metrics(half, gt[:1], ["D40"])


def test_segmentation_iou():
    gt = np.zeros((4, 4), int)
    gt[:2] = 1
    pred = np.zeros((4, 4), int)
    pred[:1] = 1
    r = segmentation_iou(pred, gt, [0, 1, 2])
    assert r["per_class"][1] == 0.5 and r["per_class"][0] == pytest.approx(8 / 12) and r["per_class"][2] is None
    assert r["mean_iou"] == pytest.approx((0.5 + 8 / 12) / 2)
    with pytest.raises(ValueError):
        segmentation_iou(pred, gt[:3], [1])


def test_geometry_metrics():
    r = mae_rmse([5.1, 4.8, 6.0], [5.0, 5.0, 5.0])
    assert r["mae"] == pytest.approx(0.4333, abs=1e-4) and r["rmse"] == pytest.approx(math.sqrt((0.01 + 0.04 + 1) / 3))
    assert mae_rmse([], [])["mae"] is None
    assert coverage(3, 4) == 0.75 and coverage(0, 0) is None
    assert length_pct_error(1020, 1000) == pytest.approx(2.0)
    for bad in (lambda: coverage(5, 4), lambda: length_pct_error(1, 0), lambda: mae_rmse([1], [1, 2])):
        with pytest.raises(ValueError):
            bad()


def test_geolocation_metrics_and_calibration():
    from pyproj import Geod

    g = Geod(ellps="WGS84")
    lon, lat, _ = g.fwd(80.2, 13.0, 90, 10.0)
    e = geodesic_errors([(lon, lat)], [(80.2, 13.0)])
    assert e[0] == pytest.approx(10.0, abs=1e-6)
    with pytest.raises(ValueError):
        geodesic_errors([(13.0, 95.0)], [(13.0, 80.0)])  # latitude out of range: swapped order is caught
    s = error_summary(np.arange(1, 101))
    assert s["median_m"] == 50.5 and s["p95_m"] == pytest.approx(95.05)
    rng = np.random.default_rng(0)
    sig = np.full(20000, 2.0)
    err = np.hypot(rng.normal(0, 2, 20000), rng.normal(0, 2, 20000))  # perfectly calibrated
    c = uncertainty_calibration(err, sig)
    assert c["coverage_1sigma"] == pytest.approx(0.3935, abs=0.01) and c["coverage_95"] == pytest.approx(0.95, abs=0.01)
    over = uncertainty_calibration(err * 2, sig)  # errors twice the claimed sigma: overconfident
    assert over["ratio_95"] < 0.7
    with pytest.raises(ValueError):
        uncertainty_calibration([1.0], [0.0])
    d = duplicate_and_merge_rates(100, 5, 98, 2)
    assert d["duplicate_rate"] == 0.05 and d["incorrect_merge_rate"] == pytest.approx(2 / 98)


def test_targets_are_met_only_with_field_evidence(tmp_path):
    run = Run(out=tmp_path, quick=True)
    run.add(
        Metric("s", "a", 0.1, "m", "synthetic_simulation", target_key="width_mae_m"),
        Metric("s", "b", 0.1, "m", "field", target_key="width_mae_m"),
        Metric("s", "c", 0.5, "m", "field", target_key="width_mae_m"),
        Metric("s", "d", 0.58, None, "public_dataset", target_key="defect_precision"),
    )
    run.missing("s", "e", "no pilot", "geolocation_median_m")
    cmp = [m.target_comparison for m in run.metrics]
    assert cmp == [
        "met_on_synthetic_simulation_only",
        "met",
        "not_met",
        "not_met_on_public_dataset",
        "not_evaluable_missing_evidence",
    ]
    res = write(run)
    rep = (tmp_path / "REPORT.md").read_text()
    assert "Missing evidence" in rep and "no pilot" in rep and "accident" in rep
    assert json.loads((tmp_path / "results.json").read_text())["environment"]["gpu_used"] is False
    assert "| width_mae_m <= 0.3 | 0.1 | field" in report_markdown(res)


def test_quick_run_is_reproducible_and_labelled(tmp_path):
    from margatlas.evaluation.suites import run_all

    a = run_all(tmp_path / "a", quick=True, only=["geolocation", "ablations"])
    b = run_all(tmp_path / "b", quick=True, only=["geolocation", "ablations"])
    assert not a["failures"]
    va = [(m["name"], m["scenario"], m["value"]) for m in a["metrics"]]
    vb = [(m["name"], m["scenario"], m["value"]) for m in b["metrics"]]
    assert va == vb  # deterministic seeds: identical results
    assert {m["evidence"] for m in a["metrics"] if m["status"] == "measured"} == {"synthetic_simulation"}
    assert any(m["name"].startswith("5. phone geotag") for m in a["metrics"])
    assert any(m["status"] == "missing_evidence" for m in a["metrics"])
    assert all(c["returncode"] == 0 for c in a["commands"])


def test_field_suite_reports_missing_evidence_without_config(tmp_path):
    from margatlas.evaluation.suites import run_all

    r = run_all(tmp_path / "f", quick=True, only=["field"])
    (m,) = r["metrics"]
    assert m["status"] == "missing_evidence" and "PILOT_PROTOCOL" in m["note"]


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="ffprobe required by ingest")
def test_pipeline_runs_offline_and_reports_resources(tmp_path):
    from margatlas.evaluation.perf import measure
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=5, duration_s=40)
    r = measure(pkg, tmp_path / "runs", {"device_cal": None, "mount_cal": None, "damage_model_dir": None}, tmp_path)
    assert r["ok"], r["error"]
    assert r["network_attempts"] == []  # no outbound connection was attempted while the network was blocked
    assert r["km"] > 0.1 and r["seconds_per_km"] > 0 and r["peak_rss_mib"] > 10
    assert r["package_mib_per_km"] > 0 and r["derived_mib_per_km"] > 0


def test_offline_guard_actually_blocks_network(tmp_path):
    import os
    import subprocess
    import sys

    from margatlas.evaluation.perf import GUARD

    (tmp_path / "sitecustomize.py").write_text(GUARD)
    env = dict(os.environ, PYTHONPATH=str(tmp_path), MARGATLAS_NET_LOG=str(tmp_path / "log"))
    code = "import socket\ntry:\n    socket.create_connection(('192.0.2.1', 80), timeout=1)\n    print('connected')\nexcept OSError as e:\n    print('blocked', e)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env).stdout
    assert out.startswith("blocked") and (tmp_path / "log").read_text().strip() == "192.0.2.1"
