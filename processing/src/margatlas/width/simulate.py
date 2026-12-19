"""SYNTHETIC evaluation of M08 width measurement under varying camera orientation (simulation only - never a
field result). Each trial renders a random road (width 3-9 m, vehicle anywhere in the road, mild heading/curvature,
edge lines / paved shoulders / unpaved shoulders at random) with the TRUE camera pose, then measures it with the
pose the pipeline would use:

    true pitch = mount pitch + dynamic pitch (dive/squat), true roll = dynamic roll (lean)
    calibrated mount = true static mount + calibration error (height sigma 0.02 m, pitch/roll sigma 0.2 deg)
    IMU-corrected pose  = calibrated mount + (dynamic attitude + IMU error 0.2 deg)
    static pose         = calibrated mount only (no IMU correction)

Frames whose IMU attitude deviates > 2 deg in pitch or > 15 deg in roll are rejected like M05 does.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .ipm import CameraPose, PoseSigmas
from .render import RoadScene, render
from .section import measure_frame, survey_pitch_bias


@dataclass(frozen=True)
class SimCase:
    name: str
    mount_pitch_deg: float = -12.0
    height_m: float = 1.2
    dyn_pitch_sd_deg: float = 0.6
    dyn_roll_sd_deg: float = 0.5
    imu_correction: bool = True
    refine_pitch: bool = True  # per-frame Bayesian refinement (biases frames on real tapers)
    survey_bias: bool = True  # survey-level static pitch bias from parallel edges
    imu_sd_deg: float = 0.2
    cal_pitch_sd_deg: float = 0.2
    cal_roll_sd_deg: float = 0.2
    cal_height_sd_m: float = 0.02
    grade_deg: float = 0.0  # change of road grade ahead (x 8-14 m)
    occluder: bool = False
    shadows: bool = False
    low_contrast: bool = False
    taper_per_m: float = 0.0  # real width change dw/dx (one side), m per m
    taper_fraction: float = 1.0  # fraction of frames on a taper
    frames: int = 20
    size: tuple[int, int] = (1280, 720)
    f_px: float = 1000.0
    dist: tuple[float, ...] = (-0.10, 0.03, 0.0, 0.0, 0.0)
    extra: dict = field(default_factory=dict)


def _scene(rng: np.random.Generator, c: SimCase) -> RoadScene:
    w = float(rng.uniform(3.0, 9.0))
    c0 = float(rng.uniform(-(w / 2 - 1.0), w / 2 - 1.0))
    sc = RoadScene(
        width_m=w,
        centre=(c0, float(rng.normal(0, 0.02)), float(rng.normal(0, 0.0015))),
        edge_lines=bool(rng.random() < 0.6),
        centre_line=bool(rng.random() < 0.5),
        paved_shoulder_m=float(rng.uniform(0.5, 2.0)) if rng.random() < 0.3 else 0.0,
        unpaved_shoulder_m=float(rng.uniform(0.5, 2.0)),
        asphalt=tuple(float(v) for v in rng.uniform(80, 115, 3)),
        texture_sigma=float(rng.uniform(5, 12)),
    )
    if sc.paved_shoulder_m > 0:
        sc.edge_lines = True  # paved shoulders are delimited by edge lines (an unmarked paved shoulder cannot be
        # told from the carriageway by any camera method; see docs/WIDTH.md)
    if c.taper_per_m and rng.random() < c.taper_fraction:
        w0, tp = w, c.taper_per_m
        sc.width_m = lambda x, w0=w0, tp=tp: np.clip(w0 - tp * (np.asarray(x, float) - 5.0), 2.5, 12.0)
        sc.centre = (sc.centre[0] - 0.0, sc.centre[1], sc.centre[2])
    if c.low_contrast:
        sc.earth = tuple(v + float(rng.uniform(-6, 6)) for v in sc.asphalt)
        sc.grass = sc.earth
        sc.edge_lines = False
        sc.paved_shoulder_m = 0.0
    if c.shadows:
        x0 = float(rng.uniform(6, 12))
        sc.shadows = [(x0, x0 + float(rng.uniform(1.0, 3.0)))]
    if c.grade_deg:
        sc.grade_break = (float(rng.uniform(8, 14)), c.grade_deg * float(rng.choice([-1, 1])))
    if c.occluder:
        side = float(rng.choice([-1, 1]))
        y_in = sc.yc(10.0) + side * (w / 2 - 0.8)
        sc.boxes = [(float(rng.uniform(7, 11)), 0.0, min(y_in, y_in + side * 1.8), max(y_in, y_in + side * 1.8), 1.5)]
        sc.boxes = [(b[0], b[0] + 4.5, b[2], b[3], b[4]) for b in sc.boxes]
    return sc


def run_case(c: SimCase, seed: int = 0) -> dict:
    rng = np.random.default_rng(seed)
    K = np.array([[c.f_px, 0, c.size[0] / 2], [0, c.f_px, c.size[1] / 2], [0, 0, 1.0]])
    dist = np.array(c.dist)
    cal_dp = float(rng.normal(0, c.cal_pitch_sd_deg))
    cal_dr = float(rng.normal(0, c.cal_roll_sd_deg))
    cal_dh = float(rng.normal(0, c.cal_height_sd_m))
    errs, frame_errs, attempted, valid, reasons = [], [], 0, 0, {}
    abs_big = 0
    refined = 0
    z = []
    frames = []
    for k in range(c.frames):
        sc = _scene(rng, c)
        dp, dr = float(rng.normal(0, c.dyn_pitch_sd_deg)), float(rng.normal(0, c.dyn_roll_sd_deg))
        true = CameraPose(c.height_m, c.mount_pitch_deg + dp, dr)
        img = render(sc, K, dist, c.size, true, seed=seed * 1000 + k)
        imu_dp = dp + float(rng.normal(0, c.imu_sd_deg))
        imu_dr = dr + float(rng.normal(0, c.imu_sd_deg))
        mount = CameraPose(c.height_m + cal_dh, c.mount_pitch_deg + cal_dp, cal_dr)
        used = (
            replace(mount, pitch_deg=mount.pitch_deg + imu_dp, roll_deg=mount.roll_deg + imu_dr)
            if c.imu_correction
            else mount
        )
        rejected = c.imu_correction and (abs(imu_dp) > 2.0 or abs(used.roll_deg) > 15.0)
        frames.append((sc, img, used, rejected))
    sig = PoseSigmas(
        sigma_height_m=c.cal_height_sd_m,
        sigma_pitch_static_deg=c.cal_pitch_sd_deg,
        sigma_roll_static_deg=c.cal_roll_sd_deg,
        sigma_pitch_dynamic_deg=c.imu_sd_deg if c.imu_correction else max(c.dyn_pitch_sd_deg, 0.2),
        sigma_roll_dynamic_deg=c.imu_sd_deg if c.imu_correction else max(c.dyn_roll_sd_deg, 0.2),
    )
    bias = None
    if c.survey_bias:  # pass 1: per-frame parallel-edge pitch evidence -> survey-level static bias
        deltas = []
        for _sc, img, used, rejected in frames:
            if not rejected:
                d = measure_frame(img, K, dist, used, sig).metrics.get("pitch_check_delta_deg")
                if d is not None:
                    deltas.append(d)
        bias = survey_pitch_bias(deltas)
        if bias is not None:
            sig = replace(sig, sigma_pitch_static_deg=bias[1])
    for sc, img, used, rejected in frames:
        if rejected:
            attempted += 11
            reasons["orientation_rejected"] = reasons.get("orientation_rejected", 0) + 11
            continue
        if bias is not None:
            used = replace(used, pitch_deg=used.pitch_deg + bias[0])
        fr = measure_frame(img, K, dist, used, sig, refine_pitch=c.refine_pitch)
        refined += fr.refined
        fe = []
        for cs in fr.sections:
            attempted += 1
            if cs.status != "ok":
                reasons[cs.code] = reasons.get(cs.code, 0) + 1
                continue
            valid += 1
            e = cs.width_m - sc.true_width(cs.station_x_m)
            errs.append(e)
            z.append(abs(e) / cs.sigma_m)
            fe.append(e)
            abs_big += abs(e) > 0.5
        if fe:
            frame_errs.append(float(np.median(fe)))
    e = np.array(errs)
    fe = np.array(frame_errs)

    def stats(a):
        if len(a) == 0:
            return {"n": 0, "mae_m": None, "rmse_m": None, "bias_m": None, "p95_abs_m": None}
        return {
            "n": int(len(a)),
            "mae_m": round(float(np.mean(np.abs(a))), 4),
            "rmse_m": round(float(np.sqrt(np.mean(a * a))), 4),
            "bias_m": round(float(np.mean(a)), 4),
            "p95_abs_m": round(float(np.percentile(np.abs(a), 95)), 4),
        }

    return {
        "case": c.name,
        "config": {
            k: v
            for k, v in c.__dict__.items()
            if k not in ("extra", "size", "dist") and not (isinstance(v, bool) and not v)
        },
        "attempted_sections": attempted,
        "valid_sections": valid,
        "coverage": round(valid / attempted, 4) if attempted else 0.0,
        "frames_with_valid": int(len(fe)),
        "cross_section": stats(e),
        "frame_median": stats(fe),
        "accepted_abs_error_gt_0_5m_fraction": round(abs_big / valid, 4) if valid else None,
        "uncertainty_calibration": {
            "fraction_within_1sigma": round(float(np.mean(np.array(z) <= 1)), 3) if z else None,
            "fraction_within_2sigma": round(float(np.mean(np.array(z) <= 2)), 3) if z else None,
            "nominal": "0.683 / 0.954 if the stated sigma were exact and Gaussian",
        },
        "frames_pitch_refined": int(refined),
        "survey_pitch_bias_deg": None if bias is None else round(bias[0], 4),
        "survey_pitch_bias_sigma_deg": None if bias is None else round(bias[1], 4),
        "true_calibration_pitch_error_deg": round(cal_dp, 4),
        "rejections": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
    }


def default_cases(frames: int = 20) -> list[SimCase]:
    cs = []
    for p in (-6.0, -10.0, -14.0, -18.0):
        cs.append(SimCase(f"pitch{p:+.0f}_car", mount_pitch_deg=p, frames=frames))
    for p in (-10.0, -14.0):
        cs.append(
            SimCase(
                f"pitch{p:+.0f}_twowheeler_lean4", mount_pitch_deg=p, dyn_roll_sd_deg=4.0, height_m=1.1, frames=frames
            )
        )
        cs.append(
            SimCase(
                f"pitch{p:+.0f}_twowheeler_lean4_NO_IMU",
                mount_pitch_deg=p,
                dyn_roll_sd_deg=4.0,
                height_m=1.1,
                imu_correction=False,
                frames=frames,
            )
        )
    cs.append(SimCase("pitch-12_car_dive1.5_NO_IMU", dyn_pitch_sd_deg=1.5, imu_correction=False, frames=frames))
    cs.append(SimCase("pitch-12_car_dive1.5", dyn_pitch_sd_deg=1.5, frames=frames))
    cs.append(SimCase("pitch-12_car_IMU_only_no_edge_pitch", survey_bias=False, refine_pitch=False, frames=frames))
    cs.append(SimCase("pitch-12_car_cal_pitch_error_0.5", cal_pitch_sd_deg=0.5, frames=frames))
    cs.append(SimCase("pitch-12_car_survey_bias_only", refine_pitch=False, frames=frames))
    for rp in (True, False):
        sfx = "" if rp else "_survey_bias_only"
        cs.append(
            SimCase(
                f"taper_0.05_in_25pct_frames{sfx}",
                taper_per_m=0.05,
                taper_fraction=0.25,
                refine_pitch=rp,
                frames=frames,
            )
        )
    cs.append(SimCase("stress_grade_change_4deg", grade_deg=4.0, frames=frames))
    cs.append(SimCase("stress_parked_vehicle", occluder=True, frames=frames))
    cs.append(SimCase("stress_shadow_band", shadows=True, frames=frames))
    cs.append(SimCase("stress_low_contrast_verge", low_contrast=True, frames=frames))
    return cs
