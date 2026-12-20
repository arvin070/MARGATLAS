"""Two-survey comparison and multi-survey road history (descriptive, no forecasts).

Record statuses (every status is a statement about the surveys, not about the road surface itself):

defects   persistent (confirmed / probable match) | possibly_persistent (uncertain match)
          new (later survey only, and the reference survey passed there with damage detection)
          first_observed_no_prior_coverage (later survey only, reference could not have seen it)
          potentially_repaired (reference only; the later survey passed the location with damage detection and did
              not detect it - a missing detection is NOT proof of repair: site verification required)
          repair_confirmed_by_engineer / repair_not_confirmed_by_engineer (engineer decisions, the only way to
              record a repair)
          not_redetected_outside_coverage | not_redetected_no_detection_run (reference only; cannot be judged)
assets    present_in_both | possibly_same | newly_observed | first_observed_no_prior_coverage |
          not_redetected (asset absence is never inferred) | not_redetected_outside_coverage | ..._no_detection_run
hazards   recurring | possibly_recurring | new_location | first_observed_no_prior_coverage |
          not_recurring | not_recurring_outside_coverage | ..._no_detection_run

Width: per reference-chainage bin, median widths of both surveys with the uncertainty of the median
(1.2533 x median sigma / sqrt(n)); ``change_detected`` only when |difference| > 2 x combined uncertainty,
``insufficient_data`` when either side has fewer than 3 accepted samples.
Condition: M13 condition bands per reference segment, before and after (improved / worsened / unchanged /
not_comparable). Bands are screening indicators, not certified pavement indices.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass

from ..exports.collect import Item, SurveyData
from .align import CORRIDOR_M, RefLine, SurveyAlignment, align, covered
from .match import Match, match_layer

DETECTION_STAGE = {"defects": "damage_detection", "assets": "asset_detection", "hazards": "hazards"}
WIDTH_BIN_M = 25.0
MIN_WIDTH_SAMPLES = 3
BAND_ORDER = {"good": 0, "fair": 1, "poor": 2}
STRONG = {"confirmed", "probable"}
NOT_A_FORECAST = (
    "Descriptive comparison of two surveys. No deterioration rate or forecast is computed: that needs validated "
    "longitudinal data (repeated field surveys checked against ground truth), which does not exist yet."
)


def detection_ran(d: SurveyData, layer: str) -> bool:
    if not d.jobs:
        return False
    st = {s["stage"]: s["status"] for s in d.jobs[0]["stages"]}
    return st.get(DETECTION_STAGE[layer]) in ("ran", "reused")


@dataclass
class RecordStatus:
    layer: str
    survey: str  # reference | compared
    record_id: str
    category: str
    status: str
    match_class: str | None
    matched_record_id: str | None
    reference_chainage_m: float | None
    lon: float | None
    lat: float | None
    position_sigma_m: float | None
    verification: str
    notes: list[str]


def _latest(decisions: list[dict]) -> tuple[dict, dict]:
    """Latest engineer decision per match pair and per reference record (repair)."""
    pair: dict[tuple[str, str | None], str] = {}
    repair: dict[str, dict] = {}
    for d in sorted(decisions, key=lambda x: x["created_at"]):
        if d["kind"] in ("match_confirm", "match_reject"):
            pair[(d["reference_record_id"], d.get("record_id"))] = d["kind"]
        elif d["kind"] in ("repair_confirmed", "repair_not_confirmed"):
            repair[d["reference_record_id"]] = d
    return pair, repair


def _ref_chainage(line: RefLine, al: SurveyAlignment, it: Item, reference: bool) -> float | None:
    if it.lon is not None and line.ok:
        return round(line.project(it.lon, it.lat)[0], 2)
    return it.chainage_m if reference else al.to_reference(it.chainage_m)


def _inside_reference(line: RefLine, al: SurveyAlignment, it: Item) -> bool:
    """Is a later-survey record on the reference road, inside the overlapping stretch?"""
    if it.lon is None or not line.ok or al.reference_overlap_m is None:
        return False
    c, lat = line.project(it.lon, it.lat)
    lo, hi = al.reference_overlap_m
    return lat <= CORRIDOR_M and lo <= c <= hi


def _interventions_near(chainage: float | None, interventions: list[dict], tol: float = 10.0) -> list[dict]:
    if chainage is None:
        return []
    return [
        m
        for m in interventions
        if m.get("reference_chainage_start_m") is not None
        and m["reference_chainage_start_m"] - tol <= chainage <= m["reference_chainage_end_m"] + tol
    ]


def statuses(
    layer: str,
    ref: SurveyData,
    new: SurveyData,
    matches: list[Match],
    line: RefLine,
    al: SurveyAlignment,
    repair: dict[str, dict],
    interventions: list[dict],
    gated: set[str] | None = None,
) -> list[RecordStatus]:
    by_ref = {m.reference_id: m for m in matches}
    by_new = {m.record_id: m for m in matches}
    words = {
        "defects": ("persistent", "possibly_persistent", "new"),
        "assets": ("present_in_both", "possibly_same", "newly_observed"),
        "hazards": ("recurring", "possibly_recurring", "new_location"),
    }[layer]
    ref_items = getattr(ref, layer)
    new_items = getattr(new, layer)
    ran_new, ran_ref = detection_ran(new, layer), detection_ran(ref, layer)
    gated = gated or set()
    out: list[RecordStatus] = []
    for it in ref_items:
        rc = _ref_chainage(line, al, it, True)
        notes: list[str] = []
        m = by_ref.get(it.id)
        if it.review_status == "rejected":
            st, cls, other = "excluded_rejected_by_engineer", None, None
        elif m:
            st, cls, other = (words[0] if m.match_class in STRONG else words[1]), m.match_class, m.record_id
        else:
            cls, other = None, None
            rep = repair.get(it.id) if layer == "defects" else None
            if it.id in gated and not rep:
                st = "ambiguous_no_unique_match"
                notes.append(
                    "a candidate in the later survey was inside the matching gate but could not be assigned uniquely"
                )
            elif rep:
                st = (
                    "repair_confirmed_by_engineer"
                    if rep["kind"] == "repair_confirmed"
                    else "repair_not_confirmed_by_engineer"
                )
                notes.append(
                    f"engineer decision {rep['created_at'][:10]}"
                    + (f": {rep['comment']}" if rep.get("comment") else "")
                )
            elif not covered(line, al, new, it.lon, it.lat):
                st = {
                    "defects": "not_redetected_outside_coverage",
                    "assets": "not_redetected_outside_coverage",
                    "hazards": "not_recurring_outside_coverage",
                }[layer]
                notes.append("the later survey did not pass this location (or the record has no position)")
            elif not ran_new:
                st = {
                    "defects": "not_redetected_no_detection_run",
                    "assets": "not_redetected_no_detection_run",
                    "hazards": "not_recurring_no_detection_run",
                }[layer]
                notes.append(f"the later survey has no {DETECTION_STAGE[layer].replace('_', ' ')} run")
            elif layer == "defects":
                st = "potentially_repaired"
                notes.append(
                    "not detected by the later survey although it passed the location with damage detection; "
                    "a missing detection is not proof of repair - site verification required"
                )
                for mi in _interventions_near(rc, interventions):
                    notes.append(
                        f"consistent with recorded intervention '{mi['intervention']}' on {mi['performed_on']}"
                    )
            elif layer == "assets":
                st = "not_redetected"
                notes.append("asset absence is never inferred from a missing detection")
            else:
                st = "not_recurring"
        out.append(
            RecordStatus(
                layer,
                "reference",
                it.id,
                it.category,
                st,
                cls,
                other,
                rc,
                it.lon,
                it.lat,
                it.position_sigma_m,
                it.verification,
                notes,
            )
        )
    for it in new_items:
        rc = _ref_chainage(line, al, it, False)
        m = by_new.get(it.id)
        notes = []
        if it.review_status == "rejected":
            st, cls, other = "excluded_rejected_by_engineer", None, None
        elif m:
            st, cls, other = (words[0] if m.match_class in STRONG else words[1]), m.match_class, m.reference_id
        else:
            cls, other = None, None
            if it.id in gated:
                st = "ambiguous_no_unique_match"
                notes.append("a reference candidate was inside the matching gate but could not be assigned uniquely")
            elif _inside_reference(line, al, it) and ran_ref:
                st = words[2]
                notes.append("not detected by the reference survey, which passed this location with detection enabled")
            else:
                st = "first_observed_no_prior_coverage"
                notes.append(
                    "the reference survey did not pass here with detection enabled (or the record has no position)"
                )
        out.append(
            RecordStatus(
                layer,
                "compared",
                it.id,
                it.category,
                st,
                cls,
                other,
                rc,
                it.lon,
                it.lat,
                it.position_sigma_m,
                it.verification,
                notes,
            )
        )
    return out


def width_comparison(
    ref: SurveyData, new: SurveyData, line: RefLine, al: SurveyAlignment, bin_m: float = WIDTH_BIN_M
) -> list[dict]:
    if al.status == "not_comparable":
        return []
    bins: dict[int, dict[str, list[Item]]] = defaultdict(lambda: {"reference": [], "compared": []})
    for side, d, is_ref in (("reference", ref, True), ("compared", new, False)):
        for w in d.width:
            if w.width_m is None:
                continue
            c = _ref_chainage(line, al, w, is_ref)
            if c is None:
                continue
            if not is_ref and w.lon is not None and line.ok and line.project(w.lon, w.lat)[1] > CORRIDOR_M:
                continue
            bins[int(c // bin_m)][side].append(w)
    out = []
    for k in sorted(bins):
        a, b = bins[k]["reference"], bins[k]["compared"]

        def stat(v: list[Item]):
            if not v:
                return None, None
            med = statistics.median(x.width_m for x in v)
            sig = [x.width_sigma_m for x in v if x.width_sigma_m]
            return med, (1.2533 * statistics.median(sig) / math.sqrt(len(v))) if sig else None

        ma, sa = stat(a)
        mb, sb = stat(b)
        row = {
            "chainage_start_m": k * bin_m,
            "chainage_end_m": (k + 1) * bin_m,
            "reference_median_m": _r(ma),
            "reference_sigma_m": _r(sa),
            "reference_n": len(a),
            "compared_median_m": _r(mb),
            "compared_sigma_m": _r(sb),
            "compared_n": len(b),
            "difference_m": None,
            "difference_sigma_m": None,
            "result": "insufficient_data",
        }
        if len(a) >= MIN_WIDTH_SAMPLES and len(b) >= MIN_WIDTH_SAMPLES and sa is not None and sb is not None:
            diff, sd = mb - ma, math.hypot(sa, sb)
            row |= {
                "difference_m": _r(diff),
                "difference_sigma_m": _r(sd),
                "result": ("wider" if diff > 0 else "narrower") if abs(diff) > 2 * sd else "no_detectable_change",
            }
        out.append(row)
    return out


def _r(v, n=3):
    return round(v, n) if v is not None else None


def condition_change(ref: SurveyData, new: SurveyData, al: SurveyAlignment, line: RefLine) -> list[dict]:
    rc = {c["road_segment_id"]: c for c in ref.segment_conditions}
    nc = {c["road_segment_id"]: c for c in new.segment_conditions}
    mapped = []
    for s in new.segments:
        mid = al.to_reference((s["chainage_start_m"] + s["chainage_end_m"]) / 2)
        if mid is not None and s["id"] in nc:
            mapped.append((mid, nc[s["id"]]))
    counts_ref, counts_new = defaultdict(int), defaultdict(int)
    out = []
    for s in ref.segments:
        c0, c1 = s["chainage_start_m"], s["chainage_end_m"]
        for h in ref.hazards:
            ch = _ref_chainage(line, al, h, True)
            if ch is not None and c0 <= ch < c1:
                counts_ref[s["id"]] += 1
        for h in new.hazards:
            ch = _ref_chainage(line, al, h, False)
            if ch is not None and c0 <= ch < c1:
                counts_new[s["id"]] += 1
        before = (rc.get(s["id"]) or {}).get("condition_band")
        cand = [(abs(m - (c0 + c1) / 2), c) for m, c in mapped if c0 <= m < c1]
        after = min(cand, key=lambda x: x[0])[1]["condition_band"] if cand else None
        if before in BAND_ORDER and after in BAND_ORDER:
            ch = (
                "unchanged" if before == after else "improved" if BAND_ORDER[after] < BAND_ORDER[before] else "worsened"
            )
        else:
            ch = "not_comparable"
        out.append(
            {
                "road_segment_id": s["id"],
                "chainage_start_m": c0,
                "chainage_end_m": c1,
                "reference_band": before,
                "compared_band": after,
                "change": ch,
                "reference_hazards": counts_ref[s["id"]],
                "compared_hazards": counts_new[s["id"]],
            }
        )
    return out


def map_intervention(
    m: dict, surveys: dict[str, SurveyData], ref: SurveyData, aligns: dict[str, SurveyAlignment]
) -> dict:
    """Express a recorded intervention (located on some survey's chainage) on the reference chainage."""
    m = dict(m)
    if m["survey_id"] == ref.survey_id:
        m["reference_chainage_start_m"], m["reference_chainage_end_m"] = m["chainage_start_m"], m["chainage_end_m"]
    elif m["survey_id"] in aligns and aligns[m["survey_id"]].chainage_map:
        al = aligns[m["survey_id"]]
        a, b = al.to_reference(m["chainage_start_m"]), al.to_reference(m["chainage_end_m"])
        m["reference_chainage_start_m"], m["reference_chainage_end_m"] = round(min(a, b), 2), round(max(a, b), 2)
    else:
        m["reference_chainage_start_m"] = m["reference_chainage_end_m"] = None
    return m


def order_chronologically(a: SurveyData, b: SurveyData) -> tuple[SurveyData, SurveyData, dict]:
    """The earlier survey is always the baseline ("reference"): statuses such as new or potentially repaired only
    make sense forwards in time. Capture start time decides; equal or missing capture times fall back to upload
    time, and the basis is reported."""
    if a.capture_started_utc and b.capture_started_utc and a.capture_started_utc != b.capture_started_utc:
        basis = "capture_started_utc"
        first, second = (a, b) if a.capture_started_utc < b.capture_started_utc else (b, a)
    else:
        basis = "uploaded_at (capture times equal or missing)"
        first, second = (a, b) if a.uploaded_at <= b.uploaded_at else (b, a)
    return (
        first,
        second,
        {
            "earlier_survey_id": first.survey_id,
            "later_survey_id": second.survey_id,
            "basis": basis,
            "swapped": first is not a,
        },
    )


def compare(
    ref: SurveyData, new: SurveyData, decisions: list[dict] | None = None, interventions: list[dict] | None = None
) -> dict:
    ref, new, chronology = order_chronologically(ref, new)
    al, line = align(ref, new)
    pair, repair = _latest(decisions or [])
    ints = [
        map_intervention(m, {ref.survey_id: ref, new.survey_id: new}, ref, {new.survey_id: al})
        for m in (interventions or [])
    ]
    result: dict = {
        "reference": _survey_head(ref),
        "compared": _survey_head(new),
        "chronology": chronology,
        "alignment": al.to_json(),
        "note": NOT_A_FORECAST,
        "layers": {},
    }
    for layer in ("defects", "assets", "hazards"):
        gated: set[str] = set()
        ms = match_layer(layer, getattr(ref, layer), getattr(new, layer), line, al, pair, gated)
        sts = statuses(layer, ref, new, ms, line, al, repair, ints, gated)
        result["layers"][layer] = {
            "matches": [m.to_json() for m in ms],
            "records": [asdict(s) for s in sts],
            "summary": dict(sorted(_count(s.status for s in sts).items())),
            "detection_run": {"reference": detection_ran(ref, layer), "compared": detection_ran(new, layer)},
        }
    result["width"] = width_comparison(ref, new, line, al)
    result["condition"] = condition_change(ref, new, al, line)
    result["interventions"] = ints
    return result


def _count(it) -> dict:
    out: dict[str, int] = defaultdict(int)
    for x in it:
        out[x] += 1
    return out


def _survey_head(d: SurveyData) -> dict:
    return {
        "survey_id": d.survey_id,
        "data_status": d.data_status,
        "capture_started_utc": d.capture_started_utc,
        "road_length_m": (d.alignment or {}).get("length_m"),
    }


# ---------------------------------------------------------------- multi-survey road history


def road_history(
    ref: SurveyData,
    others: list[SurveyData],
    decisions: list[dict] | None = None,
    interventions: list[dict] | None = None,
    recommendations: list[dict] | None = None,
) -> dict:
    """Recurring hazard locations and the maintenance history across a reference survey and later surveys."""
    surveys = [ref, *others]
    by_id = {s.survey_id: s for s in surveys}
    pair, repair = _latest(decisions or [])
    aligns: dict[str, SurveyAlignment] = {}
    lines: dict[str, RefLine] = {}
    for o in others:
        al, _ = align(ref, o)
        aligns[o.survey_id] = al
    # union-find over hazards matched between every pair of aligned surveys
    parent: dict[str, str] = {}
    weakest: dict[tuple[str, str], str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    owner = {h.id: s.survey_id for s in surveys for h in s.hazards if h.review_status != "rejected"}
    links = []
    for i, a in enumerate(surveys):
        for b in surveys[i + 1 :]:
            al, line = align(a, b)
            lines.setdefault(a.survey_id, line)
            for m in match_layer("hazards", a.hazards, b.hazards, line, al, pair):
                links.append(m)
                ra, rb = find(m.reference_id), find(m.record_id)
                parent[ra] = rb
                weakest[(m.reference_id, m.record_id)] = m.match_class
    ref_line = RefLine(ref)
    groups: dict[str, list[str]] = defaultdict(list)
    for hid in owner:
        groups[find(hid)].append(hid)
    rank = {"confirmed": 0, "probable": 1, "uncertain": 2}
    locations = []
    for members in groups.values():
        svs = sorted(
            {owner[h] for h in members}, key=lambda s: (by_id[s].capture_started_utc or "", by_id[s].uploaded_at)
        )
        if len(svs) < 2:
            continue
        items = [next(x for x in by_id[owner[h]].hazards if x.id == h) for h in members]
        chs = []
        for it in items:
            if it.lon is not None and ref_line.ok:
                chs.append(ref_line.project(it.lon, it.lat)[0])
            elif owner[it.id] == ref.survey_id:
                chs.append(it.chainage_m)
            elif owner[it.id] in aligns:
                chs.append(aligns[owner[it.id]].to_reference(it.chainage_m))
        chs = [c for c in chs if c is not None]
        classes = [c for (x, y), c in weakest.items() if x in members and y in members]
        cls = max(classes, key=lambda c: rank[c]) if classes else "uncertain"
        locations.append(
            {
                "reference_chainage_m": round(statistics.median(chs), 1) if chs else None,
                "surveys": [
                    {
                        "survey_id": s,
                        "capture_started_utc": by_id[s].capture_started_utc,
                        "hazards": [
                            {
                                "id": it.id,
                                "category": it.category,
                                "verification": it.verification,
                                "detection_confidence": it.detection_confidence,
                            }
                            for it in items
                            if owner[it.id] == s
                        ],
                    }
                    for s in svs
                ],
                "survey_count": len(svs),
                "categories": sorted({it.category for it in items}),
                "link_class": cls,
                "status": "recurring" if cls in STRONG else "possibly_recurring",
            }
        )
    locations.sort(key=lambda x: (x["reference_chainage_m"] is None, x["reference_chainage_m"] or 0))
    timeline = []
    for m in interventions or []:
        mm = map_intervention(m, by_id, ref, aligns)
        timeline.append(
            {
                "date": str(mm["performed_on"]),
                "kind": "intervention_recorded",
                "survey_id": mm["survey_id"],
                "title": mm["intervention"],
                "reference_chainage_start_m": mm["reference_chainage_start_m"],
                "reference_chainage_end_m": mm["reference_chainage_end_m"],
                "by": mm.get("recorded_by_name"),
                "notes": mm.get("notes"),
                "id": mm["id"],
            }
        )
    for r in recommendations or []:
        al = aligns.get(r["survey_id"])
        conv = (
            (lambda c: c)
            if r["survey_id"] == ref.survey_id
            else (al.to_reference if al and al.chainage_map else (lambda c: None))
        )
        c0 = conv(r.get("chainage_start_m")) if r.get("chainage_start_m") is not None else None
        c1 = conv(r.get("chainage_end_m")) if r.get("chainage_end_m") is not None else None
        for ev in r.get("decisions", []):
            timeline.append(
                {
                    "date": ev["at"][:10],
                    "kind": f"recommendation_{ev['new_status']}",
                    "survey_id": r["survey_id"],
                    "title": str(r.get("intervention", "")).replace("_", " "),
                    "reference_chainage_start_m": _r(min(c0, c1), 1) if c0 is not None and c1 is not None else None,
                    "reference_chainage_end_m": _r(max(c0, c1), 1) if c0 is not None and c1 is not None else None,
                    "by": ev.get("reviewer"),
                    "notes": ev.get("comment"),
                    "id": r["recommendation_id"],
                }
            )
    for rid, d in repair.items():
        timeline.append(
            {
                "date": d["created_at"][:10],
                "kind": d["kind"],
                "survey_id": d["survey_id"],
                "title": rid,
                "reference_chainage_start_m": None,
                "reference_chainage_end_m": None,
                "by": d.get("decided_by_name"),
                "notes": d.get("comment"),
                "id": d["id"],
            }
        )
    timeline.sort(key=lambda x: x["date"])
    return {
        "reference": _survey_head(ref),
        "surveys": [_survey_head(s) | {"alignment": aligns[s.survey_id].to_json()} for s in others],
        "recurring_hazard_locations": locations,
        "maintenance_timeline": timeline,
        "note": NOT_A_FORECAST,
    }
