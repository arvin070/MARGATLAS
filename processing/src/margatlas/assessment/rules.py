"""M13 decision rules (single source of truth; docs/ASSESSMENT_RULES.md is generated from RULES).

Severity (how bad the observed condition is), measurement confidence (how reliable that measurement is) and
detection confidence (M12: does it exist) are kept separate. Thresholds are provisional screening thresholds
chosen for review ordering in Indian two-lane roads (IRC carriageway classes for widths); they are not
standards, crash probabilities, certified scores or speed limits. Every recommendation is pending engineer review.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

ORDER = ["low", "moderate", "high"]

RULES: list[dict] = [
    # ---------------- severity
    {
        "id": "S-POT-SIZE",
        "group": "severity",
        "applies": "pothole",
        "input": "estimated pothole width = box width (px) x range (m) / focal length (px) from the best-evidence detection",
        "rule": "< 0.3 m low; 0.3-0.6 m moderate; >= 0.6 m high; not assessable without a range",
        "why": "larger potholes cause larger wheel drops; width is the observable size proxy (depth is not measured)",
    },
    {
        "id": "S-POT-IMPACT",
        "group": "severity",
        "applies": "pothole, pothole_candidate_imu",
        "input": "|vertical acceleration peak| of the matched M11 event (m/s2)",
        "rule": "< 3 low; 3-6 moderate; >= 6 high; not assessable without a matched event or with a poor mount",
        "why": "felt impact; vehicle- and mount-specific, never IRI",
    },
    {
        "id": "S-CLUSTER",
        "group": "severity",
        "applies": "pothole, cracks",
        "input": "number of same-family hazards within +-50 m chainage",
        "rule": ">= 3 -> at least moderate; fewer -> no severity information (not assessable by itself)",
        "why": "clusters indicate progressive failure",
    },
    {
        "id": "S-CRACK-TYPE",
        "group": "severity",
        "applies": "cracks",
        "input": "crack class",
        "rule": "alligator moderate; longitudinal / transverse low",
        "why": "alligator cracking indicates structural fatigue",
    },
    {
        "id": "S-ROUGH",
        "group": "severity",
        "applies": "rough_surface",
        "input": "mean speed-normalised vibration index (M11)",
        "rule": "< 3 low; 3-5 moderate; >= 5 high",
        "why": "relative roughness for this vehicle and mount (not IRI)",
    },
    {
        "id": "S-HUMP",
        "group": "severity",
        "applies": "speed_breaker_candidate",
        "input": "|vertical acceleration peak| (m/s2)",
        "rule": ">= 6 high (harsh); otherwise moderate",
        "why": "harsh humps unsettle two-wheelers; marking/signing not assessed",
    },
    {
        "id": "S-NARROW",
        "group": "severity",
        "applies": "narrow_road_section, local_road_constriction",
        "input": "minimum carriageway width (M08)",
        "rule": "< 3.75 m high (single-lane width); 3.75-5.5 m moderate (intermediate lane); constriction drop >= 1.5 m high else moderate",
        "why": "IRC lane-width classes; opposing traffic and two-wheelers share a narrow carriageway",
    },
    {
        "id": "S-EDGE",
        "group": "severity",
        "applies": "edge_failure_candidate",
        "input": "share of M08 cross-sections rejected for irregular / discontinuous edges in a 20 m bin (>= 5 attempts)",
        "rule": ">= 0.6 high; >= 0.4 moderate",
        "why": "ragged or broken edges; occlusions can cause the same signature (low measurement confidence)",
    },
    {
        "id": "S-SHOCK",
        "group": "severity",
        "applies": "surface_shock_unclassified",
        "input": "-",
        "rule": "low (unclassified)",
        "why": "type unknown: inspect only if repeated",
    },
    # ---------------- measurement confidence
    {
        "id": "M-CONF",
        "group": "measurement_confidence",
        "applies": "all",
        "input": "measurement sources",
        "rule": "size: 0.8 if range <= 15 m else 0.5, x 0.7 if the detector is unvalidated; impact: mount weight (good 1, acceptable 0.7, poor 0.3); width: 1 - sigma / 0.5 m; edge: 0.3; vibration index: mount weight; mean of available sources, 0.2 if none",
        "why": "how far the severity numbers can be trusted, independent of whether the hazard exists",
    },
    # ---------------- vulnerable road users
    {
        "id": "V-2W-PATH",
        "group": "vru",
        "applies": "surface hazards",
        "input": "lateral offset from the travelled path and carriageway width",
        "rule": "two-wheeler relevance HIGH if the hazard lies in the left 1.5 m of the carriageway (Indian traffic keeps left; two-wheelers ride there) or the vehicle's wheel path (P_hit >= 0.5); otherwise MODERATE; unknown -> UNKNOWN",
        "why": "two-wheeler riders are most exposed to potholes, edges and humps",
    },
    {
        "id": "V-2W-GEOM",
        "group": "vru",
        "applies": "narrow, edge failure, shoulder",
        "input": "-",
        "rule": "two-wheeler relevance HIGH",
        "why": "squeezing and edge drops affect two-wheelers first",
    },
    {
        "id": "V-PED-NEAR",
        "group": "vru",
        "applies": "all",
        "input": "bus stop / pedestrian crossing / footpath observations (M07/M10) within +-50 m chainage",
        "rule": "pedestrian relevance HIGH near bus stops or crossings; MODERATE on narrow roads with no footpath observed in the segment; otherwise LOW",
        "why": "pedestrians concentrate at stops and crossings",
    },
    # ---------------- priority
    {
        "id": "P-SCORE",
        "group": "priority",
        "applies": "all",
        "input": "severity, VRU relevance, detection confidence, extent, measurement confidence",
        "rule": "severity high 40 / moderate 25 / low 10 / not assessable 15; VRU two-wheeler high 15 / moderate 7, pedestrian high 10 / moderate 5 (max 25); 15 x detection confidence (camera/IMU) or 15 for geometry; extent (cluster / length) 0-10; 10 x measurement confidence. Levels P1 >= 70, P2 >= 50, P3 >= 30, else P4",
        "why": "inspection ordering only - not a risk rating, crash probability or certified score",
    },
    # ---------------- recommendations
    {
        "id": "R-SURFACE",
        "group": "recommendation",
        "applies": "surface_repair_inspection",
        "input": "assessed surface hazards",
        "rule": "pothole / crack / rough surface with severity >= moderate, or any pothole cluster",
        "why": "inspect and plan repair; engineer decides",
    },
    {
        "id": "R-EDGE",
        "group": "recommendation",
        "applies": "road_edge_restoration",
        "input": "edge failure candidates; longitudinal cracks in the outer 0.5 m",
        "rule": "any edge failure candidate with severity >= moderate",
        "why": "edge breaks expose two-wheelers to drops",
    },
    {
        "id": "R-SHOULDER",
        "group": "recommendation",
        "applies": "shoulder_improvement",
        "input": "M08 shoulder status, width, edge failures",
        "rule": "segment with carriageway < 5.5 m and no paved shoulder detected, or an edge failure candidate",
        "why": "a usable shoulder gives two-wheelers and pedestrians space",
    },
    {
        "id": "R-DRAIN",
        "group": "recommendation",
        "applies": "drainage_inspection",
        "input": "pothole density, drains/culverts observed",
        "rule": ">= 3 potholes within 100 m (waterlogging indicator), stating whether any drain/culvert was observed in the segment",
        "why": "pothole clusters often follow water ingress; water itself is not observed",
    },
    {
        "id": "R-SIGN",
        "group": "recommendation",
        "applies": "signboard_inspection",
        "input": "speed-breaker candidates and narrow sections; signboards observed (M07/M10)",
        "rule": "no signboard observed in the 150 m approach of a hump candidate or a narrow section",
        "why": "warning signs before humps and constrictions; MARGATLAS cannot read sign content",
    },
    {
        "id": "R-PED",
        "group": "recommendation",
        "applies": "pedestrian_infrastructure_review",
        "input": "bus stops, crossings, footpaths; hazards near them",
        "rule": "bus stop without footpath or crossing observed within +-50 m, or a high-severity hazard within 50 m of a bus stop / crossing, or a narrow road without footpath observed",
        "why": "visible pedestrian provision near stops and narrow roads",
    },
    {
        "id": "R-VIS",
        "group": "recommendation",
        "applies": "visibility_improvement_assessment",
        "input": "streetlights observed (operation not assessed), pedestrian assets",
        "rule": "segment with bus stops / crossings and no streetlight observed within +-100 m of them",
        "why": "lighting at pedestrian points; daytime surveys cannot assess lamp operation",
    },
    {
        "id": "R-SPEED",
        "group": "recommendation",
        "applies": "professional_speed_management_review",
        "input": "survey speeds (M04), narrow sections, pedestrian assets, hump candidates",
        "rule": "survey vehicle speed >= 11.1 m/s (40 km/h) within +-100 m of a bus stop / crossing or a high-severity narrow section, or >= 2 hump candidates within 300 m",
        "why": "a professional review of speed management; no speed limit is set or implied",
    },
]
RULE_IDS = {r["id"] for r in RULES}
SEVERITY_POINTS = {"high": 40.0, "moderate": 25.0, "low": 10.0, "not_assessable": 15.0}
MOUNT_W = {"good": 1.0, "acceptable": 0.7, "poor": 0.3, "unknown": 0.5}
CRACKS = {"longitudinal_crack", "transverse_crack", "alligator_crack"}


def band(value, cuts, levels=("low", "moderate", "high")):
    if value is None:
        return "not_assessable"
    for c, lv in zip(cuts, levels, strict=False):
        if value < c:
            return lv
    return levels[-1]


def worst(levels: list[str]) -> str:
    lv = [x for x in levels if x != "not_assessable"]
    return max(lv, key=ORDER.index) if lv else "not_assessable"


@dataclass
class HazardIn:
    id: str
    type: str
    chainage: float | None
    lateral: float | None = None
    position: dict | None = None
    detection_confidence: float | None = None
    p_hit: float | None = None
    est_width_m: float | None = None
    range_m: float | None = None
    model_unvalidated: bool = True
    imu_peak: float | None = None
    mount: str = "unknown"
    vib_index: float | None = None
    length_m: float | None = None
    road_width_m: float | None = None
    min_width_m: float | None = None
    width_sigma_m: float | None = None
    narrow_kind: str | None = None
    reference_width_m: float | None = None
    edge_share: float | None = None
    verified: bool = False
    source_ids: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    segment_id: str | None = None


def severity(h: HazardIn, cluster: int) -> tuple[list[dict], list[str]]:
    ind, used = [], []

    def add(name, value, unit, level, rid, why):
        ind.append({"name": name, "value": value, "unit": unit, "level": level, "rule_id": rid, "rationale": why})
        used.append(rid)

    t = h.type
    if t == "pothole":
        add(
            "estimated_width",
            None if h.est_width_m is None else round(h.est_width_m, 3),
            "m",
            band(h.est_width_m, [0.3, 0.6]),
            "S-POT-SIZE",
            "box width x range / focal length",
        )
    if t in ("pothole", "pothole_candidate_imu"):
        lv = band(h.imu_peak, [3, 6]) if h.mount != "poor" else "not_assessable"
        add("impact_peak", h.imu_peak, "m/s2", lv, "S-POT-IMPACT", "matched M11 event; vehicle/mount specific")
    if t in CRACKS:
        add(
            "crack_type",
            t,
            None,
            "moderate" if t == "alligator_crack" else "low",
            "S-CRACK-TYPE",
            "alligator = fatigue cracking",
        )
    if t in ("pothole", "pothole_candidate_imu") or t in CRACKS:
        add(
            "cluster_within_50m",
            cluster,
            "count",
            "moderate" if cluster >= 3 else "not_assessable",
            "S-CLUSTER",
            ">= 3 nearby of the same family raises severity; fewer gives no severity information",
        )
    if t == "rough_surface":
        add(
            "vibration_index",
            h.vib_index,
            "x baseline",
            band(h.vib_index, [3, 5]),
            "S-ROUGH",
            "speed-normalised, not IRI",
        )
    if t == "speed_breaker_candidate":
        add(
            "impact_peak",
            h.imu_peak,
            "m/s2",
            "high" if (h.imu_peak or 0) >= 6 else "moderate",
            "S-HUMP",
            "harsh humps unsettle two-wheelers",
        )
    if t in ("narrow_road_section", "local_road_constriction"):
        if h.narrow_kind == "local_constriction" and h.reference_width_m and h.min_width_m:
            drop = h.reference_width_m - h.min_width_m
            add(
                "width_drop",
                round(drop, 2),
                "m",
                "high" if drop >= 1.5 else "moderate",
                "S-NARROW",
                "constriction vs surrounding road",
            )
        add(
            "min_width",
            h.min_width_m,
            "m",
            "high" if (h.min_width_m or 99) < 3.75 else "moderate",
            "S-NARROW",
            "IRC lane-width classes",
        )
    if t == "edge_failure_candidate":
        add(
            "irregular_edge_share",
            h.edge_share,
            "fraction",
            "high" if (h.edge_share or 0) >= 0.6 else "moderate",
            "S-EDGE",
            "ragged/broken edges or occlusion",
        )
    if t == "surface_shock_unclassified":
        add("type", "unclassified", None, "low", "S-SHOCK", "type unknown")
    if not ind:
        add("type", t, None, "not_assessable", "S-SHOCK", "no severity rule for this type")
    return ind, used


def measurement_confidence(h: HazardIn) -> tuple[float, str]:
    parts = []
    if h.type == "pothole" and h.est_width_m is not None:
        c = (0.8 if (h.range_m or 99) <= 15 else 0.5) * (0.7 if h.model_unvalidated else 1.0)
        parts.append(("size", c))
    if h.imu_peak is not None:
        parts.append(("impact", MOUNT_W.get(h.mount, 0.5)))
    if h.width_sigma_m is not None:
        parts.append(("width", max(0.0, 1 - h.width_sigma_m / 0.5)))
    if h.type == "edge_failure_candidate":
        parts.append(("edge", 0.3))
    if h.type == "rough_surface" and h.vib_index is not None:
        parts.append(("vibration", MOUNT_W.get(h.mount, 0.5)))
    if not parts:
        return 0.2, "no direct severity measurement (rule M-CONF default 0.2)"
    v = float(np.mean([p[1] for p in parts]))
    return round(v, 3), "M-CONF: " + ", ".join(f"{k} {c:.2f}" for k, c in parts)


def vru(h: HazardIn, near_ped: str, no_footpath_narrow: bool) -> tuple[dict, list[str]]:
    out, used = {}, []
    geom = h.type in ("narrow_road_section", "local_road_constriction", "edge_failure_candidate")
    if geom:
        out["two_wheeler"] = "high: narrow / broken edges squeeze two-wheelers (V-2W-GEOM)"
        used.append("V-2W-GEOM")
    elif h.lateral is not None and h.road_width_m:
        left_zone = h.lateral >= h.road_width_m / 2 - 1.5  # + = left of the travelled path
        wheel = (h.p_hit or 0) >= 0.5
        out["two_wheeler"] = (
            "high" if (left_zone or wheel) else "moderate"
        ) + f": lateral {h.lateral:+.1f} m of {h.road_width_m:.1f} m, P_hit {h.p_hit} (V-2W-PATH)"
        used.append("V-2W-PATH")
    elif h.p_hit is not None:
        out["two_wheeler"] = (
            "high" if h.p_hit >= 0.5 else "moderate"
        ) + f": in vehicle wheel path P_hit {h.p_hit} (V-2W-PATH)"
        used.append("V-2W-PATH")
    else:
        out["two_wheeler"] = "unknown: lateral position unknown (V-2W-PATH)"
        used.append("V-2W-PATH")
    if near_ped:
        out["pedestrian"] = f"high: {near_ped} (V-PED-NEAR)"
    elif no_footpath_narrow:
        out["pedestrian"] = "moderate: narrow road with no footpath observed in the segment (V-PED-NEAR)"
    else:
        out["pedestrian"] = "low: no pedestrian facility observed nearby (V-PED-NEAR)"
    used.append("V-PED-NEAR")
    return out, used


def priority(sev: str, v: dict, det_conf: float | None, extent: float, mconf: float) -> tuple[float, str, list[dict]]:
    tw = v.get("two_wheeler", "")
    pd = v.get("pedestrian", "")
    vr = min(
        25.0,
        (15.0 if tw.startswith("high") else 7.0 if tw.startswith("moderate") else 0.0)
        + (10.0 if pd.startswith("high") else 5.0 if pd.startswith("moderate") else 0.0),
    )
    dc = 15.0 * (det_conf if det_conf is not None else 1.0)
    f = [
        {"factor": "severity", "value": sev, "contribution": SEVERITY_POINTS[sev], "rule_id": "P-SCORE"},
        {
            "factor": "vulnerable_road_users",
            "value": f"{tw.split(':')[0]}/{pd.split(':')[0]}",
            "contribution": vr,
            "rule_id": "P-SCORE",
        },
        {"factor": "detection_confidence", "value": det_conf, "contribution": round(dc, 3), "rule_id": "P-SCORE"},
        {
            "factor": "extent",
            "value": round(extent, 3),
            "contribution": round(10.0 * min(1.0, extent), 3),
            "rule_id": "P-SCORE",
        },
        {
            "factor": "measurement_confidence",
            "value": mconf,
            "contribution": round(10.0 * mconf, 3),
            "rule_id": "P-SCORE",
        },
    ]
    s = round(sum(x["contribution"] for x in f), 3)
    lv = "P1" if s >= 70 else "P2" if s >= 50 else "P3" if s >= 30 else "P4"
    return s, lv, f


def rules_markdown() -> str:
    lines = [
        "# M13 assessment decision rules",
        "",
        "Generated from `processing/src/margatlas/assessment/rules.py` (`margatlas assess rules`); the test suite fails",
        "if this file and the code differ. Thresholds are provisional screening thresholds for review ordering - not",
        "standards, crash probabilities, certified safety scores or speed limits. Every recommendation is pending",
        "engineer review; qualified engineers retain final approval.",
        "",
    ]
    for grp in ("severity", "measurement_confidence", "vru", "priority", "recommendation"):
        lines += [
            f"## {grp.replace('_', ' ').title()}",
            "",
            "| Rule | Applies to | Input | Rule | Why |",
            "|---|---|---|---|---|",
        ]
        for r in RULES:
            if r["group"] == grp:
                lines.append(f"| `{r['id']}` | {r['applies']} | {r['input']} | {r['rule']} | {r['why']} |")
        lines.append("")
    return "\n".join(lines)
