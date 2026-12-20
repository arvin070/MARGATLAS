"""Evaluation suites. Each adds labelled metric rows to a :class:`Run`.

computer_vision     M06 measured evaluation on the RDD2022 public test split (imported with provenance; the GPU
                    is not used here), segmentation IoU / asset detection (no model or labels -> missing evidence)
road_geometry       M08 width (synthetic renders), M04 length (synthetic tracks)
geolocation         M10 geolocation incl. uncertainty calibration, M09 duplicates / incorrect merges
hazard_fusion       M12 (and M11) synthetic references
system_performance  backend pipeline on synthetic packages: latency per km, memory, storage, offline operation
ablations           the five requested comparisons, drawn from the runs above
field               pilot-survey references (config file) -> validators; missing evidence when absent
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from .framework import REPO, Metric, Run

SYN = "synthetic_simulation"
CV_MODEL = "rddfrcnn-6c7e7729eeac"  # current best M06 model (docs/DAMAGE.md)


# ---------------------------------------------------------------- computer vision


def computer_vision(run: Run) -> None:
    d = REPO / "docs" / "benchmarks" / "m06" / f"gpu_{CV_MODEL}"
    test = d / "eval_test.json"
    if not test.is_file():
        run.missing("computer_vision", "defect detection", f"no evaluation found for {CV_MODEL}", "defect_precision")
        return
    for split, label in (
        ("eval_test.json", "RDD2022 test, all countries"),
        ("eval_test_india.json", "RDD2022 test, India only"),
    ):
        f = d / split
        if not f.is_file():
            continue
        r = run.artefact(f"m06_{split[:-5]}", f, f"imported: M06 evaluation of {CV_MODEL} (docs/DAMAGE.md)")
        src = f"docs/benchmarks/m06/gpu_{CV_MODEL}/{split}"
        note = f"{r['images']} images; IoU 0.5 for P/R/F1; per-class thresholds chosen on validation; model {CV_MODEL}"
        ev = "public_dataset"
        main = split == "eval_test.json"
        run.add(
            Metric(
                "computer_vision",
                "defect precision (micro)",
                r["micro"]["precision"],
                None,
                ev,
                scenario=label,
                source=src,
                note=note,
                target_key="defect_precision" if main else None,
            ),
            Metric(
                "computer_vision",
                "defect recall (micro)",
                r["micro"]["recall"],
                None,
                ev,
                scenario=label,
                source=src,
                target_key="defect_recall" if main else None,
            ),
            Metric("computer_vision", "defect F1 (micro)", r["micro"]["f1"], None, ev, scenario=label, source=src),
            Metric("computer_vision", "mAP@0.5", r["map50"], None, ev, scenario=label, source=src),
            Metric("computer_vision", "mAP@[.5:.95]", r["map50_95"], None, ev, scenario=label, source=src),
        )
        if main:
            for c, v in r["per_class"].items():
                run.add(
                    Metric(
                        "computer_vision",
                        f"{c} precision / recall / F1",
                        f"{v['precision']:.3f} / {v['recall']:.3f} / {v['f1']:.3f}",
                        None,
                        ev,
                        scenario=label,
                        source=src,
                        note=f"AP50 {v['ap50']:.3f}, {v['gt_boxes']} boxes",
                    ),
                )
    run.add(
        Metric(
            "computer_vision",
            "segmentation IoU",
            None,
            None,
            "field",
            status="missing_evidence",
            note="no segmentation model has been trained (M06 baseline is a box detector); the IoU metric is "
            "implemented and tested (evaluation.metrics.segmentation_iou)",
        )
    )
    run.missing(
        "computer_vision",
        "roadside asset precision",
        "no independently labelled asset images (M07); no class validated",
        "asset_precision",
    )
    run.missing(
        "computer_vision",
        "defect detection on MARGATLAS phone video",
        "no labelled frames from a MARGATLAS pilot survey; RDD2022 results may not transfer to the phone, mount and roads",
    )


# ---------------------------------------------------------------- road geometry


def road_geometry(run: Run) -> None:
    w = run.script(
        "m08_width",
        "evaluate_m08_width.py",
        ["--frames", "6" if run.quick else "24", "--seeds", "1" if run.quick else "2"],
    )
    if w:
        for case in ("pitch-10_car", "pitch-14_twowheeler_lean4", "stress_parked_vehicle", "stress_low_contrast_verge"):
            c = w["cases"].get(case)
            if not c:
                continue
            main = case == "pitch-10_car"
            run.add(
                Metric(
                    "road_geometry",
                    "width MAE",
                    c["mae_m"],
                    "m",
                    SYN,
                    scenario=case,
                    source="artefacts/m08_width.json",
                    target_key="width_mae_m" if main else None,
                ),
                Metric("road_geometry", "width RMSE", c["rmse_m"], "m", SYN, scenario=case),
                Metric(
                    "road_geometry",
                    "valid measurement coverage",
                    c["coverage"],
                    None,
                    SYN,
                    scenario=case,
                    note=f"{c['valid_sections']} of {c['attempted_sections']} cross-sections accepted",
                ),
            )
    L = run.script("m04_length", "evaluate_m04.py", ["--seeds", "5" if run.quick else "20"])
    if L:
        for case, r in L["results"].items():
            run.add(
                Metric(
                    "road_geometry",
                    "road length |error| (smoothed GNSS), mean",
                    r["smoothed"]["mean_abs_pct"],
                    "%",
                    SYN,
                    scenario=case,
                    source="artefacts/m04_length.json",
                    note=f"95th percentile {r['smoothed']['p95_abs_pct']} %; true length {r['true_length_m']} m",
                    target_key="length_abs_error_pct",
                )
            )
    run.missing(
        "road_geometry",
        "width MAE against tape / wheel measurements",
        "no pilot survey with independent width references (docs/PILOT_PROTOCOL.md)",
        "width_mae_m",
        "m",
    )
    run.missing(
        "road_geometry",
        "length error against a surveyed or chainage-marked route",
        "no pilot survey with a reference length",
        "length_abs_error_pct",
        "%",
    )


# ---------------------------------------------------------------- geolocation


def geolocation(run: Run) -> None:
    g = run.script("m10_geolocation", "evaluate_m10_geolocation.py", ["--seeds", "3" if run.quick else "10"])
    if g:
        for sc, r in g["scenarios"].items():
            main = sc == "baseline_gnss_1.5m"
            run.add(
                Metric(
                    "geolocation",
                    "median error (M10 offset-corrected)",
                    r["m10_gls"]["median_m"],
                    "m",
                    SYN,
                    scenario=sc,
                    source="artefacts/m10_geolocation.json",
                    target_key="geolocation_median_m" if main else None,
                ),
                Metric("geolocation", "95th-percentile error (M10)", r["m10_gls"]["p95_m"], "m", SYN, scenario=sc),
                Metric(
                    "geolocation",
                    "95 % radius coverage (calibration)",
                    r["m10_r95_coverage"],
                    None,
                    SYN,
                    scenario=sc,
                    note="fraction of true positions inside the reported 95 % radius; nominal 0.95",
                ),
            )
    t = run.script("m09_tracking", "evaluate_m09_tracking.py", ["--seeds", "3" if run.quick else "10"])
    if t:
        for sc, r in t["scenarios"].items():
            m = r["methods"]["m09"]
            run.add(
                Metric(
                    "geolocation",
                    "duplicate rate (M09 + cross-track)",
                    m["duplicate_rate"],
                    None,
                    SYN,
                    scenario=sc,
                    source="artefacts/m09_tracking.json",
                    target_key="duplicate_rate" if sc == "baseline_2fps" else None,
                ),
                Metric("geolocation", "incorrect merge rate (M09)", m["incorrect_merge_rate"], None, SYN, scenario=sc),
            )
    run.missing(
        "geolocation",
        "median / 95th-percentile error against surveyed positions",
        "no pilot survey with independently surveyed object positions (RTK / total station / measured offsets)",
        "geolocation_median_m",
        "m",
    )
    run.missing("geolocation", "uncertainty calibration on field data", "needs surveyed reference positions")


# ---------------------------------------------------------------- hazards


def hazard_fusion(run: Run) -> None:
    f = run.script("m12_fusion", "evaluate_m12_fusion.py", ["--seeds", "3" if run.quick else "10"])
    if f:
        for sc, r in f["scenarios"].items():
            m = r["multimodal"]
            run.add(
                Metric(
                    "hazard_fusion",
                    "precision (multimodal)",
                    m["precision"],
                    None,
                    SYN,
                    scenario=sc,
                    source="artefacts/m12_fusion.json",
                    note=f"false hazards per km {m['false_per_km']}",
                ),
                Metric(
                    "hazard_fusion",
                    "recall, potholes driven over (multimodal)",
                    m["recall_pothole_hit"],
                    None,
                    SYN,
                    scenario=sc,
                ),
                Metric(
                    "hazard_fusion",
                    "recall, potholes avoided (multimodal)",
                    m["recall_pothole_avoided"],
                    None,
                    SYN,
                    scenario=sc,
                ),
            )
    if not run.quick:
        mo = run.script("m11_motion", "evaluate_m11_motion.py", ["--seeds", "10"])
        if mo:
            for sc, r in mo["scenarios"].items():
                rough = r["rough_surface_segment"]
                run.add(
                    Metric(
                        "hazard_fusion",
                        "rough-surface recall (M11)",
                        rough.get("recall_correct_type"),
                        None,
                        SYN,
                        scenario=sc,
                        source="artefacts/m11_motion.json",
                        note=f"false candidates per km {r['false_candidates_per_km']}",
                    )
                )
    run.missing("hazard_fusion", "hazard precision / recall on a pilot route", "no field reference of hazards")


# ---------------------------------------------------------------- ablations (from the artefacts above)


def ablations(run: Run) -> None:
    A = "ablations"
    a = run.artefacts
    load = lambda k: json.loads((run.out / a[k]["path"]).read_text()) if k in a else None  # noqa: E731
    f = load("m12_fusion")
    if f:
        b = f["scenarios"]["baseline"]
        for k, lab in (("camera_only", "camera only"), ("imu_only", "IMU only"), ("multimodal", "fusion")):
            run.add(
                Metric(
                    A,
                    f"1. {lab}: precision / recall (hit, avoided, breaker, rough)",
                    f"{b[k]['precision']} / {b[k]['recall_pothole_hit']}, {b[k]['recall_pothole_avoided']}, "
                    f"{b[k]['recall_speed_breaker']}, {b[k]['recall_rough']}",
                    None,
                    SYN,
                    scenario="baseline",
                )
            )
    L = load("m04_length")
    if L:
        for case, r in L["results"].items():
            run.add(
                Metric(
                    A,
                    "2. raw vs filtered vs smoothed GNSS: mean |length error|",
                    f"{r['raw']['mean_abs_pct']} / {r['filtered']['mean_abs_pct']} / {r['smoothed']['mean_abs_pct']}",
                    "%",
                    SYN,
                    scenario=case,
                )
            )
    w = load("m08_width")
    if w:
        for base in ("pitch-10_twowheeler_lean4", "pitch-14_twowheeler_lean4", "pitch-12_car_dive1.5"):
            if base in w["cases"] and f"{base}_NO_IMU" in w["cases"]:
                b, n = w["cases"][base], w["cases"][f"{base}_NO_IMU"]
                run.add(
                    Metric(
                        A,
                        "3. basic (no IMU) vs IMU-corrected geometry: width MAE, coverage",
                        f"{n['mae_m']} m, {n['coverage']} vs {b['mae_m']} m, {b['coverage']}",
                        None,
                        SYN,
                        scenario=base,
                    )
                )
    t = load("m09_tracking")
    if t:
        for sc in ("baseline_2fps", "heavy_duplicates_0.3"):
            m = t["scenarios"][sc]["methods"]
            if "single_frame" in m:
                run.add(
                    Metric(
                        A,
                        "4. single-frame vs multi-frame tracking: duplicate rate, incorrect merge rate",
                        f"{m['single_frame']['duplicate_rate']}, {m['single_frame']['incorrect_merge_rate']} vs "
                        f"{m['m09']['duplicate_rate']}, {m['m09']['incorrect_merge_rate']}",
                        None,
                        SYN,
                        scenario=sc,
                        note="single frame = every detection reported as its own object",
                    )
                )
    g = load("m10_geolocation")
    if g:
        for sc in ("baseline_gnss_1.5m", "gnss_3m"):
            r = g["scenarios"].get(sc)
            if r:
                run.add(
                    Metric(
                        A,
                        "5. phone geotag vs offset-corrected: median / 95th-percentile error",
                        f"{r['phone_tag']['median_m']} / {r['phone_tag']['p95_m']} m vs {r['m10_gls']['median_m']} / {r['m10_gls']['p95_m']} m",
                        None,
                        SYN,
                        scenario=sc,
                    )
                )


# ---------------------------------------------------------------- system performance


def _calibrations(work: Path, w: int, h: int) -> tuple[Path, Path]:
    from ..contracts.calibration import MountCalibration
    from ..contracts.capture import CameraIntrinsics, DeviceCalibration
    from ..contracts.common import derived_id

    run_id = "run_" + "P" * 26
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", run_id, "dev"),
        device_manufacturer="SYNTHETIC",
        device_model="SIM",
        camera_id="back",
        intrinsics=CameraIntrinsics(
            width_px=w, height_px=h, fx_px=w * 0.78, fy_px=w * 0.78, cx_px=w / 2, cy_px=h / 2, source="nominal_fov"
        ),
        calibrated_utc=now,
    )
    mc = MountCalibration(
        calibration_id=derived_id("cal", run_id, "mount"),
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
    (work / "dev.json").write_text(dc.model_dump_json())
    (work / "mount.json").write_text(mc.model_dump_json())
    return work / "dev.json", work / "mount.json"


def system_performance(run: Run, damage_model: Path | None = None) -> None:
    import shutil

    from ..package.synthetic import generate
    from .perf import measure

    S = "system_performance"
    work = run.out / "perf_work"
    work.mkdir(parents=True, exist_ok=True)
    configs = [("sensors only (no video), 180 s", dict(duration_s=60 if run.quick else 180), {})]
    if shutil.which("ffmpeg"):
        configs.append(
            (
                "video 640x360 + calibrations (width), 60 s",
                dict(duration_s=30 if run.quick else 60, with_video=True, video_size=(640, 360)),
                "cal",
            )
        )
        if damage_model and Path(damage_model).is_dir() and not run.quick:
            configs.append(
                (
                    "video + calibrations + damage detection on CPU, 60 s",
                    dict(duration_s=60, with_video=True, video_size=(640, 360)),
                    "cal+model",
                )
            )
    results = []
    for n, (label, gen, extra) in enumerate(configs):
        pkg = generate(work / f"pkg{n}", seed=60 + n, **gen)
        cfg = {"device_cal": None, "mount_cal": None, "damage_model_dir": None}
        if extra:
            d, m = _calibrations(work, 640, 360)
            cfg |= {"device_cal": str(d), "mount_cal": str(m)}
        if extra == "cal+model":
            cfg["damage_model_dir"] = str(damage_model)
        r = measure(pkg, work / f"runs{n}", cfg, work)
        results.append(
            {"config": label}
            | {k: v for k, v in r.items() if k != "stages"}
            | {"stages": [{k: s.get(k) for k in ("stage", "status", "reason")} for s in r["stages"]]}
        )
        ev = "system_measurement"
        note = (
            f"surveyed {r['km']:.3f} km; {'ok' if r['ok'] else 'FAILED: ' + str(r['error'])}"
            if r.get("km")
            else str(r.get("error"))
        )
        run.add(
            Metric(
                S,
                "processing latency",
                r.get("seconds_per_km"),
                "s/km",
                ev,
                scenario=label,
                note=note,
                status="measured" if r["ok"] else "failed",
            ),
            Metric(
                S,
                "peak memory (pipeline process)",
                r.get("peak_rss_mib"),
                "MiB",
                ev,
                scenario=label,
                note=r["peak_rss_note"],
            ),
            Metric(
                S,
                "package storage",
                r.get("package_mib_per_km"),
                "MiB/km",
                ev,
                scenario=label,
                note="synthetic video is low-resolution: not representative of a phone recording"
                if gen.get("with_video")
                else None,
            ),
            Metric(S, "derived outputs storage", r.get("derived_mib_per_km"), "MiB/km", ev, scenario=label),
            Metric(
                S,
                "offline operation (network blocked)",
                "passed" if r["ok"] and not r["network_attempts"] else "failed",
                None,
                ev,
                scenario=label,
                note=f"{len(r['network_attempts'])} outbound connection attempt(s)",
            ),
        )
    (run.out / "artefacts").mkdir(exist_ok=True)
    p = run.out / "artefacts" / "system_performance.json"
    p.write_text(
        json.dumps(
            {"what": "backend pipeline on synthetic packages, this computer", "runs": results}, indent=1, default=str
        )
    )
    run.artefact("system_performance", p, "evaluation.suites.system_performance")
    shutil.rmtree(work, ignore_errors=True)
    run.missing(
        S, "battery consumption during capture", "needs a real phone; the Android app was only run on an emulator"
    )
    run.missing(S, "phone storage per km at the capture resolution", "needs a real recording (CameraX FHD target)")
    run.missing(S, "offline reliability of capture on the phone", "emulator-only testing so far (M02)")


# ---------------------------------------------------------------- field validation hooks


def field(run: Run, config: Path | None) -> None:
    """Field validation from a pilot survey. ``config`` (JSON): {"width": {"runs": [...], "references_jsonl": ...},
    "geolocation": {"runs": [...], "references_jsonl": ...}, "length": {"alignment_run": ..., "reference_length_m": ...}}."""
    F = "field"
    if config is None:
        run.missing(
            F,
            "pilot survey",
            "no pilot survey has been carried out; follow docs/PILOT_PROTOCOL.md and rerun with --field",
        )
        return
    cfg = json.loads(Path(config).read_text())
    out = run.out / "field"
    out.mkdir(exist_ok=True)
    if "width" in cfg:
        from ..width.validation import validate

        r = validate([Path(p) for p in cfg["width"]["runs"]], Path(cfg["width"]["references_jsonl"]), out / "width")
        ev = "synthetic_simulation" if r.get("data_status") == "synthetic" else "field"
        st = r.get("per_reference") or {}
        run.add(
            Metric(
                F,
                "width MAE vs references",
                st.get("mae_m"),
                "m",
                ev,
                source="field/width",
                target_key="width_mae_m",
                note=f"{r.get('references_with_valid_estimate')} references with a valid estimate; coverage {r.get('coverage')}",
            )
        )
    if "geolocation" in cfg:
        from ..positioning.validation import validate as pv

        r = pv(
            [Path(p) for p in cfg["geolocation"]["runs"]],
            Path(cfg["geolocation"]["references_jsonl"]),
            out / "geolocation",
        )
        ev = "synthetic_simulation" if r.get("data_status") == "synthetic" else "field"
        st = r.get("m10_offset_corrected") or {}
        run.add(
            Metric(
                F,
                "median geolocation error vs references",
                st.get("median_m"),
                "m",
                ev,
                source="field/geolocation",
                target_key="geolocation_median_m",
                note=f"95th percentile {st.get('p95_m')} m; 95 % radius coverage "
                f"{r.get('radius_95_coverage')}; {r.get('matched')} of {r.get('references')} references matched",
            )
        )
    if "length" in cfg:
        from .metrics import length_pct_error

        summ = json.loads((Path(cfg["length"]["alignment_run"]) / "alignment_summary.json").read_text())
        est = summ["lengths_m"]["smoothed_geodesic_m"]
        ev = "synthetic_simulation" if summ.get("data_status") == "synthetic" else "field"
        run.add(
            Metric(
                F,
                "road length |error| vs reference",
                abs(length_pct_error(est, cfg["length"]["reference_length_m"])),
                "%",
                ev,
                target_key="length_abs_error_pct",
            )
        )


SUITES = {
    "computer_vision": computer_vision,
    "road_geometry": road_geometry,
    "geolocation": geolocation,
    "hazard_fusion": hazard_fusion,
    "ablations": ablations,
    "system_performance": system_performance,
    "field": field,
}


def run_all(
    out: Path,
    quick: bool,
    only: list[str] | None = None,
    field_config: Path | None = None,
    damage_model: Path | None = None,
) -> dict:
    from .framework import write

    out.mkdir(parents=True, exist_ok=True)
    run = Run(out=out, quick=quick)
    for name, fn in SUITES.items():
        if only and name not in only:
            continue
        try:
            if name == "field":
                fn(run, field_config)
            elif name == "system_performance":
                fn(run, damage_model)
            else:
                fn(run)
        except Exception as e:  # noqa: BLE001 - a failing suite is reported, never hidden
            run.failures.append({"key": name, "stderr_tail": f"{type(e).__name__}: {e}"})
            run.add(Metric(name, "suite", None, None, "field", status="failed", note=f"{type(e).__name__}: {e}"))
    return write(run)
