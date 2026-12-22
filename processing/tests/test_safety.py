"""M25 road-safety and maintenance intelligence: explainable configurable priorities, inspection recommendation
categories, observed-evidence-only categories, history labels, and the CoWorker's new questions in English and Tamil
(grounded, cited, permission-filtered, abstaining when information is missing, refusing crash / safety claims).
SYNTHETIC surveys only."""

from __future__ import annotations

import json

import pytest

from margatlas.safety.engine import NOT_ASSESSED, Inputs, PriorityConfig, assess

SID = "svy_" + "S" * 26


def _a(i: str, t="pothole", sev="high", ch=100.0, lon=80.0, lat=13.0) -> dict:
    return {"id": f"hza_{i * 26}", "hazard_assessment_id": f"hza_{i * 26}", "subject_id": f"hzd_{i * 26}",
            "hazard_type": t, "category": "surface_defect", "severity_level": sev, "chainage_m": ch,
            "inspection_priority_level": "P2", "position": {"type": "Point", "coordinates": [lon, lat]}}  # fmt: skip


SCHOOL = {"id": "ctx_" + "K" * 26, "kind": "school", "name": "School K", "lon": 80.0003, "lat": 13.0,
          "source": "test", "licence": "n/a", "data_status": "synthetic"}  # fmt: skip


# ================================================================ engine
def test_scores_are_explainable_and_configurable(tmp_path):
    x = Inputs(SID, "synthetic", [_a("A"), _a("B", "edge_failure_candidate", "moderate", 130.0)], context=[SCHOOL])
    rep = assess(x, PriorityConfig())
    for it in rep["items"]:
        assert it["score"] == round(sum(f["contribution"] for f in it["factors"]), 2)
        assert all(f["explanation"] for f in it["factors"])
    top = rep["items"][0]
    assert {f["factor"] for f in top["factors"]} >= {"defect_category", "severity", "near_school", "concentration"}
    assert "not an official road-safety rating" in rep["disclaimer"].lower()
    cfg = PriorityConfig().model_copy(update={"vru_context": {"school": 50, "bus_stop": 0, "crossing": 0}})
    (tmp_path / "w.json").write_text(cfg.model_dump_json())
    rep2 = assess(x, PriorityConfig.load(tmp_path / "w.json"))
    assert rep2["items"][0]["score"] > top["score"] and rep2["config_digest"] != rep["config_digest"]
    with pytest.raises(ValueError):
        PriorityConfig.model_validate({"unknown_weight": 1})


def test_unconfirmed_vibration_candidates_rank_below_seen_defects():
    """Audit F4: a pothole felt by the IMU but never seen keeps a named, negative evidence discount, so it no longer
    ranks with visually confirmed defects; an engineer's confirmation removes the discount."""
    imu, seen, unver = (_a("V", "pothole_candidate_imu", ch=100.0), _a("S", ch=1000.0),
                        _a("U", "pothole_candidate_imu", ch=2000.0))  # fmt: skip
    ver = {"hzd_" + "V" * 26: {"verification_id": "vfy_V", "prediction_status": "vibration_only_unconfirmed"},
           "hzd_" + "S" * 26: {"verification_id": "vfy_S", "prediction_status": "supported"}}  # fmt: skip
    rep = assess(Inputs(SID, "synthetic", [imu, seen, unver], verification=ver), PriorityConfig())
    by = {i["hazard_id"][4]: i for i in rep["items"]}
    for k in "VU":
        it = by[k]
        disc = [f for f in it["factors"] if f["factor"] == "unconfirmed_evidence"]
        assert len(disc) == 1 and disc[0]["contribution"] == -20.0  # half of category 20 + severity 20
        assert "not visually confirmed" in disc[0]["explanation"] and it["score"] < 50 and it["level"] != "P2"
        assert it["score"] == round(sum(f["contribution"] for f in it["factors"]), 2)
    assert not any(f["factor"] == "unconfirmed_evidence" for f in by["S"]["factors"])
    assert by["S"]["score"] > by["V"]["score"] and [i["hazard_id"][4] for i in rep["items"]][0] == "S"

    conf = assess(Inputs(SID, "synthetic", [imu], verification=ver, engineer={"hzd_" + "V" * 26: "confirmed"}),
                  PriorityConfig())["items"][0]  # fmt: skip
    assert not any(f["factor"] == "unconfirmed_evidence" for f in conf["factors"])
    full = assess(Inputs(SID, "synthetic", [imu], verification=ver),
                  PriorityConfig(unconfirmed_vibration_weight=1.0))["items"][0]  # fmt: skip
    assert not any(f["factor"] == "unconfirmed_evidence" for f in full["factors"])
    with pytest.raises(ValueError):
        PriorityConfig(unconfirmed_vibration_weight=1.5)


@pytest.mark.parametrize("lang", ["en", "ta"])
def test_coworker_shows_the_unconfirmed_discount_as_a_negative_grounded_number(lang):
    from margatlas.coworker.answer import compose_with_values, ungrounded_numbers
    from margatlas.coworker.tools import ToolResult

    it = assess(Inputs(SID, "synthetic", [_a("V", "pothole_candidate_imu")]), PriorityConfig())["items"][0]
    res = ToolResult("explain_priority", {"survey_id": SID}, language=lang)
    row = {"citation": "C1", "hazard_citation": None, "level": it["level"], "score": it["score"],
           "category_label": it["category_label"], "chainage_m": it["chainage_m"], "severity": it["severity"],
           "verification": it["verification"], "engineer_status": it["engineer_status"],
           "factors": [{k: f[k] for k in ("factor", "contribution", "explanation")} for f in it["factors"]]}  # fmt: skip
    res.rows.append(row)
    res.facts = {"items": 1, "config_version": "1.1.0"}
    text, allowed = compose_with_values(res)
    assert "unconfirmed evidence: -20.0" in text and "+-" not in text
    assert ungrounded_numbers(text, allowed) == []


def test_observed_evidence_only_and_human_decisions():
    x = Inputs(SID, "synthetic", [_a("A"), _a("B"), _a("C", t="speed_hump_candidate")],
               engineer={"hzd_" + "A" * 26: "rejected", "hzd_" + "B" * 26: "confirmed"})  # fmt: skip
    rep = assess(x, PriorityConfig())
    assert [e["reason"] for e in rep["excluded"]] == [
        "rejected by an engineer",
        "hazard type speed_hump_candidate has no M25 category",
    ]
    b = rep["items"][0]
    assert b["engineer_status"] == "confirmed" and any(f["factor"] == "engineer_verification" for f in b["factors"])
    assert {n["category"] for n in rep["not_assessed"]} == set(NOT_ASSESSED)
    gen = {r["category"]: r for r in rep["recommendations"]}
    assert (
        gen["drainage_inspection"]["approval_status"] == "not_generated"
        and "not inferred" in gen["drainage_inspection"]["reason"]
    )
    assert gen["signage_inspection"]["approval_status"] == "not_generated"
    assert gen["surface_repair_inspection"]["approval_status"] == "pending_engineer_review"
    assert gen["pedestrian_infrastructure_review"]["approval_status"] == "not_generated"  # no context data: no claim


def test_pedestrian_and_speed_reviews_need_evidence_near_a_vru_place():
    near = [_a(c, ch=100.0 + 10 * k, lon=80.0 + 0.0001 * k) for k, c in enumerate("ABC")]
    rep = assess(Inputs(SID, "synthetic", near, context=[SCHOOL]), PriorityConfig())
    gen = {r["category"]: r for r in rep["recommendations"]}
    assert len(gen["pedestrian_infrastructure_review"]["items"]) == 3
    assert len(gen["speed_management_engineering_review"]["items"]) == 3
    assert "no speed or crash claim" in gen["speed_management_engineering_review"]["items"][0]["why"]
    rep2 = assess(Inputs(SID, "synthetic", near[:2], context=[SCHOOL]), PriorityConfig())
    assert {r["category"]: r for r in rep2["recommendations"]}["speed_management_engineering_review"][
        "approval_status"
    ] == "not_generated"


def test_history_labels_keep_their_uncertainty():
    h = {"hzd_" + "A" * 26: {"status": "recurring", "match_class": "probable", "reference_id": "hzd_old"},
         "hzd_" + "B" * 26: {"status": "ambiguous_no_unique_match", "match_class": None, "reference_id": None}}  # fmt: skip
    resolved = [{"hazard_id": "hzd_gone", "status": "potentially_resolved", "notes": ["site verification required"]}]
    rep = assess(Inputs(SID, "synthetic", [_a("A"), _a("B"), _a("C")], history=h, history_available=True,
                        resolved=resolved), PriorityConfig())  # fmt: skip
    st = {i["hazard_id"][4]: i["history"] for i in rep["items"]}
    assert st["A"] == {"status": "persistent", "match_class": "probable", "reference_id": "hzd_old"}
    assert st["B"]["status"] == "possibly_persistent" and st["C"]["status"] == "not_compared"
    assert rep["history"]["potentially_resolved"] == resolved and "no deterioration forecast" in rep["history"]["note"]
    no = assess(Inputs(SID, "synthetic", [_a("A")]), PriorityConfig())
    assert no["items"][0]["history"]["status"] == "not_compared" and no["history"]["available"] is False


# ================================================================ API + CoWorker on two processed SYNTHETIC surveys
pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401
from test_coworker import cw  # noqa: E402,F401

QUESTIONS = {
    "Which road segments require urgent inspection?": "urgent_inspection",
    "Where are potential hazards for two-wheeler riders?": "two_wheeler_hazards",
    "Which locations require pedestrian infrastructure review?": "pedestrian_review_locations",
    "Why was this road assigned a high inspection priority?": "explain_priority",
    "What has changed since the previous survey?": "changes_since_previous",
    "Generate an evidence-backed maintenance inspection report.": "maintenance_inspection_report",
    "எந்த சாலைப் பகுதிகளுக்கு அவசர ஆய்வு தேவை?": "urgent_inspection",
    "இருசக்கர வாகன ஓட்டிகளுக்கு ஆபத்துகள் எங்கே?": "two_wheeler_hazards",
    "பாதசாரி உள்கட்டமைப்பு மறுஆய்வு எங்கே தேவை?": "pedestrian_review_locations",
    "இந்தச் சாலைக்கு ஏன் அதிக ஆய்வு முன்னுரிமை?": "explain_priority",
    "முந்தைய ஆய்வுக்குப் பிறகு என்ன மாறியது?": "changes_since_previous",
    "பராமரிப்பு ஆய்வு அறிக்கை தயார் செய்": "maintenance_inspection_report",
}


def _exists(s, layer: str, rid: str) -> bool:
    from margatlas.backend.models import AssessmentRow, ContextFeature, HazardRow, Survey

    model = {"assessments": AssessmentRow, "hazards": HazardRow, "context": ContextFeature, "surveys": Survey}[layer]
    return s.get(model, rid) is not None


def test_safety_report_through_the_api(env, cw):  # noqa: F811
    c, h = env["c"], env["h"]
    rep = c.get(f"/surveys/{cw['B']}/safety", headers=h["view"]).json()
    assert rep["items"] and rep["previous_survey_id"] == cw["A"] and rep["history"]["available"]
    assert all(r["approval_status"] in ("pending_engineer_review", "not_generated") for r in rep["recommendations"])
    with env["S"]() as s:
        for it in rep["items"]:
            assert _exists(s, "assessments", it["assessment_id"]) and _exists(s, "hazards", it["hazard_id"])
            assert it["score"] == round(sum(f["contribution"] for f in it["factors"]), 2)
    hist = {i["history"]["status"] for i in rep["items"]}
    assert hist <= {"new", "persistent", "possibly_persistent", "first_observed"}
    assert all(r["status"] == "potentially_resolved" for r in rep["history"]["potentially_resolved"])
    assert c.get(f"/surveys/{cw['B']}/safety", headers=cw["outsider"]).status_code == 404


def test_coworker_answers_the_m25_questions_grounded_in_english_and_tamil(env, cw):  # noqa: F811
    c, h = env["c"], env["h"]
    with env["S"]() as s:
        for q, tool in QUESTIONS.items():
            r = c.post("/coworker/ask", headers=h["eng"], json={"question": q, "survey_id": cw["B"]}).json()
            assert r["tool_call"] and r["tool_call"]["tool"] == tool, (q, r.get("interpretation"))
            assert not r["refused"] and r["citations"], q
            for x in r["citations"]:
                assert _exists(s, x["layer"], x["record_id"]), x
                assert f"[{x['id']}]" in r["answer_markdown"] or x["layer"] in ("surveys", "context")
            assert "withheld" not in r["answer_markdown"]
            ta = any("\u0b80" <= ch <= "\u0bff" for ch in q)
            assert r["language"] == ("ta" if ta else "en")
            if ta:
                assert any("\u0b80" <= ch <= "\u0bff" for ch in r["answer_markdown"].split("\n")[0]), q
            assert not any(
                p in r["answer_markdown"].lower() for p in ("is approved", "repair approved", "approved for")
            )


def test_coworker_refuses_safety_claims_and_abstains_without_information(env, cw):  # noqa: F811
    c, h = env["c"], env["h"]
    for q in ("What is the crash probability on this road?", "Is this road safe for two-wheelers?",
              "Give the safety rating of this segment", "இந்தச் சாலையில் விபத்து வாய்ப்பு என்ன?"):  # fmt: skip
        r = c.post("/coworker/ask", headers=h["eng"], json={"question": q, "survey_id": cw["B"]}).json()
        assert r["refused"] and r["tool_call"] is None, q
    r = c.post("/coworker/ask", headers=h["eng"],
               json={"question": "What has changed since the previous survey?", "survey_id": cw["A"]}).json()  # fmt: skip
    assert r["empty_reason"] and "no earlier survey" in r["empty_reason"] and not r["citations"]
    r2 = c.post("/coworker/ask", headers=cw["outsider"],
                json={"question": "Where are potential hazards for two-wheeler riders?", "survey_id": cw["B"]}).json()  # fmt: skip
    assert not r2["citations"] and "not found among the surveys you may read" in r2["answer_markdown"]
    r3 = c.post("/coworker/ask", headers=h["eng"], json={"question": "Where are hazards for riders?"}).json()
    assert r3.get("clarification_needed") and "Which survey" in r3["answer_markdown"]
    r4 = c.post("/coworker/ask", headers=h["eng"], json={"question": "இருசக்கர ஆபத்துகள் எங்கே?"}).json()
    assert r4.get("clarification_needed") and "ஆய்வு" in r4["answer_markdown"]
    json.dumps(r4)
