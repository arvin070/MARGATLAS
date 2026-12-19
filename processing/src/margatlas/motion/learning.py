"""M11 learning gate: a CNN-GRU (or any learned) motion classifier is only considered when enough INDEPENDENTLY
labelled events exist. Until then the explainable rules are used and no model is trained.

Labels CSV (one row per labelled event): event_id, survey_id, site_id, vehicle_id, t_mono_ns, label
(pothole | speed_breaker | rough_surface | normal), labeller_role, label_source (field_inspection |
video_review_by_engineer). Labels derived from M11's own candidates without independent verification do not count.

Readiness requires, per class: >= 300 events from >= 20 sites and >= 3 vehicles (so that splits can be grouped by
site AND vehicle without leakage between adjacent windows or repeated passes). These are provisional planning
thresholds, not guarantees of model quality.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

CLASSES = ("pothole", "speed_breaker", "rough_surface", "normal")
INDEPENDENT_SOURCES = {"field_inspection", "video_review_by_engineer"}
MIN_EVENTS, MIN_SITES, MIN_VEHICLES = 300, 20, 3


def readiness(labels_csv: Path | None) -> dict:
    out = {
        "thresholds": {"events": MIN_EVENTS, "sites": MIN_SITES, "vehicles": MIN_VEHICLES},
        "per_class": {},
        "ready": False,
    }
    if labels_csv is None or not Path(labels_csv).is_file():
        out["decision"] = "no independently labelled motion events: CNN-GRU not trained; explainable rules only"
        return out
    ev, sites, veh = defaultdict(int), defaultdict(set), defaultdict(set)
    ignored = 0
    for r in csv.DictReader(Path(labels_csv).open(newline="")):
        if r.get("label_source") not in INDEPENDENT_SOURCES or r.get("label") not in CLASSES:
            ignored += 1
            continue
        ev[r["label"]] += 1
        sites[r["label"]].add(r.get("site_id"))
        veh[r["label"]].add(r.get("vehicle_id"))
    ok = True
    for c in CLASSES:
        d = {"events": ev[c], "sites": len(sites[c]), "vehicles": len(veh[c])}
        d["sufficient"] = d["events"] >= MIN_EVENTS and d["sites"] >= MIN_SITES and d["vehicles"] >= MIN_VEHICLES
        ok &= d["sufficient"]
        out["per_class"][c] = d
    out["ignored_rows"] = ignored
    out["ready"] = ok
    out["decision"] = (
        "sufficient independent labels: a CNN-GRU may be investigated with site- and vehicle-grouped splits"
        if ok
        else "insufficient independent labels: CNN-GRU not trained; explainable rules only"
    )
    return out
