"""M24 evaluation against labelled reference data: camera-only, IMU-only and multimodal-verified baselines.

The evidence label of the result follows the reference data: ``field`` only for recorded, independently surveyed
references (ObjectReference, RTK / total station); ``synthetic`` for simulated ground truth. Without references the
result says so: nothing is estimated.
"""

from __future__ import annotations

import json
from pathlib import Path

from pyproj import Geod

GEOD = Geod(ellps="WGS84")


def _pos(h: dict):
    p = h.get("position")
    return tuple(p["coordinates"][:2]) if p else None


def _score(preds: list[tuple[str, tuple | None]], truth: list[dict], match_m: float) -> dict:
    located = [(i, p) for i, p in preds if p is not None]
    used: set[str] = set()
    tp = 0
    for _i, p in located:
        best, bd = None, None
        for t in truth:
            if t["id"] in used:
                continue
            _, _, d = GEOD.inv(p[0], p[1], t["lon"], t["lat"])
            if d <= match_m and (bd is None or d < bd):
                best, bd = t["id"], d
        if best:
            used.add(best)
            tp += 1
    n = len(located)
    return {
        "predicted": len(preds),
        "located": n,
        "true_positives": tp,
        "precision": round(tp / n, 3) if n else None,
        "recall": round(tp / len(truth), 3) if truth else None,
    }


def evaluate_baselines(hazards: list[dict], records: list[dict], truth: list[dict], *, evidence: str,
                       match_m: float = 5.0, positive: frozenset[str] = frozenset({"pothole"})) -> dict:  # fmt: skip
    """``truth``: [{id, lon, lat, class_label}]; only ``positive`` classes are targets (others, e.g. a speed hump,
    are true negatives that a baseline may wrongly report)."""
    pos_truth = [t for t in truth if t["class_label"] in positive]
    hz = {
        h["hazard_id"]: h for h in hazards if h["hazard_type"] in positive or "imu" in (h.get("modalities_used") or [])
    }
    cam = [(i, _pos(h)) for i, h in hz.items() if "camera" in (h.get("modalities_used") or [])]
    imu = [(i, _pos(h)) for i, h in hz.items() if "imu" in (h.get("modalities_used") or [])]
    ver = [(r["hazard_id"], _pos(hz[r["hazard_id"]])) for r in records
           if r["decision"] == "accepted_as_candidate" and not r.get("duplicate_of") and r["hazard_id"] in hz]  # fmt: skip
    return {
        "evidence": evidence,
        "match_radius_m": match_m,
        "targets": len(pos_truth),
        "baselines": {
            "camera_only": _score(cam, pos_truth, match_m),
            "imu_only": _score(imu, pos_truth, match_m),
            "multimodal_verified": _score(ver, pos_truth, match_m),
        },
        "note": "multimodal_verified counts only hazards accepted as candidates; escalated ones await engineers",
    }


def field_evaluation(verification_run: Path, hazards_run: Path, references: Path | None, match_m: float = 5.0) -> dict:
    if references is None or not Path(references).is_file():
        return {"status": "not_evaluated", "reason": "no labelled reference data (ObjectReference JSONL) provided"}
    from ..contracts.positioning import ObjectReference

    refs = [ObjectReference.model_validate_json(x) for x in Path(references).read_text().splitlines() if x.strip()]
    statuses = {r.provenance.data_status.value for r in refs}
    evidence = "field" if statuses == {"recorded"} else "synthetic" if statuses == {"synthetic"} else "mixed"
    truth = [{"id": r.object_reference_id, "lon": r.position.coordinates[0], "lat": r.position.coordinates[1],
              "class_label": r.class_label} for r in refs]  # fmt: skip
    hz = [json.loads(x) for x in (Path(hazards_run) / "hazard_records.jsonl").read_text().splitlines() if x.strip()]
    rec = [json.loads(x) for x in (Path(verification_run) / "verification_records.jsonl").read_text().splitlines()
           if x.strip()]  # fmt: skip
    return {"status": "evaluated"} | evaluate_baselines(hz, rec, truth, evidence=evidence, match_m=match_m)
