"""M12 ablation on independently labelled reference data (field or synthetic).

References: ObjectReference records (M10 template: class_label e.g. pothole, speed_breaker, rough_surface,
alligator_crack; surveyed position). Each M12 run (multimodal, camera_only, imu_only - produced with
``margatlas hazards --mode``) is scored against the SAME references: a reported hazard (detection confidence >=
threshold, with a position) matches a reference of the same family within ``radius_m`` (one-to-one, nearest).
Outputs per run: recall per family, precision, false hazards, and the failure cases (missed references, false
hazards) so improvements AND regressions are visible.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from ..alignment.geo import Projector, utm_epsg_for
from ..contracts.derived import HazardRecord
from ..contracts.positioning import ObjectReference

FAMILY = {
    "pothole": "pothole",
    "pothole_candidate_imu": "pothole",
    "longitudinal_crack": "crack",
    "transverse_crack": "crack",
    "alligator_crack": "crack",
    "speed_breaker": "speed_breaker",
    "speed_breaker_candidate": "speed_breaker",
    "rough_surface": "rough",
    "narrow_road_section": "narrow",
    "local_road_constriction": "narrow",
    "surface_shock_unclassified": "any",
}


def validate(
    runs: list[Path], refs_jsonl: Path, out_dir: Path, *, radius_m: float = 10.0, threshold: float = 0.5
) -> dict:
    refs = [ObjectReference.model_validate_json(x) for x in Path(refs_jsonl).read_text().splitlines() if x.strip()]
    if not refs:
        raise ValueError("no references")
    lon0, lat0 = refs[0].position.coordinates
    P = Projector(utm_epsg_for(lon0, lat0))

    def xy(g):
        e, n = P.to_local(np.array([g.coordinates[0]]), np.array([g.coordinates[1]]))
        return np.array([e[0], n[0]])

    R = np.array([xy(r.position) for r in refs])
    rfam = [FAMILY.get(r.class_label, r.class_label) for r in refs]
    report = {"references": len(refs), "radius_m": radius_m, "threshold": threshold, "runs": {}}
    synthetic = any(r.provenance.data_status.value == "synthetic" for r in refs)
    for run in map(Path, runs):
        rec = json.loads((run / "run.json").read_text())
        prm = rec.get("parameters", {})
        mode = (
            "multimodal"
            if prm.get("use_camera", True) and prm.get("use_imu", True)
            else ("camera_only" if prm.get("use_camera", True) else "imu_only")
        )
        hz = [
            HazardRecord.model_validate_json(x)
            for x in (run / "hazard_records.jsonl").read_text().splitlines()
            if x.strip()
        ]
        synthetic |= any(f.value == "SYNTHETIC_INPUT" for h in hz for f in h.quality_flags)
        rep = [h for h in hz if (h.detection_confidence or 0) >= threshold and h.position is not None]
        H = np.array([xy(h.position) for h in rep]) if rep else np.zeros((0, 2))
        C = np.full((len(refs), len(rep)), 1e9)
        for i in range(len(refs)):
            for j, h in enumerate(rep):
                f = FAMILY.get(h.hazard_type, "other")
                d = float(np.hypot(*(H[j] - R[i])))
                if f in ("any", rfam[i]) and d <= radius_m:
                    C[i, j] = d
        rows, cols = linear_sum_assignment(C) if len(rep) else ([], [])
        m = {i: j for i, j in zip(rows, cols, strict=True) if C[i, j] < 1e9}
        fams = sorted(set(rfam))
        res = {
            "mode": mode,
            "reported": len(rep),
            "matched": len(m),
            "false_hazards": len(rep) - len(m),
            "precision": round(len(m) / len(rep), 3) if rep else None,
        }
        for f in fams:
            idx = [i for i in range(len(refs)) if rfam[i] == f]
            res[f"recall_{f}"] = round(sum(1 for i in idx if i in m) / len(idx), 3)
        used = set(m.values())
        res["failures"] = [
            {"missed_reference": refs[i].object_label, "class": refs[i].class_label}
            for i in range(len(refs))
            if i not in m
        ] + [
            {
                "false_hazard": rep[j].hazard_id,
                "type": rep[j].hazard_type,
                "confidence": rep[j].detection_confidence,
                "status": rep[j].evidence_status,
            }
            for j in range(len(rep))
            if j not in used
        ]
        report["runs"][run.name] = res
    report["data_status"] = "synthetic" if synthetic else "field"
    report["sufficient_references"] = len(refs) >= 30
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "hazard_ablation.json").write_text(json.dumps(report, indent=2) + "\n")
    return report
