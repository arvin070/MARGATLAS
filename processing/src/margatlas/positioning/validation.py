"""M10 field validation: offset-corrected object positions vs independently surveyed reference positions.

References (RTK / post-processed survey GNSS / total station / DGPS, sigma <= 0.5 m) are imported all-or-nothing
from a CSV template; each is matched one-to-one (Hungarian, same class group, within ``match_radius_m``) to an
M10 ObjectLocation. For every matched reference the error of the M10 position AND of the basic phone-position tag
(stored on the ObjectLocation as a baseline) are reported: median, 95th percentile, RMSE, coverage of the stated
95 % radius; plus references with no object (missed / unresolved) and objects with no reference.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from .. import __version__
from ..alignment.geo import Projector, utm_epsg_for
from ..contracts.common import derived_id
from ..contracts.positioning import ObjectLocation, ObjectReference
from ..tracking.tracker import class_group

COLUMNS = [
    "site_id",
    "object_label",
    "class_label",
    "lat_deg",
    "lon_deg",
    "position_sigma_m",
    "instrument",
    "measured_utc",
    "measured_by_role",
    "independent_of_capture",
    "notes",
]


def write_template(path: Path) -> Path:
    with Path(path).open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerow(
            [
                "EXAMPLE_site01",
                "SL-01",
                "streetlight",
                "13.0000000",
                "80.2000000",
                "0.03",
                "rtk_gnss",
                "2027-01-10T04:30:00Z",
                "surveyor-A",
                "true",
                "EXAMPLE ROW - delete before import; base of the pole",
            ]
        )
    return Path(path)


def import_references(csv_path: Path, out_jsonl: Path, *, synthetic: bool = False) -> list[ObjectReference]:
    raw = Path(csv_path).read_bytes()
    src = "run_REF" + hashlib.sha256(raw).hexdigest()[:23].upper()
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    if not rows:
        raise ValueError(f"{csv_path}: no rows")
    miss = [c for c in COLUMNS if c not in rows[0]]
    if miss:
        raise ValueError(f"{csv_path}: missing columns {miss}")
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    refs, problems, seen = [], [], set()
    for k, r in enumerate(rows, start=2):
        errs = []
        site = (r["site_id"] or "").strip()
        if site.upper().startswith("EXAMPLE"):
            errs.append("example row must be deleted")
        key = (site, (r["object_label"] or "").strip())
        if key in seen:
            errs.append(f"duplicate reference {key}")
        seen.add(key)
        try:
            lat, lon, sig = float(r["lat_deg"]), float(r["lon_deg"]), float(r["position_sigma_m"])
        except (TypeError, ValueError):
            errs.append("lat_deg / lon_deg / position_sigma_m must be numbers")
            lat = lon = sig = None
        if (r["independent_of_capture"] or "").strip().lower() != "true":
            errs.append("independent_of_capture must be true")
        if not errs:
            try:
                refs.append(
                    ObjectReference(
                        object_reference_id=derived_id("oref", src, *key),
                        site_id=site,
                        object_label=key[1],
                        class_label=(r["class_label"] or "").strip(),
                        position={"type": "Point", "coordinates": [lon, lat]},
                        position_uncertainty={
                            "value": sig,
                            "unit": "m",
                            "kind": "std_dev",
                            "confidence_level": 0.68,
                            "method": "surveyor-reported",
                        },
                        instrument=(r["instrument"] or "").strip(),
                        measured_utc=(r["measured_utc"] or "").strip(),
                        measured_by_role=(r["measured_by_role"] or "").strip(),
                        independent_of_capture=True,
                        notes=(r["notes"] or "").strip() or None,
                        provenance={
                            "data_status": "synthetic" if synthetic else "recorded",
                            "producer_module": "processing.positioning.validation",
                            "producer_version": __version__,
                            "algorithm": "reference_csv_import",
                            "created_utc": now,
                        },
                    )
                )
            except Exception as e:
                errs.append(str(e).replace("\n", " ")[:400])
        if errs:
            problems.append(f"row {k}: " + "; ".join(errs))
    if problems:
        raise ValueError(f"{csv_path}: {len(problems)} invalid row(s), nothing imported:\n" + "\n".join(problems))
    Path(out_jsonl).write_text("".join(x.model_dump_json() + "\n" for x in refs))
    return refs


def _st(v) -> dict:
    v = np.asarray(v, float)
    if not len(v):
        return {"n": 0, "median_m": None, "p95_m": None, "rmse_m": None, "max_m": None}
    return {
        "n": int(len(v)),
        "median_m": round(float(np.median(v)), 3),
        "p95_m": round(float(np.percentile(v, 95)), 3),
        "rmse_m": round(float(np.sqrt(np.mean(v * v))), 3),
        "max_m": round(float(v.max()), 3),
    }


def validate(
    runs: list[Path], refs_jsonl: Path, out_dir: Path, *, match_radius_m: float = 10.0, min_refs: int = 20
) -> dict:
    refs = [ObjectReference.model_validate_json(x) for x in Path(refs_jsonl).read_text().splitlines() if x.strip()]
    if not refs:
        raise ValueError("no references")
    lon0, lat0 = refs[0].position.coordinates
    P = Projector(utm_epsg_for(lon0, lat0))
    synthetic = any(r.provenance.data_status.value == "synthetic" for r in refs)
    objs: list[ObjectLocation] = []
    for run in map(Path, runs):
        rec = json.loads((run / "run.json").read_text())
        if rec.get("module") != "processing.positioning":
            raise ValueError(f"{run} is not an M10 positioning run")
        synthetic |= json.loads((run / "positioning_summary.json").read_text()).get("data_status") == "synthetic"
        objs += [
            ObjectLocation.model_validate_json(x)
            for x in (run / "object_locations.jsonl").read_text().splitlines()
            if x.strip()
        ]

    def xy(geom):
        e, n = P.to_local(np.array([geom.coordinates[0]]), np.array([geom.coordinates[1]]))
        return np.array([e[0], n[0]])

    R = np.array([xy(r.position) for r in refs])
    # candidate position for matching: M10 position if resolved, else the phone baseline (so unresolved objects
    # near a reference are counted as "unresolved", not "missed")
    OP = np.array(
        [
            xy(o.position) if o.position else (xy(o.phone_tag_position) if o.phone_tag_position else [np.nan, np.nan])
            for o in objs
        ]
    )
    C = np.full((len(refs), len(objs)), 1e9)
    for i, r in enumerate(refs):
        for j, o in enumerate(objs):
            if class_group(o.class_label) != class_group(r.class_label) or np.isnan(OP[j]).any():
                continue
            d = float(np.hypot(*(OP[j] - R[i])))
            if d <= match_radius_m:
                C[i, j] = d
    rows, cols = linear_sum_assignment(C) if len(objs) else ([], [])
    match = {i: j for i, j in zip(rows, cols, strict=True) if C[i, j] < 1e9}
    e_m10, e_phone, cover, per = [], [], [], []
    unresolved = 0
    for i, r in enumerate(refs):
        j = match.get(i)
        row = {
            "object_reference_id": r.object_reference_id,
            "site_id": r.site_id,
            "class_label": r.class_label,
            "matched_object": None,
            "status": "missed",
            "error_m10_m": None,
            "error_phone_tag_m": None,
            "radius_95_m": None,
        }
        if j is not None:
            o = objs[j]
            row["matched_object"] = o.object_location_id
            if o.phone_tag_position:
                ep = float(np.hypot(*(xy(o.phone_tag_position) - R[i])))
                e_phone.append(ep)
                row["error_phone_tag_m"] = round(ep, 3)
            if o.status == "resolved":
                em = float(np.hypot(*(xy(o.position) - R[i])))
                e_m10.append(em)
                cover.append(em <= o.radius_95_m)
                row |= {"status": "resolved", "error_m10_m": round(em, 3), "radius_95_m": o.radius_95_m}
            else:
                unresolved += 1
                row["status"] = "unresolved"
        per.append(row)
    rep = {
        "what": "M10 object geolocation vs independent references"
        + (" - SYNTHETIC inputs: NOT a field validation" if synthetic else ""),
        "data_status": "synthetic" if synthetic else "field",
        "references": len(refs),
        "matched": len(match),
        "unresolved_matched": unresolved,
        "missed": len(refs) - len(match),
        "objects_without_reference": len(objs) - len(match),
        "m10_offset_corrected": _st(e_m10),
        "phone_position_tagging_baseline": _st(e_phone),
        "radius_95_coverage": round(float(np.mean(cover)), 3) if cover else None,
        "sufficient_references": len(e_m10) >= min_refs,
        "note": "reference sigma <= 0.5 m required; errors include the reference uncertainty; results apply only to the surveyed sites, devices and mounts",
        "match_radius_m": match_radius_m,
    }
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "geolocation_validation.json").write_text(json.dumps(rep, indent=2) + "\n")
    with (out / "geolocation_validation_references.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(per[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(per)
    return rep
