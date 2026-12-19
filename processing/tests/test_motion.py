"""M11 tests: gravity removal, orientation changes, missing sensors, stationary vibration, timing errors (jitter,
duplicates, backwards steps, gaps, IMU-GNSS offset), RMS / FFT features, speed normalisation, explainable rules,
contract, SYNTHETIC evaluation bounds, end-to-end survey run and the CNN-GRU readiness gate."""

from __future__ import annotations

import json

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.spatial.transform import Rotation

from margatlas.contracts.common import derived_id
from margatlas.motion.analyse import analyse
from margatlas.motion.features import apply_speed_model, speed_model, windows
from margatlas.motion.rules import RuleParams, classify
from margatlas.motion.signal import clean_timestamps, process_imu
from margatlas.motion.simulate import VibSimConfig, evaluate, simulate

G = 9.80665
NS = 1_000_000_000
RUN = "run_" + "0" * 26


def _static(seconds=30, fs=100, rot=(30, -60, 10), vib=None, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(0, seconds, 1 / fs)
    R = Rotation.from_euler("xyz", rot, degrees=True).inv().as_matrix()
    a_v = np.zeros((len(t), 3))
    a_v[:, 2] = G + (vib(t) if vib else 0.0)
    acc = a_v @ R.T + rng.normal(0, 0.03, (len(t), 3))
    gyr = rng.normal(0, 0.002, (len(t), 3))
    tn = (t * NS).astype(np.int64) + 10**12
    return tn, acc, tn + 1000, gyr, R


def test_gravity_removed_for_any_mount_orientation():
    for rot in [(0, 0, 0), (30, -60, 10), (90, 45, -120)]:
        tn, acc, tg, gyr, R = _static(rot=rot)
        sig = process_imu(tn, acc, tg, gyr)
        ok = sig.valid & np.isfinite(sig.a_z)
        assert np.sqrt(np.mean(sig.a_z[ok] ** 2)) < 0.1
        up_true = R @ np.array([0, 0, 1.0])
        assert np.degrees(np.arccos(np.clip(np.nanmedian(sig.up, axis=0) @ up_true, -1, 1))) < 2.0


def test_vertical_vibration_preserved_and_fft_features():
    tn, acc, tg, gyr, _ = _static(rot=(20, 70, 5), vib=lambda t: 1.0 * np.sin(2 * np.pi * 12 * t))
    sig = process_imu(tn, acc, tg, gyr)
    ok = np.isfinite(sig.a_z_bp)
    assert abs(np.sqrt(np.mean(sig.a_z_bp[ok][300:-300] ** 2)) - 1 / np.sqrt(2)) < 0.05
    w = windows(sig, lambda t: 10.0)
    mid = w[len(w) // 2]
    assert abs(mid["dominant_hz"] - 12) <= 1 and mid["e_8_20hz"] > 0.9 and abs(mid["crest"] - np.sqrt(2)) < 0.15


def test_orientation_change_mid_survey_keeps_vertical_axis():
    a = evaluate(VibSimConfig(seed=3))
    b = evaluate(VibSimConfig(seed=3, orientation_change_deg=25))
    assert b["pothole_like_impact"]["detected_any"] >= a["pothole_like_impact"]["detected_any"] - 1
    assert b["orientation_source"] == "accel_gyro_filter"


def test_missing_sensors():
    d = simulate(VibSimConfig(seed=1, gyro=False))
    an = analyse(d["t_acc"], d["acc"], None, None, d["t_speed"], d["speed"])
    assert an.signals.orientation_source == "accel_lowpass" and an.signals.pitch_rate is None
    assert an.mount["grade"] in ("acceptable", "poor")
    with pytest.raises(ValueError, match="accelerometer"):
        analyse(np.array([], np.int64), np.empty((0, 3)), None, None, None, None)
    d2 = simulate(VibSimConfig(seed=1))
    nos = analyse(d2["t_acc"], d2["acc"], d2["t_gyr"], d2["gyr"], None, None)
    assert nos.events and all(
        e["candidate_type"] in ("isolated_shock_unclassified", "rough_surface_segment") for e in nos.events
    )
    assert nos.speed_model is None


def test_stationary_vibration_is_not_a_road_event():
    tn, acc, tg, gyr, _ = _static(
        seconds=40, vib=lambda t: 0.3 * np.sin(2 * np.pi * 28 * t) + 6.0 * np.exp(-((t - 20) ** 2) / 0.001)
    )
    ts = (np.arange(0, 41, 1.0) * NS).astype(np.int64) + 10**12
    an = analyse(tn, acc, tg, gyr, ts, np.zeros(len(ts)))  # door slam while parked
    assert not an.events and an.skipped_peaks and "stationary" in an.skipped_peaks[0]["reason"]


def test_timing_errors_cleaned_and_reported():
    t = (np.arange(0, 20, 0.01) * NS).astype(np.int64)
    v = np.tile([0.0, 0.0, G], (len(t), 1))
    t_bad = np.concatenate([t[:500], t[495:500], t[500:900], t[1200:]])  # duplicates, gap of 3 s
    t_bad[700] = t_bad[690]  # backwards step
    v_bad = v[: len(t_bad)]
    tc, vc, rep = clean_timestamps(t_bad, v_bad)
    assert np.all(np.diff(tc) > 0) and rep.duplicates_removed + rep.backwards_removed >= 6 and rep.longest_gap_s > 2.9
    sig = process_imu(t_bad, v_bad)
    gap = (sig.t > t[905]) & (sig.t < t[1195])
    assert gap.any() and not sig.valid[gap].any()  # long gaps are not interpolated


def test_imu_gnss_offset_estimated():
    d = simulate(VibSimConfig(seed=2, imu_clock_offset_s=0.8))
    an = analyse(d["t_acc"], d["acc"], d["t_gyr"], d["gyr"], d["t_speed"], d["speed"])
    est = an.signals.timing["imu_to_gnss_lag_s"]
    assert est is not None and abs(est - (-0.8)) < 0.35


def test_speed_model_and_index():
    win = [{"speed_mps": v, "rms_z": 0.05 * v, "t_mono_ns": i} for i, v in enumerate(np.linspace(3, 15, 60))]
    win.append({"speed_mps": 10.0, "rms_z": 2.0, "t_mono_ns": 999})
    m = speed_model(win)
    assert abs(m["b"] - 1.0) < 0.05
    apply_speed_model(win, m)
    assert abs(win[10]["vib_index"] - 1) < 0.05 and win[-1]["vib_index"] > 3


def test_rules_explainable_and_peak_alone_not_a_pothole():
    p = RuleParams()
    base = dict(
        peak_z_mps2=6.0,
        max_z_mps2=6.0,
        min_z_mps2=-3.0,
        peak_to_sigma=12.0,
        duration_s=0.2,
        speed_mps=11.0,
        dominant_hz=11.0,
        low_band_share=0.1,
        pitch_rate_peak_rads=0.05,
        approach_speed_drop=0.02,
        axle_pair_ratio=0.7,
        axle_delay_s=0.23,
    )
    t, s, e = classify(base, p)
    assert t == "pothole_like_impact" and s["pothole_like_impact"] == 1.0 and all(":" in x for x in e)
    t2, s2, _ = classify(
        base
        | dict(
            dominant_hz=2.0,
            low_band_share=0.6,
            approach_speed_drop=0.5,
            pitch_rate_peak_rads=0.3,
            duration_s=0.6,
            speed_mps=4.5,
        ),
        p,
    )
    assert t2 == "speed_breaker_like"
    lone = base | dict(duration_s=0.5, dominant_hz=None, approach_speed_drop=None, axle_pair_ratio=None)
    t3, s3, e3 = classify(lone, p)
    assert t3 == "isolated_shock_unclassified" and "unclassified" in e3[-1]


def test_motion_event_contract():
    from margatlas.contracts.motion import MotionEvent

    base = dict(
        motion_event_id=derived_id("mev", RUN, 1), survey_id=derived_id("svy", RUN, 1), candidate_type="pothole_like_impact",
        t_start_mono_ns=10, t_peak_mono_ns=20, t_end_mono_ns=30, duration_s=0.2, timing_uncertainty_s=0.15,
        speed_mps=10.0, speed_uncertainty_mps=0.2, vehicle_position=None, features={"peak_z_mps2": 5.0},
        rule_scores={"pothole_like_impact": 0.8}, rule_explanation=["x"], mount_quality="good", quality_indicators={},
        provenance={"data_status": "synthetic", "producer_module": "m", "producer_version": "0", "created_utc": "2026-12-20T00:00:00Z"},
        quality_flags=["SYNTHETIC_INPUT"], evidence=[{"evidence_id": derived_id("evd", RUN, 1), "kind": "imu_window", "survey_id": derived_id("svy", RUN, 1), "path": "imu.csv", "t_mono_start_ns": 0, "t_mono_end_ns": 40}],
    )  # fmt: skip
    ev = MotionEvent(**base)
    assert ev.status == "candidate_unverified" and ev.vibration_index_note == "smartphone_vibration_not_iri"
    for bad in (
        {"t_peak_mono_ns": 40},
        {"rule_scores": {"x": 1.5}},
        {"speed_uncertainty_mps": None},
        {"status": "confirmed"},
    ):
        with pytest.raises(ValidationError):
            MotionEvent(**(base | bad))


def test_simulation_bounds():
    r = evaluate(VibSimConfig(seed=0))
    assert r["pothole_like_impact"]["detected_correct_type"] >= 6
    assert r["speed_breaker_like"]["detected_correct_type"] >= 2
    assert r["false_candidates_per_km"] <= 2 and r["mount_grade"] in ("good", "acceptable")


def test_pipeline_end_to_end_and_readiness(tmp_path):
    from margatlas.alignment.pipeline import align_survey
    from margatlas.contracts.motion import MotionEvent
    from margatlas.contracts.records import validate_jsonl
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.motion.learning import readiness
    from margatlas.motion.pipeline import motion_survey
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=5, duration_s=60)
    runs = tmp_path / "runs"
    ing = process_survey(pkg, runs, ProcessParams())
    ali = align_survey(pkg, runs, ingest_run=ing)
    out = motion_survey(pkg, ali, runs)
    assert validate_jsonl(out / "motion_events.jsonl").valid
    evs = [
        MotionEvent.model_validate_json(x) for x in (out / "motion_events.jsonl").read_text().splitlines() if x.strip()
    ]
    assert all(e.status == "candidate_unverified" and "SYNTHETIC_INPUT" in e.quality_flags for e in evs)
    s = json.loads((out / "motion_summary.json").read_text())
    assert any("NOT IRI" in n for n in s["notes"]) and s["cnn_gru_readiness"]["ready"] is False
    assert (out / "vibration_windows.csv").read_text().count("\n") > 50
    with pytest.raises(FileExistsError):
        motion_survey(pkg, ali, runs)
    with pytest.raises(ValueError):
        motion_survey(pkg, ing, runs, force=True)
    lab = tmp_path / "labels.csv"
    lab.write_text(
        "event_id,survey_id,site_id,vehicle_id,t_mono_ns,label,labeller_role,label_source\n"
        + "".join(
            f"e{i},s,site{i % 25},v{(i // 4) % 4},0,{c},eng,field_inspection\n"
            for i in range(1300)
            for c in ["pothole", "speed_breaker", "rough_surface", "normal"][i % 4 : i % 4 + 1]
        )
        + "x,s,a,b,0,pothole,eng,model_output\n"
    )
    r = readiness(lab)
    assert r["ignored_rows"] == 1 and r["per_class"]["pothole"]["events"] == 325 and r["ready"] is True
