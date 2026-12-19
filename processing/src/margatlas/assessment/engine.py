"""M13 assessment engine (I/O-free): applies the documented rules of rules.py to hazards, assets, geometry and
segments, and produces assessment, recommendation and segment-condition dicts (the pipeline turns them into
contracts). Every output lists the rule ids it used."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .rules import CRACKS, HazardIn, measurement_confidence, priority, severity, vru, worst

SURFACE = {"pothole", "pothole_candidate_imu", "rough_surface"} | CRACKS
POTHOLE = {"pothole", "pothole_candidate_imu"}
PED_POINTS = {"bus_stop", "pedestrian_crossing"}
CATEGORY = {
    "pothole": "surface_defect",
    "pothole_candidate_imu": "surface_defect",
    "longitudinal_crack": "surface_defect",
    "transverse_crack": "surface_defect",
    "alligator_crack": "surface_defect",
    "rough_surface": "surface_roughness",
    "speed_breaker_candidate": "traffic_calming_feature",
    "narrow_road_section": "geometric_constraint",
    "local_road_constriction": "geometric_constraint",
    "edge_failure_candidate": "road_edge_failure",
    "surface_shock_unclassified": "unclassified",
}


@dataclass
class Asset:
    id: str
    cls: str
    chainage: float | None


@dataclass
class Segment:
    id: str
    ch0: float
    ch1: float
    min_width_m: float | None = None
    paved_shoulder_seen: bool = False
    width_coverage: float = 0.0


@dataclass
class EdgeBin:
    ch0: float
    ch1: float
    attempts: int
    irregular: int
    ids: list = field(default_factory=list)


def _family(t):
    return "pothole" if t in POTHOLE else ("crack" if t in CRACKS else t)


def assess(
    hazards: list[HazardIn],
    assets: list[Asset],
    segments: list[Segment],
    edges: list[EdgeBin],
    speed_at,
    *,
    motion_covered: bool,
    camera_available: bool,
):
    hz = list(hazards)
    for b in edges:
        if b.attempts >= 5 and b.irregular / b.attempts >= 0.4:
            hz.append(
                HazardIn(
                    f"edge:{b.ch0:.0f}",
                    "edge_failure_candidate",
                    (b.ch0 + b.ch1) / 2,
                    edge_share=round(b.irregular / b.attempts, 3),
                    source_ids=b.ids[:20],
                    detection_confidence=None,
                )
            )

    def seg_of(c):
        return next(
            (s for s in segments if c is not None and s.ch0 <= c < s.ch1),
            segments[-1] if segments and c is not None and c >= segments[-1].ch1 else None,
        )

    by_seg_assets = defaultdict(list)
    for a in assets:
        s = seg_of(a.chainage)
        if s:
            by_seg_assets[s.id].append(a)
    out = []
    for h in hz:
        s = seg_of(h.chainage)
        h.segment_id = s.id if s else None
        fam = _family(h.type)
        cluster = (
            sum(
                1
                for o in hz
                if o is not h
                and _family(o.type) == fam
                and o.chainage is not None
                and h.chainage is not None
                and abs(o.chainage - h.chainage) <= 50
            )
            + 1
        )
        ind, used = severity(h, cluster)
        sev = worst([i["level"] for i in ind])
        mconf, mwhy = measurement_confidence(h)
        near = [
            a
            for a in assets
            if a.cls in PED_POINTS
            and a.chainage is not None
            and h.chainage is not None
            and abs(a.chainage - h.chainage) <= 50
        ]
        near_txt = ", ".join(sorted({f"{a.cls} at {abs(a.chainage - h.chainage):.0f} m" for a in near}))
        seg_assets = by_seg_assets.get(h.segment_id, [])
        no_fp_narrow = bool(
            s and s.min_width_m is not None and s.min_width_m < 5.5 and not any(a.cls == "footpath" for a in seg_assets)
        )
        v, vused = vru(h, near_txt, no_fp_narrow)
        extent = (
            (cluster - 1) / 4
            if fam in ("pothole", "crack")
            else (
                (h.length_m or 0) / 200
                if h.type == "rough_surface"
                else 0.5
                if h.type in ("narrow_road_section", "local_road_constriction")
                else 0.0
            )
        )
        score, lvl, factors = priority(
            sev, v, h.detection_confidence if not h.type.startswith("narrow") else None, extent, mconf
        )
        out.append(
            {
                "hazard": h,
                "category": CATEGORY.get(h.type, "unclassified"),
                "severity": sev,
                "indicators": ind,
                "mconf": mconf,
                "mwhy": mwhy,
                "vru": v,
                "score": score,
                "level": lvl,
                "factors": factors,
                "cluster": cluster,
                "rules": sorted(set(used + vused + ["M-CONF", "P-SCORE"])),
                "recs": [],
            }
        )
    recs = []

    def rec(intv, rid, why, targets, ev, ch0=None, ch1=None):
        lv = min([t["level"] for t in targets], default="P3")
        r = {
            "intervention": intv,
            "rule_id": rid,
            "rationale": why,
            "targets": targets,
            "evidence": ev,
            "ch0": ch0,
            "ch1": ch1,
            "level": lv,
        }
        recs.append(r)
        for t in targets:
            t["recs"].append(r)
            t["rules"] = sorted(set(t["rules"] + [rid]))
        return r

    by_seg = defaultdict(list)
    for a in out:
        by_seg[a["hazard"].segment_id].append(a)
    for s in segments:
        items = by_seg.get(s.id, [])
        sa = by_seg_assets.get(s.id, [])
        surf = [
            a
            for a in items
            if a["hazard"].type in SURFACE and (a["severity"] in ("moderate", "high") or a["cluster"] >= 3)
        ]
        if surf:
            rec(
                "surface_repair_inspection",
                "R-SURFACE",
                f"{len(surf)} surface hazard(s) with severity >= moderate or in clusters",
                surf,
                [i for a in surf for i in a["hazard"].source_ids][:40],
                s.ch0,
                s.ch1,
            )
        edge = [
            a for a in items if a["hazard"].type == "edge_failure_candidate" and a["severity"] in ("moderate", "high")
        ]
        if edge:
            rec(
                "road_edge_restoration",
                "R-EDGE",
                f"{len(edge)} edge failure candidate bin(s) (irregular / broken edges; verify on site - occlusions look similar)",
                edge,
                [i for a in edge for i in a["hazard"].source_ids][:40],
                s.ch0,
                s.ch1,
            )
        if (s.min_width_m is not None and s.min_width_m < 5.5 and not s.paved_shoulder_seen) or edge:
            why = (
                f"min carriageway width {s.min_width_m} m < 5.5 m with no paved shoulder detected"
                if s.min_width_m is not None and s.min_width_m < 5.5 and not s.paved_shoulder_seen
                else "edge failure candidates in the segment"
            )
            tg = edge or [a for a in items if a["category"] == "geometric_constraint"] or items[:1]
            if tg:
                rec(
                    "shoulder_improvement",
                    "R-SHOULDER",
                    why,
                    tg,
                    [i for a in tg for i in a["hazard"].source_ids][:40] or [s.id],
                    s.ch0,
                    s.ch1,
                )
        pots = sorted(
            [a for a in items if a["hazard"].type in POTHOLE and a["hazard"].chainage is not None],
            key=lambda a: a["hazard"].chainage,
        )
        dense = []
        for a in pots:
            win = [b for b in pots if 0 <= b["hazard"].chainage - a["hazard"].chainage <= 100]
            if len(win) >= 3:
                dense = win
                break
        if dense:
            drains = [x for x in sa if x.cls in ("drain", "culvert")]
            rec(
                "drainage_inspection",
                "R-DRAIN",
                f"{len(dense)} potholes within 100 m (waterlogging indicator - water itself not observed); {len(drains)} drain/culvert observation(s) in the segment",
                dense,
                [i for a in dense for i in a["hazard"].source_ids][:30] + [x.id for x in drains][:10],
                s.ch0,
                s.ch1,
            )
        signs = [x for x in sa if x.cls == "signboard"]
        unsigned = [
            a
            for a in items
            if a["hazard"].type in ("speed_breaker_candidate", "narrow_road_section", "local_road_constriction")
            and a["hazard"].chainage is not None
            and not any(x.chainage is not None and 0 < a["hazard"].chainage - x.chainage <= 150 for x in signs)
        ]
        if unsigned:
            rec(
                "signboard_inspection",
                "R-SIGN",
                f"{len(unsigned)} hump candidate(s) / narrow section(s) with no signboard observed in the 150 m approach (sign content is not read)",
                unsigned,
                [i for a in unsigned for i in a["hazard"].source_ids][:40],
                s.ch0,
                s.ch1,
            )
        stops = [x for x in sa if x.cls in PED_POINTS]
        fps = [x for x in sa if x.cls in ("footpath", "pedestrian_crossing")]
        lone = [
            x
            for x in stops
            if x.cls == "bus_stop"
            and not any(
                f.chainage is not None and x.chainage is not None and abs(f.chainage - x.chainage) <= 50 for f in fps
            )
        ]
        near_bad = [a for a in items if a["severity"] == "high" and a["vru"]["pedestrian"].startswith("high")]
        narrow_nofp = s.min_width_m is not None and s.min_width_m < 5.5 and not any(x.cls == "footpath" for x in sa)
        if lone or near_bad or narrow_nofp:
            parts = []
            if lone:
                parts.append(f"{len(lone)} bus stop(s) without footpath/crossing observed within 50 m")
            if near_bad:
                parts.append(f"{len(near_bad)} high-severity hazard(s) within 50 m of a bus stop / crossing")
            if narrow_nofp:
                parts.append("narrow carriageway with no footpath observed")
            tg = near_bad or [a for a in items if a["category"] == "geometric_constraint"] or items[:1]
            ev = [x.id for x in lone + stops][:20] + [i for a in tg for i in a["hazard"].source_ids][:20]
            if tg and ev:
                rec("pedestrian_infrastructure_review", "R-PED", "; ".join(parts), tg, ev, s.ch0, s.ch1)
        lights = [x for x in sa if x.cls == "streetlight"]
        dark = [
            x
            for x in stops
            if not any(
                lt.chainage is not None and x.chainage is not None and abs(lt.chainage - x.chainage) <= 100
                for lt in lights
            )
        ]
        if dark:
            tg = [
                a
                for a in items
                if a["hazard"].chainage is not None
                and any(abs(a["hazard"].chainage - x.chainage) <= 100 for x in dark if x.chainage is not None)
            ] or items[:1]
            if tg:
                rec(
                    "visibility_improvement_assessment",
                    "R-VIS",
                    f"{len(dark)} bus stop(s) / crossing(s) with no streetlight observed within 100 m (lamp operation not assessed)",
                    tg,
                    [x.id for x in dark][:20] + [i for a in tg for i in a["hazard"].source_ids][:10],
                    s.ch0,
                    s.ch1,
                )
        fast = [
            x
            for x in stops
            if x.chainage is not None
            and any((v := speed_at(x.chainage + d)) is not None and v >= 11.1 for d in (-100, -50, 0, 50, 100))
        ]
        narrow_hi = [a for a in items if a["category"] == "geometric_constraint" and a["severity"] == "high"]
        humps = sorted(
            a["hazard"].chainage
            for a in items
            if a["hazard"].type == "speed_breaker_candidate" and a["hazard"].chainage is not None
        )
        hump_cluster = any(humps[i + 1] - humps[i] <= 300 for i in range(len(humps) - 1))
        if fast or narrow_hi or hump_cluster:
            parts = []
            if fast:
                parts.append(f"survey vehicle >= 40 km/h within 100 m of {len(fast)} bus stop(s) / crossing(s)")
            if narrow_hi:
                parts.append(f"{len(narrow_hi)} high-severity narrow section(s)")
            if hump_cluster:
                parts.append(">= 2 hump candidates within 300 m")
            tg = narrow_hi or [a for a in items if a["hazard"].type == "speed_breaker_candidate"] or items[:1]
            ev = [x.id for x in fast][:20] + [i for a in tg for i in a["hazard"].source_ids][:20]
            if tg and ev:
                rec(
                    "professional_speed_management_review",
                    "R-SPEED",
                    "; ".join(parts) + " - professional review only; no speed limit is set",
                    tg,
                    ev,
                    s.ch0,
                    s.ch1,
                )
    seg_cond = []
    for s in segments:
        items = by_seg.get(s.id, [])
        km = max((s.ch1 - s.ch0) / 1000, 1e-3)
        pot = sum(1 for a in items if a["hazard"].type in POTHOLE) / km
        crk = sum(1 for a in items if a["hazard"].type in CRACKS) / km
        rough = sum((a["hazard"].length_m or 0) for a in items if a["hazard"].type == "rough_surface") / (km * 1000)
        ind = [
            {
                "name": "potholes_per_km",
                "value": round(pot, 2),
                "unit": "1/km",
                "level": "low" if pot < 3 else "moderate" if pot < 10 else "high",
                "rule_id": "S-CLUSTER",
                "rationale": "< 3 good, 3-10 fair, >= 10 poor",
            },
            {
                "name": "cracks_per_km",
                "value": round(crk, 2),
                "unit": "1/km",
                "level": "low" if crk < 5 else "moderate" if crk < 15 else "high",
                "rule_id": "S-CRACK-TYPE",
                "rationale": "< 5 good, 5-15 fair, >= 15 poor",
            },
            {
                "name": "rough_length_share",
                "value": round(rough, 3),
                "unit": "fraction",
                "level": "low" if rough < 0.05 else "moderate" if rough < 0.2 else "high",
                "rule_id": "S-ROUGH",
                "rationale": "< 5 % good, 5-20 % fair, >= 20 % poor",
            },
            {
                "name": "min_carriageway_width",
                "value": s.min_width_m,
                "unit": "m",
                "level": "not_assessable"
                if s.min_width_m is None
                else ("high" if s.min_width_m < 3.75 else "moderate" if s.min_width_m < 5.5 else "low"),
                "rule_id": "S-NARROW",
                "rationale": "geometry context (not part of the surface band)",
            },
        ]
        cov = {
            "camera": 1.0 if camera_available else 0.0,
            "imu": 1.0 if motion_covered else 0.0,
            "width": round(s.width_coverage, 3),
        }
        lv = worst([i["level"] for i in ind[:3]])
        bandv = (
            "not_assessable"
            if not (camera_available or motion_covered)
            else {"low": "good", "moderate": "fair", "high": "poor", "not_assessable": "not_assessable"}[lv]
        )
        seg_cond.append({"segment": s, "band": bandv, "indicators": ind, "coverage": cov})
    return out, recs, seg_cond
