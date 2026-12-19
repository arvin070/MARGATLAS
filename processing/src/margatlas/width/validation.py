"""Physical field validation of M08 widths against independently measured carriageway widths.

Workflow (docs/WIDTH_VALIDATION.md): a field team measures marked cross-sections with a tape / wheel / laser /
total station, without seeing M08 output, records them in the CSV template; ``import_references`` validates the
CSV strictly (nothing is imported if any row is invalid); surveys are driven over the sites with one or more mount
configurations and processed by M08; ``validate`` matches each reference to the valid cross-sections whose centre
lies within ``match_radius_m`` of the reference centre and reports MAE, RMSE, bias, coverage, uncertainty
calibration and a breakdown by camera orientation and by run (mount configuration), with cluster-bootstrap (by
site) confidence intervals. References must never be used to tune M08 parameters on the same sites
(``exclude_sites`` removes sites used for tuning).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .. import __version__
from ..alignment.geo import Projector, utm_epsg_for
from ..contracts.common import derived_id
from ..contracts.derived import WidthSample
from ..contracts.width import WidthReference
from ..fusion.geoloc import PoseTrack

REF_COLUMNS = [
    "site_id",
    "cross_section_label",
    "lat_deg",
    "lon_deg",
    "position_sigma_m",
    "road_bearing_deg",
    "reading_1_m",
    "reading_2_m",
    "reading_3_m",
    "instrument",
    "instrument_sigma_m",
    "edge_definition",
    "measured_utc",
    "measured_by_role",
    "independent_of_capture",
    "notes",
]
INSTRUMENT_SIGMA_M = {
    "steel_tape": 0.01,
    "measuring_wheel": 0.05,
    "laser_distance_meter": 0.005,
    "total_station": 0.01,
    "gnss_rtk": 0.03,
}
EXAMPLE_PREFIX = "EXAMPLE"


def write_template(path: Path) -> Path:
    path = Path(path)
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(REF_COLUMNS)
        w.writerow(
            [
                "EXAMPLE_site01",
                "CS-01",
                "13.0000000",
                "80.2000000",
                "0.5",
                "90",
                "6.98",
                "7.01",
                "",
                "steel_tape",
                "",
                "carriageway_edge_line_outer",
                "2027-01-10T04:30:00Z",
                "surveyor-A",
                "true",
                "EXAMPLE ROW - delete before import; rows whose site_id starts with EXAMPLE are refused",
            ]
        )
    return path


def _f(v: str, name: str, errs: list[str], required: bool = True) -> float | None:
    v = (v or "").strip()
    if not v:
        if required:
            errs.append(f"{name} is required")
        return None
    try:
        x = float(v)
    except ValueError:
        errs.append(f"{name} is not a number: {v!r}")
        return None
    if not math.isfinite(x):
        errs.append(f"{name} is not finite")
        return None
    return x


def import_references(csv_path: Path, out_jsonl: Path, *, synthetic: bool = False) -> list[WidthReference]:
    """Parse and validate the reference CSV. Raises ValueError listing every problem; writes nothing on error."""
    csv_path = Path(csv_path)
    raw = csv_path.read_bytes()
    src = "run_" + "REF" + hashlib.sha256(raw).hexdigest()[:20].upper()
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    if not rows:
        raise ValueError(f"{csv_path}: no reference rows")
    missing = [c for c in REF_COLUMNS if c not in rows[0]]
    if missing:
        raise ValueError(f"{csv_path}: missing columns {missing}")
    problems, refs, seen = [], [], set()
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for k, r in enumerate(rows, start=2):
        errs: list[str] = []
        site = (r["site_id"] or "").strip()
        if site.upper().startswith(EXAMPLE_PREFIX):
            errs.append("example row (site_id starts with EXAMPLE) must be deleted")
        lat = _f(r["lat_deg"], "lat_deg", errs)
        lon = _f(r["lon_deg"], "lon_deg", errs)
        if lat is not None and not -90 <= lat <= 90:
            errs.append("lat_deg out of range")
        if lon is not None and not -180 <= lon <= 180:
            errs.append("lon_deg out of range")
        psig = _f(r["position_sigma_m"], "position_sigma_m", errs)
        bearing = _f(r["road_bearing_deg"], "road_bearing_deg", errs, required=False)
        reads = [
            _f(r[c], c, errs, required=(c == "reading_1_m")) for c in ("reading_1_m", "reading_2_m", "reading_3_m")
        ]
        reads = [x for x in reads if x is not None]
        inst = (r["instrument"] or "").strip()
        if inst not in INSTRUMENT_SIGMA_M:
            errs.append(f"instrument must be one of {sorted(INSTRUMENT_SIGMA_M)}")
        isig = _f(r["instrument_sigma_m"], "instrument_sigma_m", errs, required=False)
        if (r["independent_of_capture"] or "").strip().lower() != "true":
            errs.append("independent_of_capture must be true (measurer must not have used M08 output)")
        label = (r["cross_section_label"] or "").strip()
        if (site, label) in seen:
            errs.append(f"duplicate cross-section {site}/{label}")
        seen.add((site, label))
        if not errs:
            mean = float(np.mean(reads))
            isig = isig if isig is not None else INSTRUMENT_SIGMA_M[inst]
            rep = float(np.std(reads, ddof=1) / math.sqrt(len(reads))) if len(reads) > 1 else 0.0
            try:
                refs.append(
                    WidthReference(
                        width_reference_id=derived_id("wref", src, site, label),
                        site_id=site,
                        cross_section_label=label,
                        position={"type": "Point", "coordinates": [lon, lat]},
                        position_uncertainty={
                            "value": psig,
                            "unit": "m",
                            "kind": "std_dev",
                            "confidence_level": 0.68,
                            "method": "field GNSS / surveyed marker (as recorded)",
                        },
                        road_bearing_deg=bearing,
                        width_m=round(mean, 4),
                        width_uncertainty={
                            "value": round(math.hypot(isig, rep), 4),
                            "unit": "m",
                            "kind": "std_dev",
                            "confidence_level": 0.68,
                            "method": f"instrument sigma {isig} m (+) repeat spread / sqrt(n), n={len(reads)}",
                        },
                        repeats_m=[round(x, 4) for x in reads],
                        instrument=inst,
                        edge_definition=(r["edge_definition"] or "").strip(),
                        measured_utc=(r["measured_utc"] or "").strip(),
                        measured_by_role=(r["measured_by_role"] or "").strip(),
                        independent_of_capture=True,
                        notes=(r["notes"] or "").strip() or None,
                        provenance={
                            "data_status": "synthetic" if synthetic else "recorded",
                            "producer_module": "processing.width.validation",
                            "producer_version": __version__,
                            "algorithm": "reference_csv_import",
                            "created_utc": now,
                        },
                    )
                )
            except Exception as e:  # pydantic validation of the record
                errs.append(str(e).replace("\n", " ")[:400])
        if errs:
            problems.append(f"row {k}: " + "; ".join(errs))
    if problems:
        raise ValueError(f"{csv_path}: {len(problems)} invalid row(s), nothing imported:\n" + "\n".join(problems))
    Path(out_jsonl).write_text("".join(x.model_dump_json() + "\n" for x in refs))
    return refs


def _stats(e: np.ndarray) -> dict:
    if len(e) == 0:
        return {
            "n": 0,
            "mae_m": None,
            "rmse_m": None,
            "bias_m": None,
            "median_abs_m": None,
            "p90_abs_m": None,
            "max_abs_m": None,
        }
    a = np.abs(e)
    return {
        "n": int(len(e)),
        "mae_m": round(float(a.mean()), 4),
        "rmse_m": round(float(np.sqrt(np.mean(e * e))), 4),
        "bias_m": round(float(e.mean()), 4),
        "median_abs_m": round(float(np.median(a)), 4),
        "p90_abs_m": round(float(np.percentile(a, 90)), 4),
        "max_abs_m": round(float(a.max()), 4),
    }


def _cluster_bootstrap(errs: np.ndarray, sites: list[str], n: int, seed: int) -> dict | None:
    us = sorted(set(sites))
    if len(us) < 3:
        return None
    rng = np.random.default_rng(seed)
    idx = {s: np.where(np.array(sites) == s)[0] for s in us}
    maes, rmses = [], []
    for _ in range(n):
        pick = np.concatenate([idx[s] for s in rng.choice(us, len(us), replace=True)])
        e = errs[pick]
        maes.append(np.mean(np.abs(e)))
        rmses.append(np.sqrt(np.mean(e * e)))
    return {
        "mae_m_95ci": [round(float(np.percentile(maes, 2.5)), 4), round(float(np.percentile(maes, 97.5)), 4)],
        "rmse_m_95ci": [round(float(np.percentile(rmses, 2.5)), 4), round(float(np.percentile(rmses, 97.5)), 4)],
        "resampled_unit": "site",
        "replicates": n,
    }


def _roll_bin(r: float) -> str:
    a = abs(r)
    return "0-2" if a < 2 else "2-5" if a < 5 else "5-10" if a < 10 else ">=10"


def validate(
    width_runs: list[Path],
    refs_jsonl: Path,
    out_dir: Path,
    *,
    match_radius_m: float = 3.0,
    traversal_radius_m: float = 12.0,
    target_mae_m: float = 0.30,
    min_refs_for_target: int = 20,
    exclude_sites: tuple[str, ...] = (),
    bootstrap: int = 2000,
    seed: int = 0,
) -> dict:
    refs = [WidthReference.model_validate_json(x) for x in Path(refs_jsonl).read_text().splitlines() if x.strip()]
    refs = [r for r in refs if r.site_id not in set(exclude_sites)]
    if not refs:
        raise ValueError("no reference measurements (after exclusions)")
    lon0, lat0 = refs[0].position.coordinates
    proj = Projector(utm_epsg_for(lon0, lat0))
    re_, rn_ = proj.to_local(
        np.array([r.position.coordinates[0] for r in refs]), np.array([r.position.coordinates[1] for r in refs])
    )
    synthetic = any(r.provenance.data_status.value == "synthetic" for r in refs)
    runs = []
    for run in map(Path, width_runs):
        rec = json.loads((run / "run.json").read_text())
        if rec.get("module") != "processing.width":
            raise ValueError(f"{run} is not an M08 width run")
        summ = json.loads((run / "width_summary.json").read_text())
        synthetic |= summ.get("data_status") == "synthetic"
        ws = [
            WidthSample.model_validate_json(x)
            for x in (run / "width_samples.jsonl").read_text().splitlines()
            if x.strip()
        ]
        ws = [s for s in ws if s.position is not None]
        se, sn = (
            proj.to_local(
                np.array([s.position.coordinates[0] for s in ws]), np.array([s.position.coordinates[1] for s in ws])
            )
            if ws
            else (np.array([]), np.array([]))
        )
        ali = run.parent / rec["inputs"]["alignment_run"]
        path_pts = None
        if (ali / "aligned_gnss.csv").is_file():
            pt = PoseTrack.from_alignment_run(ali)
            lo, la = Projector(pt.epsg).to_wgs84(pt.e, pt.n)
            pe, pn = proj.to_local(lo, la)
            path_pts = np.column_stack([pe, pn])
        runs.append(
            {"run_id": rec["run_id"], "dir": run, "samples": ws, "e": se, "n": sn, "path": path_pts, "summary": summ}
        )
    per_ref, matches = [], []
    for i, r in enumerate(refs):
        traversed = False
        cand = []
        for ru in runs:
            if ru["path"] is not None and len(ru["path"]):
                traversed |= bool(
                    np.min(np.hypot(ru["path"][:, 0] - re_[i], ru["path"][:, 1] - rn_[i])) <= traversal_radius_m
                )
            if not len(ru["samples"]):
                continue
            d = np.hypot(ru["e"] - re_[i], ru["n"] - rn_[i])
            for j in np.where(d <= match_radius_m)[0]:
                s = ru["samples"][j]
                traversed = True
                cand.append((ru["run_id"], s, float(d[j])))
        valid = [(rid, s, d) for rid, s, d in cand if s.width_m is not None]

        def est_of(s, r=r):
            return s.surface_width_m if (r.edge_definition == "paved_surface_edge" and s.surface_width_m) else s.width_m

        for rid, s, d in valid:
            e = est_of(s) - r.width_m
            matches.append(
                {
                    "width_reference_id": r.width_reference_id,
                    "site_id": r.site_id,
                    "cross_section_label": r.cross_section_label,
                    "run_id": rid,
                    "width_sample_id": s.width_sample_id,
                    "distance_m": round(d, 3),
                    "reference_width_m": r.width_m,
                    "estimate_m": round(est_of(s), 4),
                    "error_m": round(e, 4),
                    "sigma_m": s.width_uncertainty.value if s.width_uncertainty else None,
                    "camera_pitch_deg": s.camera_pitch_deg,
                    "camera_roll_deg": s.camera_roll_deg,
                    "station_forward_m": s.station_forward_m,
                    "orientation_source": s.orientation_source,
                }
            )
        est = float(np.median([est_of(s) for _, s, _ in valid])) if valid else None
        per_ref.append(
            {
                "width_reference_id": r.width_reference_id,
                "site_id": r.site_id,
                "cross_section_label": r.cross_section_label,
                "reference_width_m": r.width_m,
                "reference_sigma_m": r.width_uncertainty.value,
                "traversed": traversed,
                "attempted_sections": len(cand),
                "valid_sections": len(valid),
                "estimate_m": None if est is None else round(est, 4),
                "error_m": None if est is None else round(est - r.width_m, 4),
            }
        )
    with_est = [p for p in per_ref if p["estimate_m"] is not None]
    trav = [p for p in per_ref if p["traversed"]]
    e_ref = np.array([p["error_m"] for p in with_est])
    e_meas = np.array([m["error_m"] for m in matches])
    z = np.array([abs(m["error_m"]) / m["sigma_m"] for m in matches if m["sigma_m"]])
    by_pitch, by_roll, by_run = defaultdict(list), defaultdict(list), defaultdict(list)
    for m in matches:
        if m["camera_pitch_deg"] is not None:
            by_pitch[
                f"{2 * math.floor(m['camera_pitch_deg'] / 2):+d}..{2 * math.floor(m['camera_pitch_deg'] / 2) + 2:+d}"
            ].append(m["error_m"])
        if m["camera_roll_deg"] is not None:
            by_roll[_roll_bin(m["camera_roll_deg"])].append(m["error_m"])
        by_run[m["run_id"]].append(m["error_m"])
    n_ok = len(e_ref)
    st = _stats(e_ref)
    ci = _cluster_bootstrap(e_ref, [p["site_id"] for p in with_est], bootstrap, seed) if n_ok else None
    if n_ok < min_refs_for_target:
        tstatus = "insufficient_references"
    elif st["mae_m"] <= target_mae_m and ci and ci["mae_m_95ci"][1] <= target_mae_m:
        tstatus = "met_on_this_validation_set (95% CI upper bound within target)"
    elif st["mae_m"] <= target_mae_m:
        tstatus = "point_estimate_within_target_but_ci_exceeds_it"
    else:
        tstatus = "not_met"
    report = {
        "what": "M08 carriageway width vs independent field references"
        + (" - SYNTHETIC inputs: NOT a field validation" if synthetic else ""),
        "data_status": "synthetic" if synthetic else "field",
        "created_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "runs": [
            {
                "run_id": ru["run_id"],
                "orientation": ru["summary"].get("orientation"),
                "pitch_refinement": ru["summary"].get("pitch_refinement"),
                "coverage_cross_sections": ru["summary"].get("coverage_cross_sections"),
                "per_measurement": _stats(np.array(by_run.get(ru["run_id"], []))),
            }
            for ru in runs
        ],
        "references": len(refs),
        "excluded_sites": list(exclude_sites),
        "references_traversed": len(trav),
        "references_with_valid_estimate": n_ok,
        "coverage": round(n_ok / len(trav), 4) if trav else 0.0,
        "per_reference": st,
        "per_reference_bootstrap": ci,
        "per_measurement": _stats(e_meas),
        "uncertainty_calibration": {
            "fraction_within_1sigma": round(float(np.mean(z <= 1)), 3) if len(z) else None,
            "fraction_within_2sigma": round(float(np.mean(z <= 2)), 3) if len(z) else None,
            "nominal": [0.683, 0.954],
        },
        "by_camera_pitch_deg": {k: _stats(np.array(v)) for k, v in sorted(by_pitch.items())},
        "by_camera_abs_roll_deg": {k: _stats(np.array(v)) for k, v in sorted(by_roll.items())},
        "provisional_target": {
            "mae_m": target_mae_m,
            "status": tstatus,
            "min_references": min_refs_for_target,
            "note": "provisional research target, not a guarantee; judged per reference cross-section",
        },
        "matching": {"match_radius_m": match_radius_m, "traversal_radius_m": traversal_radius_m},
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "validation_report.json").write_text(json.dumps(report, indent=2) + "\n")
    with (out / "validation_references.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(per_ref[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(per_ref)
    with (out / "validation_matches.csv").open("w", newline="") as f:
        cols = list(matches[0].keys()) if matches else ["width_reference_id"]
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        w.writerows(matches)
    return report
