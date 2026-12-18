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

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
