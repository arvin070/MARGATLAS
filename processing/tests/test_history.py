"""M17 historical survey intelligence on designed SYNTHETIC repeated surveys (no database): alignment, conservative
matching classes, new / persistent / potentially repaired defects (a missing detection never establishes repair),
asset matching, width and condition change, recurring hazards and maintenance history, invalid inputs."""

from __future__ import annotations

import pytest

pytest.importorskip("pyproj")

from pyproj import Geod  # noqa: E402

from margatlas.exports.collect import EvidenceRef, Item, SurveyData  # noqa: E402
from margatlas.history.align import align  # noqa: E402
from margatlas.history.compare import compare, road_history  # noqa: E402
from margatlas.history.match import family, match_layer  # noqa: E402

G = Geod(ellps="WGS84")
LAT0 = 13.0


def pt(along: float, lateral: float = 0.0) -> tuple[float, float]:
    """Point `along` metres east of 80.2 E on latitude 13 N, `lateral` metres north."""
    lon, lat, _ = G.fwd(80.2, LAT0, 90, along)
    if lateral:
        lon, lat, _ = G.fwd(lon, lat, 0, lateral)
    return lon, lat


def rec(layer, id_, cat, along, lateral=0.0, sigma=1.5, verified=False, evidence=True, chainage=None, **kw):
    lon, lat = pt(along, lateral) if along is not None else (None, None)
    return Item(
        layer=layer,
        id=id_,
        category=cat,
        lon=lon,
        lat=lat,
        chainage_m=chainage if chainage is not None else along,
        detection_confidence=0.8,
        position_sigma_m=sigma,
        radius_95_m=None,
        uncertainty_method="test",
        review_status="confirmed" if verified else kw.pop("review_status", "unreviewed"),
        verification="engineer_verified" if verified else "unverified",
        data_status="synthetic",
        model_version="test",
        created_utc="2026-01-01T00:00:00Z",
        run_id="run_T",
        evidence=[EvidenceRef("evd_" + id_, "video_frame", "v.mp4", 1, None, None, None)] if evidence else [],
        **kw,
    )


def survey(
    sid,
    start="2026-01-01T00:00:00Z",
    shift=0.0,
    lateral=0.0,
    length=500.0,
    reverse=False,
    jobs=True,
    detect=True,
    **items,
) -> SurveyData:
    n = 5
    segs = []
    for k in range(n):
        a0, a1 = k * length / n + shift, (k + 1) * length / n + shift
        c = [list(pt(a0, lateral)), list(pt((a0 + a1) / 2, lateral)), list(pt(a1, lateral))]
        segs.append(
            {
                "id": f"rseg_{sid}{k}",
                "run_id": "run_S",
                "chainage_start_m": k * length / n,
                "chainage_end_m": (k + 1) * length / n,
                "coordinates": c,
            }
        )
    if reverse:
        coords = [list(reversed(s["coordinates"])) for s in reversed(segs)]
        segs = [
            {
                **s,
                "id": f"rseg_{sid}{k}",
                "chainage_start_m": k * length / n,
                "chainage_end_m": (k + 1) * length / n,
                "coordinates": coords[k],
            }
            for k, s in enumerate(segs)
        ]
    stages = [
        {"stage": "damage_detection", "status": "ran" if detect else "skipped"},
        {"stage": "asset_detection", "status": "ran" if detect else "skipped"},
        {"stage": "hazards", "status": "ran"},
    ]
    return SurveyData(
        survey_id=sid,
        data_status="synthetic",
        status="processed",
        package_sha256="0" * 64,
        uploaded_at=start,
        uploaded_by="t",
        capture_started_utc=start,
        capture_ended_utc=start,
        device=None,
        capture_app_version=None,
        generated_utc=start,
        alignment={"run_id": "run_A", "length_m": length, "epsg": 32644, "lines": [], "summary": {}},
        segments=segs,
        segment_conditions=items.pop("conditions", []),
        defects=items.pop("defects", []),
        assets=items.pop("assets", []),
        hazards=items.pop("hazards", []),
        width=items.pop("width", []),
        motion=[],
        assessments=[],
        recommendations=[],
        reviews=[],
        jobs=[{"job_id": "j", "status": "succeeded", "created_at": start, "stages": stages}] if jobs else [],
        bbox=None,
    )


def status_of(res, layer, rid):
    return next(r for r in res["layers"][layer]["records"] if r["record_id"] == rid)


# ---------------------------------------------------------------- alignment


def test_alignment_same_road_same_direction():
    ref, new = survey("A"), survey("B", shift=-3.0, lateral=1.0)
    al, _ = align(ref, new)
    assert al.status == "aligned" and al.direction == "same" and al.overlap_fraction >= 0.95
    a, b = al.chainage_map
    assert b == pytest.approx(1.0, abs=0.01) and a == pytest.approx(-3.0, abs=0.5)  # ref = own - 3
    assert al.lateral_offset_median_m == pytest.approx(1.0, abs=0.1) and al.registration_sigma_m >= 0.5


def test_alignment_opposite_direction_and_other_road():
    ref = survey("A")
    al, _ = align(ref, survey("R", reverse=True))
    assert al.direction == "opposite" and al.chainage_map[1] == pytest.approx(-1.0, abs=0.01)
    far = survey("F", lateral=400.0)
    al2, _ = align(ref, far)
    assert al2.status == "not_comparable" and al2.chainage_map is None
    part = survey("P", shift=350.0)
    al3, _ = align(ref, part)
    assert al3.status in ("partial", "not_comparable") and (al3.overlap_fraction or 0) < 0.8
    nosegs = survey("N")
    nosegs.segments = []
    assert align(ref, nosegs)[0].status == "not_comparable"


# ---------------------------------------------------------------- defects


def defect_pair():
    ref = survey(
        "A",
        defects=[
            rec("defects", "D1", "pothole", 100, verified=True),
            rec("defects", "D2", "pothole", 200),
            rec("defects", "D3", "longitudinal_crack", 300),
            rec("defects", "D4", "pothole", 400),
            rec("defects", "D6", "pothole", 480),
            rec("defects", "D7", "pothole", 250, lateral=60.0),  # off the resurveyed road
            rec("defects", "D8", "pothole", 150, review_status="rejected"),
        ],
    )
    new = survey(
        "B",
        shift=-3.0,
        lateral=0.8,
        defects=[
            rec("defects", "N1", "pothole", 100.9, lateral=0.5, verified=True),
            rec("defects", "N2", "pothole", 201.5, lateral=0.3),
            rec("defects", "N3a", "longitudinal_crack", 300.4, lateral=0.8),
            rec("defects", "N3b", "longitudinal_crack", 301.0, lateral=0.9),
            rec("defects", "N5", "pothole", 450, lateral=0.8),
        ],
    )
    return ref, new


def test_defect_classes_statuses_and_no_automatic_repair():
    ref, new = defect_pair()
    decisions = [
        {
            "kind": "repair_confirmed",
            "reference_record_id": "D6",
            "survey_id": "B",
            "record_id": None,
            "comment": "patched",
            "created_at": "2026-03-01T00:00:00+00:00",
            "id": "hdc_1",
        }
    ]
    res = compare(ref, new, decisions)
    m = {x["reference_id"]: x for x in res["layers"]["defects"]["matches"]}
    assert m["D1"]["record_id"] == "N1" and m["D1"]["match_class"] == "confirmed"  # both verified, evidence, close
    assert m["D2"]["record_id"] == "N2" and m["D2"]["match_class"] == "probable"  # not verified
    assert m["D3"]["match_class"] == "uncertain" and any("almost as close" in r for r in m["D3"]["reasons"])
    s = lambda rid: status_of(res, "defects", rid)["status"]  # noqa: E731
    assert s("D1") == "persistent" and s("N1") == "persistent" and s("D2") == "persistent"
    assert s("D3") == "possibly_persistent"
    leftover = "N3b" if m["D3"]["record_id"] == "N3a" else "N3a"
    assert s(leftover) == "ambiguous_no_unique_match"  # never "new" while a candidate was in the gate
    assert s("D4") == "potentially_repaired"
    assert "not proof of repair" in " ".join(status_of(res, "defects", "D4")["notes"])
    assert s("N5") == "new"
    assert s("D6") == "repair_confirmed_by_engineer"  # only an engineer decision records a repair
    assert s("D7") == "not_redetected_outside_coverage"
    assert s("D8") == "excluded_rejected_by_engineer"
    all_statuses = {r["status"] for r in res["layers"]["defects"]["records"]}
    assert "repaired" not in all_statuses and "removed" not in all_statuses
    assert "forecast" in res["note"]


def test_missing_detection_without_detection_run_is_not_judged():
    ref, new = defect_pair()
    new_nodet = survey("B", shift=-3.0, lateral=0.8, detect=False, defects=new.defects)
    res = compare(ref, new_nodet)
    assert status_of(res, "defects", "D4")["status"] == "not_redetected_no_detection_run"
    ref_nodet = survey("A", detect=False, defects=ref.defects)
    res2 = compare(ref_nodet, new)
    assert status_of(res2, "defects", "N5")["status"] == "first_observed_no_prior_coverage"


def test_engineer_match_decisions_override_and_exclude():
    ref, new = defect_pair()
    dec = [
        {
            "kind": "match_reject",
            "reference_record_id": "D2",
            "record_id": "N2",
            "survey_id": "B",
            "created_at": "2026-02-01T00:00:00+00:00",
            "id": "h1",
        },
        {
            "kind": "match_confirm",
            "reference_record_id": "D3",
            "record_id": "N3b",
            "survey_id": "B",
            "created_at": "2026-02-01T00:00:00+00:00",
            "id": "h2",
        },
    ]
    res = compare(ref, new, dec)
    m = {x["reference_id"]: x for x in res["layers"]["defects"]["matches"]}
    assert "D2" not in m  # rejected pair is never re-proposed
    assert (
        m["D3"]["record_id"] == "N3b"
        and m["D3"]["match_class"] == "confirmed"
        and m["D3"]["engineer_decision"] == "match_confirm"
    )


def test_matching_respects_category_family_and_gate():
    ref = survey("A", defects=[rec("defects", "C1", "transverse_crack", 100), rec("defects", "P1", "pothole", 200)])
    new = survey("B", defects=[rec("defects", "C2", "alligator_crack", 100.5), rec("defects", "P2", "pothole", 230)])
    al, line = align(ref, new)
    ms = match_layer("defects", ref.defects, new.defects, line, al)
    assert [(m.reference_id, m.record_id, m.match_class) for m in ms] == [("C1", "C2", "probable")]  # crack family
    assert family("assets", "streetlight") != family("assets", "signboard")
    assert family("hazards", "pothole_candidate_imu") == family("hazards", "pothole") == "pothole"


def test_unpositioned_records_match_only_as_uncertain():
    ref = survey("A", defects=[rec("defects", "U1", "pothole", None, chainage=300.0, sigma=None)])
    new = survey("B", defects=[rec("defects", "U2", "pothole", None, chainage=302.0, sigma=None)])
    res = compare(ref, new)
    (m,) = res["layers"]["defects"]["matches"]
    assert m["match_class"] == "uncertain" and m["separation_m"] is None


def test_not_comparable_surveys_produce_no_matches():
    ref = survey("A", defects=[rec("defects", "D1", "pothole", 100)])
    far = survey("F", lateral=500.0, defects=[rec("defects", "X", "pothole", 100, lateral=500.0)])
    res = compare(ref, far)
    assert res["alignment"]["status"] == "not_comparable" and res["layers"]["defects"]["matches"] == []
    assert status_of(res, "defects", "D1")["status"] == "not_redetected_outside_coverage"


# ---------------------------------------------------------------- assets


def test_assets_present_in_both_and_absence_never_inferred():
    ref = survey(
        "A",
        assets=[rec("assets", "L1", "streetlight", 120, lateral=6), rec("assets", "S1", "signboard", 260, lateral=6)],
    )
    new = survey(
        "B",
        assets=[rec("assets", "L2", "streetlight", 121, lateral=6.5), rec("assets", "S2", "signboard", 380, lateral=6)],
    )
    res = compare(ref, new)
    s = lambda rid: status_of(res, "assets", rid)["status"]  # noqa: E731
    assert s("L1") == "present_in_both" and s("S1") == "not_redetected" and s("S2") == "newly_observed"
    assert "never inferred" in " ".join(status_of(res, "assets", "S1")["notes"])


# ---------------------------------------------------------------- width and condition


def widths(prefix, values, along0, step=4.0, sigma=0.1, lateral=0.0):
    return [
        rec(
            "width",
            f"{prefix}{i}",
            "cross_section",
            along0 + i * step,
            lateral=lateral,
            width_m=w,
            width_sigma_m=sigma if w is not None else None,
        )
        for i, w in enumerate(values)
    ]


def test_width_comparison_detects_only_significant_changes():
    ref = survey(
        "A",
        width=widths("a", [6.0, 6.1, 5.9, 6.0], 2)
        + widths("b", [6.0, 6.0, 6.1, 5.9], 27)
        + widths("c", [6.0, 6.0], 52),
    )
    new = survey(
        "B",
        width=widths("x", [5.0, 5.1, 4.9, 5.0], 2, lateral=0.5)
        + widths("y", [6.02, 5.98, 6.0, 6.05], 27, lateral=0.5)
        + widths("z", [5.0, 5.0, 5.0], 52, lateral=0.5),
    )
    rows = {r["chainage_start_m"]: r for r in compare(ref, new)["width"]}
    assert rows[0.0]["result"] == "narrower" and rows[0.0]["difference_m"] == pytest.approx(-1.0, abs=0.06)
    assert rows[25.0]["result"] == "no_detectable_change"
    assert rows[50.0]["result"] == "insufficient_data"  # only 2 reference samples


def test_condition_change_per_reference_segment():
    ref = survey(
        "A",
        conditions=[
            {"road_segment_id": "rseg_A0", "condition_band": "fair"},
            {"road_segment_id": "rseg_A1", "condition_band": "good"},
            {"road_segment_id": "rseg_A2", "condition_band": "not_assessable"},
        ],
    )
    new = survey(
        "B",
        conditions=[
            {"road_segment_id": "rseg_B0", "condition_band": "poor"},
            {"road_segment_id": "rseg_B1", "condition_band": "good"},
            {"road_segment_id": "rseg_B2", "condition_band": "fair"},
        ],
    )
    ch = {c["road_segment_id"]: c["change"] for c in compare(ref, new)["condition"]}
    assert ch == {
        "rseg_A0": "worsened",
        "rseg_A1": "unchanged",
        "rseg_A2": "not_comparable",
        "rseg_A3": "not_comparable",
        "rseg_A4": "not_comparable",
    }


# ---------------------------------------------------------------- recurring hazards and maintenance history


def test_recurring_hazards_across_three_surveys_and_timeline():
    h = lambda id_, along, cat="pothole_candidate_imu": rec("hazards", id_, cat, along, sigma=2.5, evidence=False)  # noqa: E731
    s1 = survey("A", "2026-01-01T00:00:00Z", hazards=[h("H1", 150), h("H2", 320, "rough_surface_candidate")])
    s2 = survey("B", "2026-04-01T00:00:00Z", shift=-2, hazards=[h("H3", 151.5), h("H4", 420)])
    s3 = survey("C", "2026-07-01T00:00:00Z", shift=1, hazards=[h("H5", 149), h("H6", 421)])
    interventions = [
        {
            "id": "mnt_1",
            "survey_id": "A",
            "chainage_start_m": 140.0,
            "chainage_end_m": 160.0,
            "intervention": "pothole_patching",
            "performed_on": "2026-02-10",
            "recorded_by_name": "eng",
        }
    ]
    recs = [
        {
            "recommendation_id": "irec_1",
            "survey_id": "A",
            "intervention": "surface_repair_inspection",
            "chainage_start_m": 100.0,
            "chainage_end_m": 200.0,
            "decisions": [
                {
                    "at": "2026-01-20T00:00:00+00:00",
                    "new_status": "approved_by_engineer",
                    "reviewer": "eng",
                    "comment": None,
                }
            ],
        }
    ]
    res = road_history(s1, [s2, s3], interventions=interventions, recommendations=recs)
    locs = res["recurring_hazard_locations"]
    at150 = next(x for x in locs if abs(x["reference_chainage_m"] - 150) < 5)
    assert at150["survey_count"] == 3 and at150["status"] in ("recurring", "possibly_recurring")
    at420 = next(x for x in locs if abs(x["reference_chainage_m"] - 420) < 5)
    assert at420["survey_count"] == 2 and [s["survey_id"] for s in at420["surveys"]] == ["B", "C"]
    assert not any(abs(x["reference_chainage_m"] - 320) < 5 for x in locs)  # seen once only: not recurring
    kinds = [t["kind"] for t in res["maintenance_timeline"]]
    assert kinds == ["recommendation_approved_by_engineer", "intervention_recorded"]  # date order
    assert res["maintenance_timeline"][1]["reference_chainage_start_m"] == 140.0


def test_potentially_repaired_notes_recorded_intervention():
    ref, new = defect_pair()
    ints = [
        {
            "id": "mnt_2",
            "survey_id": "A",
            "chainage_start_m": 395.0,
            "chainage_end_m": 405.0,
            "intervention": "pothole_patching",
            "performed_on": "2026-02-01",
        }
    ]
    res = compare(ref, new, interventions=ints)
    d4 = status_of(res, "defects", "D4")
    assert d4["status"] == "potentially_repaired"  # still only potentially: an intervention record is not a site check
    assert any("pothole_patching" in n for n in d4["notes"])


def test_comparison_always_runs_forwards_in_time():
    ref, new = defect_pair()  # A: 2026-01-01 (earlier), B: later
    new.capture_started_utc = "2026-06-01T00:00:00Z"
    res = compare(new, ref)  # caller passes the later survey first
    assert res["chronology"] == {
        "earlier_survey_id": "A",
        "later_survey_id": "B",
        "basis": "capture_started_utc",
        "swapped": True,
    }
    assert res["reference"]["survey_id"] == "A"
    assert (
        status_of(res, "defects", "D4")["status"] == "potentially_repaired"
        and status_of(res, "defects", "N5")["status"] == "new"
    )
    same = survey("S", start="2026-01-01T00:00:00Z")
    same.uploaded_at = "2026-01-02T00:00:00Z"
    r2 = compare(same, survey("A"))
    assert r2["chronology"]["earlier_survey_id"] == "A" and r2["chronology"]["basis"].startswith("uploaded_at")
