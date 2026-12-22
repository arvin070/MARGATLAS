"""Command-line entry point: ``margatlas <command>``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _cmd_validate(a: argparse.Namespace) -> int:
    from .package.validate import ValidationConfig, validate_package

    rep = validate_package(a.package, ValidationConfig(probe_video=not a.no_video_probe))
    d = rep.to_dict()
    if a.report:
        Path(a.report).write_text(json.dumps(d, indent=2, default=str) + "\n", encoding="utf-8")
    if a.json:
        print(json.dumps(d, indent=2, default=str))
    else:
        print(f"{'VALID' if rep.valid else 'INVALID'}: {rep.package_path} (survey {rep.survey_id}, {rep.data_status})")
        for i in rep.issues:
            loc = f" [{i.file}{':' + str(i.row) if i.row else ''}]" if i.file else ""
            print(f"  {i.severity.upper():7} {i.code}{loc}: {i.message}")
        for code, n in rep.suppressed_issue_counts.items():
            print(f"  ... {n} more {code}")
    return 0 if rep.valid else 1


def _cmd_records(a: argparse.Namespace) -> int:
    from .contracts.records import validate_jsonl

    ok = True
    known: set[str] = set()
    for p in a.files:
        rep = validate_jsonl(p, known)
        ok &= rep.valid
        print(f"{'VALID' if rep.valid else 'INVALID'}: {p} ({rep.records} records {rep.by_contract})")
        for i in rep.issues:
            print(f"  line {i.line} {i.code}: {i.message}")
    return 0 if ok else 1


def _cmd_schemas(a: argparse.Namespace) -> int:
    from .contracts import CONTRACTS, export_schemas, json_schema, schema_filename

    out = Path(a.out)
    if a.check:
        stale = []
        for name in sorted(CONTRACTS):
            p = out / schema_filename(name)
            want = json.dumps(json_schema(name), indent=2, sort_keys=True) + "\n"
            if not p.is_file() or p.read_text(encoding="utf-8") != want:
                stale.append(p.name)
        expected = {schema_filename(n) for n in CONTRACTS}
        extra = sorted(p.name for p in out.glob("*.schema.json") if p.name not in expected)
        if stale or extra:
            print(f"schemas out of date: {stale} unexpected: {extra}; run 'margatlas schemas export'")
            return 1
        print(f"{len(CONTRACTS)} schemas up to date in {out}")
        return 0
    for p in export_schemas(out):
        print(p)
    return 0


def _cmd_synth(a: argparse.Namespace) -> int:
    from .package.synthetic import generate

    p = generate(a.out, seed=a.seed, duration_s=a.duration, with_video=a.video)
    print(f"SYNTHETIC package written to {p}")
    return 0


def _cmd_import(a: argparse.Namespace) -> int:
    from .ingest.importer import import_package

    r = import_package(a.source, a.data_dir)
    print(f"{r.status.upper()}: {a.source} -> {r.dest or '-'} (survey {r.survey_id})")
    for x in r.reasons:
        print(f"  {x}")
    return 0 if r.status in ("imported", "already_imported") else 1


def _resolve_pkg(arg: str, data_dir: str | None) -> Path:
    from .ingest.importer import default_data_dir

    p = Path(arg)
    if p.is_dir():
        return p
    cand = (Path(data_dir) if data_dir else default_data_dir()) / "surveys" / arg
    if cand.is_dir():
        return cand
    raise SystemExit(f"not a package directory or imported survey id: {arg}")


def _cmd_process(a: argparse.Namespace) -> int:
    from .ingest.importer import default_data_dir
    from .ingest.pipeline import ProcessingError, ProcessParams, process_survey

    pkg = _resolve_pkg(a.package, a.data_dir)
    runs = Path(a.runs_dir) if a.runs_dir else (Path(a.data_dir) if a.data_dir else default_data_dir()) / "runs"
    prm = ProcessParams(sample_interval_s=a.sample_interval, save_frames=not a.no_frames)
    try:
        out = process_survey(pkg, runs, prm, force=a.force)
    except (ProcessingError, FileExistsError) as e:
        print(f"NOT PROCESSED: {e}")
        return 1
    q = json.loads((out / "survey_quality.json").read_text())
    print(f"PROCESSED: {out}")
    print(f"  grade: {q['grade']}")
    for r in q["grade_reasons"]:
        print(f"  {r}")
    for sid, s in q["metrics"]["video_segments"].items():
        print(
            f"  {sid}: sync {s['sync_status']} ±{s['sync_uncertainty_ms']} ms, drift {s['drift_ppm']} ppm, "
            f"GNSS {s['gnss_association']}, blurred {s['fraction_blurred']}, low-light {s['fraction_low_light']}"
        )
    return 0


def _cmd_verify_run(a: argparse.Namespace) -> int:
    from .ingest.pipeline import verify_run

    ok, diffs = verify_run(a.run_dir, _resolve_pkg(a.package, a.data_dir))
    print("REPRODUCED: all output hashes identical" if ok else "NOT REPRODUCED: " + ", ".join(diffs))
    return 0 if ok else 1


def _cmd_align(a: argparse.Namespace) -> int:
    from .alignment.core import AlignParams
    from .alignment.matching import ReferenceError_
    from .alignment.pipeline import AlignmentError, align_survey
    from .ingest.importer import default_data_dir

    pkg = _resolve_pkg(a.package, a.data_dir)
    runs = Path(a.runs_dir) if a.runs_dir else (Path(a.data_dir) if a.data_dir else default_data_dir()) / "runs"
    try:
        out = align_survey(
            pkg,
            runs,
            AlignParams(segment_length_m=a.segment_length),
            ingest_run=a.ingest_run,
            reference=a.reference,
            reference_meta=a.reference_meta,
            force=a.force,
        )
    except (AlignmentError, ReferenceError_, FileExistsError) as e:
        print(f"NOT ALIGNED: {e}")
        return 1
    s = json.loads((out / "alignment_summary.json").read_text())
    L = s["lengths_m"]
    print(f"ALIGNED: {out}")
    print(f"  grade: {s['grade']}  (travelled path, not a road centreline)")
    for r in s["grade_reasons"]:
        print(f"  {r}")
    print(
        f"  length raw {L['raw_valid_fixes_geodesic_m']:.1f} m | filtered {L['filtered_geodesic_m']:.1f} m | "
        f"smoothed {L['smoothed_geodesic_m']:.1f} m; {s['segments']} segments of {s['segment_length_m']} m; "
        f"stops {len(s['stops'])}; gaps {len(s['gaps'])}"
    )
    if s.get("reference_match"):
        m = s["reference_match"]
        print(f"  reference: {m['status']}, matched {m['matched_fraction']:.0%}, difference {m['difference_pct']}")
    return 0


def _cmd_verify_alignment(a: argparse.Namespace) -> int:
    from .alignment.pipeline import verify_alignment

    ok, diffs = verify_alignment(a.run_dir, _resolve_pkg(a.package, a.data_dir))
    print("REPRODUCED: all outputs identical (ignoring created_utc)" if ok else "NOT REPRODUCED: " + ", ".join(diffs))
    return 0 if ok else 1


def _store(a) -> Path:
    from .ingest.importer import default_data_dir

    return (Path(a.data_dir) if a.data_dir else default_data_dir()) / "calibrations"


def _cmd_cal_intrinsics(a: argparse.Namespace) -> int:
    from .calibration.intrinsics import Board
    from .calibration.workflow import run_intrinsics

    imgs = (
        sorted(p for p in Path(a.images).iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
        if a.images
        else None
    )
    out = run_intrinsics(
        _store(a),
        Board.parse(a.board, a.square),
        images=imgs,
        video=Path(a.video) if a.video else None,
        every_s=a.every,
        manufacturer=a.manufacturer,
        model=a.model,
        camera_id=a.camera_id,
    )
    r = json.loads((out / "intrinsics_report.json").read_text())
    print(f"CALIBRATED: {out}")
    print(
        f"  {r['width_px']}x{r['height_px']}, RMS {r['rms_px']} px, views {r['views_used']} (rejected {len(r['views_rejected'])}), "
        f"coverage {r['coverage_fraction']:.0%}, grade {r['grade']}"
    )
    for x in r["grade_reasons"]:
        print(f"  {x}")
    return 0


def _cmd_cal_mount(a: argparse.Namespace) -> int:
    from .calibration.intrinsics import Board
    from .calibration.workflow import run_mount

    board = Board.parse(a.board, a.square) if a.board else None
    out = run_mount(
        _store(a),
        Path(a.device_cal),
        display_rotation_deg=a.display_rotation,
        board=board,
        ground_image=Path(a.ground_image) if a.ground_image else None,
        scale_image=Path(a.scale_image) if a.scale_image else None,
        tape_height_m=a.tape_height,
        rest_package=Path(a.rest_package) if a.rest_package else None,
        lateral_offset_m=a.lateral_offset,
    )
    m = json.loads((out / "mount_calibration.json").read_text())
    print(f"MOUNT CALIBRATED: {out}")
    print(
        f"  height {m['height_m']} m ({m['height_method']}), pitch {m['pitch_deg']} deg, roll {m['roll_deg']} deg "
        f"({m['orientation_method']}), scale verified: {m['scale_verified']}, grade {m['grade']}"
    )
    for x in m["grade_reasons"] + m["notes"]:
        print(f"  {x}")
    return 0


def _cmd_project(a: argparse.Namespace) -> int:
    from .calibration.workflow import load_projector

    gp, _ = load_projector(Path(a.device_cal), Path(a.mount_cal))
    r = gp.project(a.u, a.v, slope_deg=a.slope, roll_deg=a.roll, pitch_deg=a.pitch)
    print(json.dumps(r.__dict__, indent=2))
    return 0 if r.status == "ok" else 1


def _cmd_orientation(a: argparse.Namespace) -> int:
    from .calibration.survey import orient_survey
    from .ingest.importer import default_data_dir

    pkg = _resolve_pkg(a.package, a.data_dir)
    runs = Path(a.runs_dir) if a.runs_dir else (Path(a.data_dir) if a.data_dir else default_data_dir()) / "runs"
    out = orient_survey(pkg, runs, Path(a.mount_cal), force=a.force)
    s = json.loads((out / "orientation_summary.json").read_text())
    print(
        f"ORIENTATION: {out}\n  projection allowed for {s['projection_allowed_fraction']:.0%} of samples; "
        f"|pitch dev| p95 {s['pitch_deviation_deg']['p95']} deg; |road roll| p95 {s['road_roll_deg']['p95']} deg"
    )
    return 0


def _ddir(a) -> Path:
    from .ingest.importer import default_data_dir

    return Path(a.data_dir) if a.data_dir else default_data_dir()


def _cmd_damage(a: argparse.Namespace) -> int:
    from .damage import registry as R

    root = _ddir(a)
    ds = root / "datasets" / "rdd2022"
    models = root / "models"
    if a.what == "prepare":
        idx = R.prepare_dataset(ds / "raw", ds, a.countries)
        s = json.loads((ds / "index_summary.json").read_text())
        print(
            f"PREPARED: {idx}\n"
            + json.dumps({k: s[k] for k in ("images", "by_country", "issues", "leakage_audit")}, indent=1)
        )
    elif a.what == "train":
        from .damage.model import TrainConfig

        cfg = TrainConfig(
            epochs=a.epochs,
            max_train_images=a.max_images or None,
            max_minutes=a.max_minutes,
            min_size=a.min_size,
            max_size=a.max_size,
            countries=tuple(a.countries),
            lr=a.lr,
            batch_size=a.batch_size,
            num_workers=a.workers,
            device=a.device,
            backbone=a.backbone,
            amp=a.amp,
            train_min_sizes=tuple(a.train_min_sizes or ()),
            scale_crop_p=a.scale_crop_p,
            motion_blur_p=a.motion_blur_p,
            noise_p=a.noise_p,
            val_every_epoch=a.val_every_epoch,
            warmup_iters=a.warmup_iters,
        )
        out = R.train_model(ds / "index.jsonl", models, cfg)
        print(f"TRAINED: {out}")
    elif a.what == "evaluate":
        R.evaluate_model(
            models / a.model_id,
            ds / "index.jsonl",
            a.split,
            countries=a.countries or None,
            max_images=a.max_images,
            tag=a.tag,
            device=a.device,
        )
    elif a.what == "detect":
        pkg = _resolve_pkg(a.package, a.data_dir)
        out = R.detect_survey(pkg, Path(a.ingest_run), models / a.model_id, root / "runs", force=a.force)
        print(f"DETECTED: {out}\n" + (out / "detection_summary.json").read_text())
    return 0


def _cmd_assets(a: argparse.Namespace) -> int:
    from .assets import labelling as L
    from .assets import pipeline as P
    from .assets.taxonomy import CATEGORIES, support_levels

    root = _ddir(a)
    ds = root / "datasets" / "assets"
    models = root / "models"
    if a.what == "taxonomy":
        cards = [json.loads(p.read_text()) for p in models.glob("assetfrcnn-*/model_card.json")]
        lv = support_levels(cards)
        for c in CATEGORIES:
            print(f"{c.key:20s} {lv[c.key]['level']:12s} {c.annotate_as:8s} external: {c.external_coverage}")
    elif a.what == "export-labels":
        t = L.export_task(
            _resolve_pkg(a.package, a.data_dir), Path(a.ingest_run), root / "labelling", a.route, every_n=a.every
        )
        print(f"EXPORTED: {t} ({len(json.loads((t / 'manifest.json').read_text())['frames'])} frames)")
    elif a.what == "import-labels":
        r = L.import_task(Path(a.task), Path(a.xml), ds, mode=a.mode, labeller=a.labeller)
        print(json.dumps(r, indent=1))
        return 0 if r["status"] == "imported" else 1
    elif a.what == "build-index":
        idx = L.build_index(ds)
        print(f"INDEX: {idx}\n" + (ds / "index_summary.json").read_text())
    elif a.what == "train":
        from .damage.model import TrainConfig

        cfg = TrainConfig(
            epochs=a.epochs,
            max_train_images=None,
            max_minutes=a.max_minutes,
            min_size=a.min_size,
            max_size=a.max_size,
            lr=a.lr,
            batch_size=a.batch_size,
            num_workers=a.workers,
            device=a.device,
        )
        print(f"TRAINED: {P.train_assets(ds / 'index.jsonl', models, cfg)}")
    elif a.what == "evaluate":
        try:
            r = P.evaluate_assets(models / a.model_id, ds / "index.jsonl", a.split, device=a.device)
        except P.IndependenceError as e:
            print(f"NOT EVALUATED: {e}")
            return 1
        print(json.dumps({k: r[k] for k in ("map50", "micro", "per_class")}, indent=1, default=str))
    elif a.what == "observe":
        out = P.observe_survey(
            _resolve_pkg(a.package, a.data_dir),
            Path(a.ingest_run),
            models / a.model_id,
            root / "runs",
            device=a.device,
            force=a.force,
        )
        print(f"OBSERVED: {out}\n" + (out / "asset_coverage.json").read_text())
    return 0


def _cmd_fuse(a: argparse.Namespace) -> int:
    from .fusion.pipeline import fuse_survey

    root = _ddir(a)
    out = fuse_survey(
        _resolve_pkg(a.package, a.data_dir),
        Path(a.ingest_run),
        Path(a.alignment_run),
        Path(a.device_cal),
        Path(a.mount_cal),
        [Path(x) for x in a.detections],
        root / "runs",
        force=a.force,
    )
    print(f"FUSED: {out}\n" + (out / "fusion_summary.json").read_text())
    return 0


def _cmd_track(a: argparse.Namespace) -> int:
    from .tracking.pipeline import track_survey

    root = _ddir(a)
    out = track_survey(
        _resolve_pkg(a.package, a.data_dir),
        Path(a.ingest_run),
        Path(a.alignment_run),
        Path(a.device_cal),
        Path(a.mount_cal),
        [Path(x) for x in a.detections],
        root / "runs",
        force=a.force,
    )
    print(f"TRACKED: {out}\n" + (out / "tracking_summary.json").read_text())
    return 0


def _cmd_locate(a: argparse.Namespace) -> int:
    from .positioning import validation as V

    if a.what == "run":
        from .positioning.pipeline import locate_survey

        root = _ddir(a)
        out = locate_survey(
            _resolve_pkg(a.package, a.data_dir),
            Path(a.ingest_run),
            Path(a.alignment_run),
            Path(a.device_cal),
            Path(a.mount_cal),
            Path(a.tracking_run),
            root / "runs",
            orientation_run=Path(a.orientation_run) if a.orientation_run else None,
            force=a.force,
        )
        print(f"LOCATED: {out}\n" + (out / "positioning_summary.json").read_text())
    elif a.what == "reference-template":
        print(f"TEMPLATE: {V.write_template(Path(a.out))}")
    elif a.what == "import-references":
        print(f"IMPORTED {len(V.import_references(Path(a.csv), Path(a.out)))} references -> {a.out}")
    elif a.what == "validate":
        rep = V.validate([Path(x) for x in a.runs], Path(a.references), Path(a.out), match_radius_m=a.match_radius_m)
        print(json.dumps(rep, indent=1))
    return 0


def _cmd_motion(a: argparse.Namespace) -> int:
    from .motion.pipeline import motion_survey

    root = _ddir(a)
    out = motion_survey(
        _resolve_pkg(a.package, a.data_dir),
        Path(a.alignment_run),
        root / "runs",
        mount_cal=Path(a.mount_cal) if a.mount_cal else None,
        labels_csv=Path(a.labels) if a.labels else None,
        force=a.force,
    )
    print(f"MOTION: {out}\n" + (out / "motion_summary.json").read_text())
    return 0


def _cmd_hazards(a: argparse.Namespace) -> int:
    from .hazards.fusion import FusionParams
    from .hazards.pipeline import hazard_survey

    root = _ddir(a)
    prm = {
        "multimodal": FusionParams(),
        "camera_only": FusionParams(use_imu=False),
        "imu_only": FusionParams(use_camera=False),
    }[a.mode]
    out = hazard_survey(
        _resolve_pkg(a.package, a.data_dir),
        Path(a.alignment_run),
        root / "runs",
        positioning_run=Path(a.positioning_run) if a.positioning_run else None,
        motion_run=Path(a.motion_run) if a.motion_run else None,
        width_run=Path(a.width_run) if a.width_run else None,
        params=prm,
        force=a.force,
    )
    print(f"HAZARDS: {out}\n" + (out / "hazard_summary.json").read_text())
    return 0


def _cmd_hazards_validate(a: argparse.Namespace) -> int:
    from .hazards.validation import validate

    rep = validate([Path(x) for x in a.runs], Path(a.references), Path(a.out), radius_m=a.radius_m)
    print(json.dumps({k: v for k, v in rep.items()}, indent=1, default=str))
    return 0


def _cmd_assess(a: argparse.Namespace) -> int:
    if a.what == "rules":
        from .assessment.rules import rules_markdown

        Path(a.out).write_text(rules_markdown() + "\n")
        print(f"RULES: {a.out}")
        return 0
    from .assessment.pipeline import assess_survey

    root = _ddir(a)
    out = assess_survey(
        _resolve_pkg(a.package, a.data_dir),
        Path(a.hazards_run),
        root / "runs",
        device_cal=Path(a.device_cal) if a.device_cal else None,
        review_events=Path(a.reviews) if a.reviews else None,
        force=a.force,
    )
    print(f"ASSESSED: {out}\n" + (out / "assessment_summary.json").read_text())
    return 0


def _cmd_evaluate(a: argparse.Namespace) -> int:
    from pathlib import Path

    from .evaluation.suites import run_all

    out = Path(a.out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} exists and is not empty")
    res = run_all(
        out,
        a.quick,
        a.suites.split(",") if a.suites else None,
        Path(a.field) if a.field else None,
        Path(a.damage_model) if a.damage_model else None,
    )
    print(f"EVALUATED: {out} ({len(res['metrics'])} metrics, {len(res['failures'])} failure(s))")
    return 1 if res["failures"] else 0


def _cmd_backend(a: argparse.Namespace) -> int:
    from .backend import cli as B

    if a.what == "migrate":
        return B.migrate_cmd()
    if a.what == "create-user":
        return B.create_user_cmd(a.username, a.role)
    if a.what == "serve":
        return B.serve_cmd(a.host, a.port)
    if a.what == "export":
        return B.export_cmd(a.survey_id, a.format, a.out, a.evidence)
    return B.worker_cmd(a.poll_s, a.once)


def _cmd_width(a: argparse.Namespace) -> int:
    from .width import validation as V

    if a.what == "run":
        from dataclasses import replace

        from .width.pipeline import WidthParams, measure_survey
        from .width.profile import ProfileParams

        root = _ddir(a)
        prm = WidthParams(
            imu_correction=not a.no_imu_correction,
            refine_pitch=not a.no_pitch_refinement,
            profile=replace(ProfileParams(), bin_m=a.bin_m, narrow_threshold_m=a.narrow_threshold_m),
        )
        out = measure_survey(
            _resolve_pkg(a.package, a.data_dir),
            Path(a.ingest_run),
            Path(a.alignment_run),
            Path(a.device_cal),
            Path(a.mount_cal),
            root / "runs",
            orientation_run=Path(a.orientation_run) if a.orientation_run else None,
            occluder_runs=[Path(x) for x in a.occluders],
            params=prm,
            force=a.force,
        )
        print(f"WIDTH: {out}\n" + (out / "width_summary.json").read_text())
    elif a.what == "reference-template":
        print(f"TEMPLATE: {V.write_template(Path(a.out))}")
    elif a.what == "import-references":
        refs = V.import_references(Path(a.csv), Path(a.out))
        print(f"IMPORTED {len(refs)} reference cross-sections -> {a.out}")
    elif a.what == "validate":
        rep = V.validate(
            [Path(x) for x in a.runs],
            Path(a.references),
            Path(a.out),
            match_radius_m=a.match_radius_m,
            exclude_sites=tuple(a.exclude_sites),
        )
        print(json.dumps({k: rep[k] for k in ("what", "coverage", "per_reference", "provisional_target")}, indent=1))
    elif a.what == "simulate":
        from .width.simulate import default_cases, run_case

        res = [run_case(c, seed=s) for c in default_cases(a.frames) for s in range(a.seeds)]
        Path(a.out).write_text(json.dumps(res, indent=1) + "\n")
        print(f"SIMULATED {len(res)} case runs -> {a.out} (SYNTHETIC, not field accuracy)")
    return 0


def _cmd_agents(a) -> int:
    """M21: list the registered agents, discover capabilities, or run the agents on a survey package (file mode)."""
    from .agents import AgentContext, default_registry

    reg = default_registry()
    if a.what == "list":
        print(json.dumps([x.model_dump(mode="json") for x in reg.availability()], indent=1))
        return 0
    if a.what == "discover":
        print(json.dumps(reg.discover(a.capability, a.tool, a.contract), indent=1))
        return 0
    if a.what == "plan":
        from .agents.planner import plan_survey

        p = lambda x: Path(x) if x else None  # noqa: E731
        ctx = AgentContext(package=Path(a.package), runs_dir=Path("."), device_cal=p(a.device_cal),
                           mount_cal=p(a.mount_cal), damage_model_dir=p(a.damage_model), asset_model_dir=p(a.asset_model))  # fmt: skip
        plan = plan_survey(ctx, reg)
        print(json.dumps(plan.model_dump(mode="json"), indent=1))
        return 0
    pkg = Path(a.package)
    runs = Path(a.runs_dir)
    p = lambda x: Path(x) if x else None  # noqa: E731
    ctx = AgentContext(package=pkg, runs_dir=runs, device_cal=p(a.device_cal), mount_cal=p(a.mount_cal),
                       damage_model_dir=p(a.damage_model), asset_model_dir=p(a.asset_model),
                       review_events=p(a.review_events), params={"sample_interval_s": a.sample_interval})  # fmt: skip
    res = reg.get("master_survey_orchestrator").execute(ctx, ctx.params)
    out = runs / (ctx.survey_id or "unknown") / "agents" / f"{res.task_id}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for r in (*ctx.results.values(),):
            f.write(r.model_dump_json() + "\n")
    print(json.dumps({"orchestrator": res.state.value, "survey_result": res.details.get("result_state"),
                      "states": res.details.get("states"), "results": str(out)},
                     indent=1))  # fmt: skip
    return 0 if res.state.value != "FAILED" else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="margatlas")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="validate a survey package directory")
    v.add_argument("package")
    v.add_argument("--json", action="store_true", help="print the full JSON report")
    v.add_argument("--report", help="also write the JSON report to this path (outside the package)")
    v.add_argument("--no-video-probe", action="store_true")
    v.set_defaults(fn=_cmd_validate)

    r = sub.add_parser("records", help="validate JSON Lines files of contract records")
    r.add_argument("files", nargs="+")
    r.set_defaults(fn=_cmd_records)

    s = sub.add_parser("schemas", help="export or check JSON Schemas")
    s.add_argument("action", choices=["export", "check"])
    s.add_argument("--out", default=str(Path(__file__).resolve().parents[3] / "schemas"))
    s.set_defaults(fn=lambda a: _cmd_schemas(argparse.Namespace(out=a.out, check=a.action == "check")))

    y = sub.add_parser("synth", help="write a SYNTHETIC test package")
    y.add_argument("out")
    y.add_argument("--seed", type=int, default=7)
    y.add_argument("--duration", type=float, default=40.0)
    y.add_argument("--video", action="store_true")
    y.set_defaults(fn=_cmd_synth)

    im = sub.add_parser("import", help="validate and import a package (dir or .zip) into the local data store")
    im.add_argument("source")
    im.add_argument("--data-dir", help="default: $MARGATLAS_DATA_DIR or ~/margatlas-data")
    im.set_defaults(fn=_cmd_import)

    pr = sub.add_parser("process", help="M03: synchronise timestamps, associate sensors, assess quality")
    pr.add_argument("package", help="package directory or imported survey id")
    pr.add_argument("--data-dir")
    pr.add_argument("--runs-dir", help="default: <data-dir>/runs")
    pr.add_argument("--sample-interval", type=float, default=1.0, help="seconds between extracted frames")
    pr.add_argument("--no-frames", action="store_true", help="compute frame quality but do not save JPEGs")
    pr.add_argument("--force", action="store_true", help="overwrite an existing identical run")
    pr.set_defaults(fn=_cmd_process)

    vr = sub.add_parser("verify-run", help="re-run a processing run and compare output hashes")
    vr.add_argument("run_dir")
    vr.add_argument("package")
    vr.add_argument("--data-dir")
    vr.set_defaults(fn=_cmd_verify_run)

    al = sub.add_parser("align", help="M04: travelled path, length, chainage and segments from GNSS")
    al.add_argument("package", help="package directory or imported survey id")
    al.add_argument("--data-dir")
    al.add_argument("--runs-dir")
    al.add_argument("--ingest-run", help="M03 run directory (default: the single ingest run of this survey)")
    al.add_argument("--segment-length", type=float, default=100.0)
    al.add_argument("--reference", help="authorised reference centreline (GeoJSON/GPKG), optional")
    al.add_argument("--reference-meta", help="JSON: source, licence, authorised, verified, date")
    al.add_argument("--force", action="store_true")
    al.set_defaults(fn=_cmd_align)

    va = sub.add_parser("verify-alignment", help="re-run an alignment run and compare outputs")
    va.add_argument("run_dir")
    va.add_argument("package")
    va.add_argument("--data-dir")
    va.set_defaults(fn=_cmd_verify_alignment)

    cal = sub.add_parser("calibrate", help="M05: camera intrinsics and mount calibration (offline)")
    csub = cal.add_subparsers(dest="what", required=True)
    ci = csub.add_parser("intrinsics", help="checkerboard intrinsic calibration from images or a calibration video")
    g = ci.add_mutually_exclusive_group(required=True)
    g.add_argument("--images", help="directory of PNG/JPEG frames")
    g.add_argument("--video", help="calibration video recorded at the survey resolution")
    ci.add_argument("--every", type=float, default=0.5, help="seconds between video frames")
    ci.add_argument("--board", required=True, help="inner corners, e.g. 9x6")
    ci.add_argument("--square", type=float, required=True, help="square size in metres")
    ci.add_argument("--manufacturer", default="unknown")
    ci.add_argument("--model", default="unknown")
    ci.add_argument("--camera-id", default="back")
    ci.add_argument("--data-dir")
    ci.set_defaults(fn=_cmd_cal_intrinsics)
    cm = csub.add_parser(
        "mount", help="stationary mount calibration (ground board PnP, tape height, IMU rest, scale check)"
    )
    cm.add_argument("--device-cal", required=True, help="calibration dir or device_calibration.json")
    cm.add_argument("--display-rotation", type=int, default=90, choices=[0, 90, 180, 270])
    cm.add_argument("--board")
    cm.add_argument("--square", type=float)
    cm.add_argument("--ground-image", help="board lying flat on the road, rows pointing forward")
    cm.add_argument("--scale-image", help="board moved to another place on the road (independent scale check)")
    cm.add_argument("--tape-height", type=float, help="measured camera height above the road (m)")
    cm.add_argument("--rest-package", help="stationary survey package for the IMU reference attitude")
    cm.add_argument("--lateral-offset", type=float, default=0.0, help="camera offset left of vehicle centreline (m)")
    cm.add_argument("--data-dir")
    cm.set_defaults(fn=_cmd_cal_mount)

    pj = sub.add_parser("project", help="M05: project one pixel onto the road plane (vehicle frame)")
    pj.add_argument("--device-cal", required=True)
    pj.add_argument("--mount-cal", required=True)
    pj.add_argument("u", type=float)
    pj.add_argument("v", type=float)
    pj.add_argument("--slope", type=float)
    pj.add_argument("--roll", type=float)
    pj.add_argument("--pitch", type=float)
    pj.set_defaults(fn=_cmd_project)

    ori = sub.add_parser("orientation", help="M05: IMU orientation + projection eligibility for a survey")
    ori.add_argument("package")
    ori.add_argument("--mount-cal", required=True)
    ori.add_argument("--data-dir")
    ori.add_argument("--runs-dir")
    ori.add_argument("--force", action="store_true")
    ori.set_defaults(fn=_cmd_orientation)

    dm = sub.add_parser("damage", help="M06: road-damage dataset, CPU training, evaluation, frame detection")
    dsub = dm.add_subparsers(dest="what", required=True)
    countries = ["India", "Czech", "China_MotorBike"]
    d1 = dsub.add_parser("prepare")
    d1.add_argument("--countries", nargs="+", default=countries)
    d2 = dsub.add_parser("train")
    d2.add_argument("--countries", nargs="+", default=countries)
    d2.add_argument("--epochs", type=int, default=3)
    d2.add_argument("--max-images", type=int, default=3000)
    d2.add_argument("--max-minutes", type=float, default=90)
    d2.add_argument("--min-size", type=int, default=416)
    d2.add_argument("--max-size", type=int, default=736)
    d2.add_argument("--lr", type=float, default=0.01)
    d2.add_argument("--batch-size", type=int, default=4)
    d2.add_argument("--workers", type=int, default=2)
    d2.add_argument("--device", choices=["cpu", "cuda"], default="cpu", help="cuda only when GPU use is allowed")
    d2.add_argument(
        "--backbone", choices=["mobilenet_v3_large_fpn", "resnet50_fpn_v2"], default="mobilenet_v3_large_fpn"
    )
    d2.add_argument("--amp", action="store_true", help="mixed precision (CUDA)")
    d2.add_argument("--train-min-sizes", type=int, nargs="*", help="multi-scale training sizes (shorter side)")
    d2.add_argument("--scale-crop-p", type=float, default=0.0)
    d2.add_argument("--motion-blur-p", type=float, default=0.0)
    d2.add_argument("--noise-p", type=float, default=0.0)
    d2.add_argument("--val-every-epoch", action="store_true", help="select the best epoch on a fixed validation sample")
    d2.add_argument("--warmup-iters", type=int, default=200)
    d3 = dsub.add_parser("evaluate")
    d3.add_argument("model_id")
    d3.add_argument("--split", choices=["val", "test"], required=True)
    d3.add_argument("--countries", nargs="*")
    d3.add_argument("--max-images", type=int)
    d3.add_argument("--tag")
    d3.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    d4 = dsub.add_parser("detect")
    d4.add_argument("model_id")
    d4.add_argument("package")
    d4.add_argument("--ingest-run", required=True)
    d4.add_argument("--force", action="store_true")
    for d in (d1, d2, d3, d4):
        d.add_argument("--data-dir")
    dm.set_defaults(fn=_cmd_damage)

    asp = sub.add_parser("assets", help="M07: roadside asset taxonomy, labelling, training, evaluation, observation")
    asub = asp.add_subparsers(dest="what", required=True)
    a0 = asub.add_parser("taxonomy")
    a1 = asub.add_parser("export-labels")
    a1.add_argument("package")
    a1.add_argument("--ingest-run", required=True)
    a1.add_argument("--route", required=True, help="route id (same id for repeated surveys of the same road)")
    a1.add_argument("--every", type=int, default=1)
    a2 = asub.add_parser("import-labels")
    a2.add_argument("task")
    a2.add_argument("xml", help="CVAT for images 1.1 annotations.xml")
    a2.add_argument("--mode", choices=["from_scratch", "model_assisted"], required=True)
    a2.add_argument("--labeller", required=True, help="pseudonymous labeller code")
    a3 = asub.add_parser("build-index")
    a4 = asub.add_parser("train")
    a4.add_argument("--epochs", type=int, default=12)
    a4.add_argument("--max-minutes", type=float, default=150)
    a4.add_argument("--min-size", type=int, default=720)
    a4.add_argument("--max-size", type=int, default=1280)
    a4.add_argument("--lr", type=float, default=0.005)
    a4.add_argument("--batch-size", type=int, default=4)
    a4.add_argument("--workers", type=int, default=4)
    a5 = asub.add_parser("evaluate")
    a5.add_argument("model_id")
    a5.add_argument("--split", choices=["val", "test"], required=True)
    a6 = asub.add_parser("observe")
    a6.add_argument("model_id")
    a6.add_argument("package")
    a6.add_argument("--ingest-run", required=True)
    a6.add_argument("--force", action="store_true")
    for x in (a0, a1, a2, a3, a4, a5, a6):
        x.add_argument("--data-dir")
    for x in (a4, a5, a6):
        x.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    asp.set_defaults(fn=_cmd_assets)

    fu = sub.add_parser("fuse", help="M08: geolocate detections (offset-aware) and fuse them into object observations")
    fu.add_argument("package")
    fu.add_argument("--ingest-run", required=True)
    fu.add_argument("--alignment-run", required=True)
    fu.add_argument("--device-cal", required=True)
    fu.add_argument("--mount-cal", required=True)
    fu.add_argument("--detections", nargs="+", required=True, help="M06 damage and/or M07 asset run directories")
    fu.add_argument("--data-dir")
    fu.add_argument("--force", action="store_true")
    fu.set_defaults(fn=_cmd_fuse)

    tk = sub.add_parser("track", help="M09: multi-frame tracking and duplicate removal of M06/M07 detections")
    tk.add_argument("package")
    tk.add_argument("--ingest-run", required=True)
    tk.add_argument("--alignment-run", required=True)
    tk.add_argument("--device-cal", required=True)
    tk.add_argument("--mount-cal", required=True)
    tk.add_argument("--detections", nargs="+", required=True, help="M06 damage and/or M07 asset run directories")
    tk.add_argument("--data-dir")
    tk.add_argument("--force", action="store_true")
    tk.set_defaults(fn=_cmd_track)

    lc = sub.add_parser("locate", help="M10: GNSS+IMU pose fusion and offset-corrected geolocation of M09 tracks")
    lsub = lc.add_subparsers(dest="what", required=True)
    l1 = lsub.add_parser("run")
    l1.add_argument("package")
    l1.add_argument("--ingest-run", required=True)
    l1.add_argument("--alignment-run", required=True)
    l1.add_argument("--device-cal", required=True)
    l1.add_argument("--mount-cal", required=True)
    l1.add_argument("--tracking-run", required=True, help="M09 tracking run")
    l1.add_argument("--orientation-run", help="M05 orientation run (camera pitch/roll per frame)")
    l1.add_argument("--data-dir")
    l1.add_argument("--force", action="store_true")
    l2 = lsub.add_parser("reference-template")
    l2.add_argument("out")
    l3 = lsub.add_parser("import-references")
    l3.add_argument("csv")
    l3.add_argument("--out", required=True)
    l4 = lsub.add_parser("validate")
    l4.add_argument("--runs", nargs="+", required=True)
    l4.add_argument("--references", required=True)
    l4.add_argument("--out", required=True)
    l4.add_argument("--match-radius-m", type=float, default=10.0)
    lc.set_defaults(fn=_cmd_locate)

    mo = sub.add_parser("motion", help="M11: road-surface motion and vibration evidence (smartphone IMU, not IRI)")
    mo.add_argument("package")
    mo.add_argument("--alignment-run", required=True)
    mo.add_argument("--mount-cal", help="M05 mount calibration (device -> vehicle axes)")
    mo.add_argument("--labels", help="independently labelled motion events (CNN-GRU readiness check only)")
    mo.add_argument("--data-dir")
    mo.add_argument("--force", action="store_true")
    mo.set_defaults(fn=_cmd_motion)

    hz = sub.add_parser("hazards", help="M12: multimodal hazard evidence fusion -> HazardRecord")
    hz.add_argument("package")
    hz.add_argument("--alignment-run", required=True)
    hz.add_argument("--positioning-run", help="M10 run (camera evidence)")
    hz.add_argument("--motion-run", help="M11 run (IMU evidence)")
    hz.add_argument("--width-run", help="M08 run (geometry)")
    hz.add_argument("--mode", choices=["multimodal", "camera_only", "imu_only"], default="multimodal")
    hz.add_argument("--data-dir")
    hz.add_argument("--force", action="store_true")
    hz.set_defaults(fn=_cmd_hazards)
    hv = sub.add_parser("hazards-validate", help="M12 ablation: score hazard runs against the same references")
    hv.add_argument("--runs", nargs="+", required=True)
    hv.add_argument("--references", required=True, help="ObjectReference JSONL (margatlas locate import-references)")
    hv.add_argument("--out", required=True)
    hv.add_argument("--radius-m", type=float, default=10.0)
    hv.set_defaults(fn=_cmd_hazards_validate)

    asx = sub.add_parser("assess", help="M13: hazard assessment and intervention recommendations (engineer review)")
    asub = asx.add_subparsers(dest="what", required=True)
    a1 = asub.add_parser("run")
    a1.add_argument("package")
    a1.add_argument("--hazards-run", required=True)
    a1.add_argument("--device-cal", help="for pothole size (focal length)")
    a1.add_argument("--reviews", help="ReviewEvent JSONL (engineer decisions)")
    a1.add_argument("--data-dir")
    a1.add_argument("--force", action="store_true")
    a2 = asub.add_parser("rules", help="write the decision-rule table as Markdown")
    a2.add_argument("out")
    asx.set_defaults(fn=_cmd_assess)

    ev = sub.add_parser("evaluate", help="M18: reproducible evaluation run (metrics, ablations, system performance)")
    ev.add_argument("--out", required=True, help="new output directory (results.json, REPORT.md, artefacts/)")
    ev.add_argument("--quick", action="store_true", help="fewer seeds / frames (smoke run; not for reporting)")
    ev.add_argument(
        "--suites",
        help="comma-separated subset of: "
        + "computer_vision,road_geometry,geolocation,hazard_fusion,ablations,system_performance,field",
    )
    ev.add_argument("--field", help="pilot-survey validation config (JSON), see docs/EVALUATION.md")
    ev.add_argument("--damage-model", help="model directory for the CPU detection latency measurement")
    ev.set_defaults(fn=_cmd_evaluate)

    be = sub.add_parser("backend", help="M14: API server, worker and database (MARGATLAS_* environment)")
    bsub = be.add_subparsers(dest="what", required=True)
    bsub.add_parser("migrate")
    b2 = bsub.add_parser("create-user")
    b2.add_argument("username")
    b2.add_argument("--role", required=True, choices=["admin", "engineer", "analyst", "surveyor", "viewer"])
    b3 = bsub.add_parser("serve")
    b3.add_argument("--host", default="127.0.0.1")
    b3.add_argument("--port", type=int, default=8000)
    b4 = bsub.add_parser("worker")
    b4.add_argument("--poll-s", type=float, default=5.0)
    b4.add_argument("--once", action="store_true")
    b5 = bsub.add_parser("export", help="M16: GeoJSON / KML / KMZ export or HTML / PDF report from the database")
    b5.add_argument("survey_id")
    b5.add_argument("--format", required=True, choices=["geojson", "kml", "kmz", "html", "pdf"])
    b5.add_argument("--out", required=True, help="output file or directory")
    b5.add_argument("--evidence", action="store_true", help="bundle evidence / photographs (unredacted imagery)")
    be.set_defaults(fn=_cmd_backend)

    wd = sub.add_parser("width", help="M08: carriageway width measurement, profile, narrow sections, field validation")
    wsub = wd.add_subparsers(dest="what", required=True)
    w1 = wsub.add_parser("run", help="measure carriageway width along a survey")
    w1.add_argument("package")
    w1.add_argument("--ingest-run", required=True)
    w1.add_argument("--alignment-run", required=True)
    w1.add_argument("--device-cal", required=True)
    w1.add_argument("--mount-cal", required=True)
    w1.add_argument("--orientation-run", help="M05 orientation run of this package (IMU pitch/roll correction)")
    w1.add_argument("--no-imu-correction", action="store_true", help="static mount only (flagged, larger sigma)")
    w1.add_argument("--no-pitch-refinement", action="store_true", help="disable parallel-edge pitch refinement")
    w1.add_argument("--occluders", nargs="*", default=[], help="detection runs whose vehicle/person boxes occlude")
    w1.add_argument("--bin-m", type=float, default=10.0)
    w1.add_argument("--narrow-threshold-m", type=float, default=5.5)
    w1.add_argument("--data-dir")
    w1.add_argument("--force", action="store_true")
    w2 = wsub.add_parser("reference-template", help="write the field reference CSV template")
    w2.add_argument("out")
    w3 = wsub.add_parser("import-references", help="validate + import field reference CSV (all-or-nothing)")
    w3.add_argument("csv")
    w3.add_argument("--out", required=True)
    w4 = wsub.add_parser("validate", help="compare width runs with imported field references")
    w4.add_argument("--runs", nargs="+", required=True)
    w4.add_argument("--references", required=True)
    w4.add_argument("--out", required=True)
    w4.add_argument("--match-radius-m", type=float, default=3.0)
    w4.add_argument("--exclude-sites", nargs="*", default=[], help="sites used for tuning (must not be scored)")
    w5 = wsub.add_parser("simulate", help="SYNTHETIC orientation evaluation (not field accuracy)")
    w5.add_argument("--out", required=True)
    w5.add_argument("--frames", type=int, default=30)
    w5.add_argument("--seeds", type=int, default=1)
    wd.set_defaults(fn=_cmd_width)

    ag = sub.add_parser("agents", help="M21: agent registry, capability discovery, agent run on a package")
    agsub = ag.add_subparsers(dest="what", required=True)
    agsub.add_parser("list", help="agents, versions, tool availability on this machine, required configuration")
    g2 = agsub.add_parser("discover", help="capabilities (filter by capability, tool or output contract)")
    g2.add_argument("--capability")
    g2.add_argument("--tool")
    g2.add_argument("--contract")
    g4 = agsub.add_parser("plan", help="M22: inspect a package and print the deterministic execution plan")
    g4.add_argument("package")
    g4.add_argument("--device-cal")
    g4.add_argument("--mount-cal")
    g4.add_argument("--damage-model")
    g4.add_argument("--asset-model")
    g3 = agsub.add_parser("run", help="run the Master Survey Orchestrator on a package (file-based agents)")
    g3.add_argument("package")
    g3.add_argument("--runs-dir", required=True)
    g3.add_argument("--device-cal")
    g3.add_argument("--mount-cal")
    g3.add_argument("--damage-model", help="damage model directory (chosen by the engineer)")
    g3.add_argument("--asset-model")
    g3.add_argument("--review-events")
    g3.add_argument("--sample-interval", type=float, default=0.5)
    ag.set_defaults(fn=_cmd_agents)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
