"""M23 inter-agent communication and shared intelligence: message delivery, duplicates, out-of-order arrival,
incompatible schemas, missing information, shared-state integrity (immutability, human records, permissions,
versions, lineage), isolation between surveys, replay recovery after an interrupted job, the complete six-agent
workflow on real engine outputs (SYNTHETIC survey, test-double detections) and the PostgreSQL store."""

from __future__ import annotations

import shutil

import pytest

from margatlas.agents.bus import Defer, MessageBus
from margatlas.agents.shared import (
    CrossSurvey,
    ImmutableRecord,
    MissingLineage,
    PermissionDenied,
    SharedStore,
    VersionConflict,
)
from margatlas.contracts.messaging import Lineage, MessageKind, Namespace

A, B = "svy_" + "A" * 26, "svy_" + "B" * 26
RUN = "apl_" + "R" * 26


@pytest.fixture
def store(tmp_path):
    return SharedStore.sqlite_file(tmp_path / "shared.sqlite")


def _sub(payload_key="k"):
    return {"record_key": payload_key, "record_type": "t", "content_sha256": "0" * 64, "data_status": "synthetic"}


# ================================================================ message delivery
def test_delivery_duplicates_and_capability_queries(store):
    bus = MessageBus(store, A, RUN)
    got: list[str] = []
    bus.subscribe("topic:x", "evidence_verification", lambda m, h: got.append(m.message_id))
    bus.subscribe("agent:uncertainty_assessment", "uncertainty_assessment", lambda m, h: got.append("direct"))
    r1 = bus.send("road_damage", MessageKind.evidence_submission, "topic:x", _sub(), correlation_id="c1")
    r2 = bus.send("road_damage", MessageKind.evidence_submission, "topic:x", _sub(), correlation_id="c1")
    assert r1.status == "delivered" and r2.status == "duplicate" and got == [r1.message_id]
    bus.send("road_damage", MessageKind.progress_update, "agent:uncertainty_assessment",
             {"task": "x", "state": "RUNNING"}, correlation_id="c1")  # fmt: skip
    assert got[-1] == "direct"
    envelope = bus.messages()[0]["envelope"]
    for f in ("message_id", "source", "destination", "survey_id", "run_id", "task_id", "created_utc",
              "schema_version", "evidence", "correlation_id"):  # fmt: skip
        assert f in envelope

    from margatlas.agents import default_registry

    reg = default_registry()
    answers = []

    def capabilities(m, h):
        q = m.payload
        h.publish(MessageKind.capability_response, f"agent:{m.source}",
                  {"query_message_id": m.message_id, "matches": reg.discover(q.get("capability"), q.get("tool"),
                                                                             q.get("contract"))})  # fmt: skip

    bus.subscribe("agent:master_survey_orchestrator", "master_survey_orchestrator", capabilities)
    bus.subscribe("agent:maintenance_planning", "maintenance_planning", lambda m, h: answers.append(m.payload))
    bus.send("maintenance_planning", MessageKind.capability_query, "agent:master_survey_orchestrator",
             {"contract": "HazardRecord"}, correlation_id="q1")  # fmt: skip
    assert {x["agent_id"] for x in answers[0]["matches"]} == {"road_condition_analysis"}


def test_incompatible_schema_and_invalid_payload_are_rejected(store):
    bus = MessageBus(store, A, RUN)
    failures = []
    bus.subscribe("agent:road_damage", "road_damage", lambda m, h: failures.append(m.payload["code"]))
    bus.subscribe("topic:x", "evidence_verification", lambda m, h: pytest.fail("must not be delivered"))
    m = bus.envelope("road_damage", MessageKind.evidence_submission, "topic:x", _sub(), correlation_id="c")
    assert bus.publish(m.model_copy(update={"schema_version": "2.0.0"})).status == "rejected"
    bad = bus.envelope("road_damage", MessageKind.evidence_submission, "topic:x", {"record_key": "x"},
                       correlation_id="c2")  # fmt: skip
    assert bus.publish(bad).status == "rejected"
    assert failures == ["SCHEMA_INCOMPATIBLE", "PAYLOAD_INVALID"]
    assert {r["status"] for r in bus.messages(MessageKind.evidence_submission)} == {"rejected"}


def test_out_of_order_messages_wait_for_their_information(store):
    bus = MessageBus(store, A, RUN)
    seen = []

    def handler(m, h):
        if h.ctx.get(m.payload["record_key"]) is None:
            raise Defer([m.payload["record_key"]], "candidate not yet known")
        seen.append(m.payload["record_key"])

    bus.subscribe("topic:defect.position", "sensor_fusion", handler)
    key = "visual_observations/cand_1"
    bus.send("geospatial_intelligence", MessageKind.evidence_submission, "topic:defect.position", _sub(key),
             correlation_id="cand_1")  # fmt: skip
    assert seen == [] and bus.stats["deferred"] == 1  # arrived before the candidate
    store.context(A, "road_damage").listeners.extend(bus.context.listeners)
    ctx = bus.context.as_principal("road_damage")
    ctx.write(Namespace.visual_observations, "cand_1", "candidate_defect", {"x": 1}, data_status="synthetic")
    assert seen == [key]  # delivered as soon as the information arrived

    bus.send("geospatial_intelligence", MessageKind.evidence_submission, "topic:defect.position",
             _sub("visual_observations/never"), correlation_id="cand_2")  # fmt: skip
    missing = bus.drain()
    assert [x["waiting_for"] for x in missing] == [["visual_observations/never"]]
    vf = bus.messages(MessageKind.validation_failure)
    assert vf and vf[-1]["envelope"]["payload"]["code"] == "MISSING_INFORMATION"


# ================================================================ shared-state integrity
def test_shared_state_integrity_rules(store):
    orch = store.context(A, "master_survey_orchestrator")
    raw = orch.write(Namespace.raw_data, "imu.csv", "file_reference", {"path": "imu.csv", "sha256": "1" * 64},
                     data_status="synthetic")  # fmt: skip
    with pytest.raises(ImmutableRecord):  # raw evidence references are write-once
        orch.write(Namespace.raw_data, "imu.csv", "file_reference", {"path": "imu.csv", "sha256": "2" * 64},
                   data_status="synthetic")  # fmt: skip
    dmg = store.context(A, "road_damage")
    with pytest.raises(PermissionDenied):  # outside its namespaces
        dmg.write(Namespace.recommendations, "r", "x", {}, data_status="synthetic")
    with pytest.raises(PermissionDenied):  # only humans verify
        dmg.write(Namespace.visual_observations, "c", "x", {}, data_status="human_verified")
    with pytest.raises(MissingLineage):
        dmg.write(Namespace.visual_observations, "c", "x", {}, data_status="synthetic",
                  lineage=Lineage(inputs=["raw_data/nope@1"]))  # fmt: skip
    v1 = dmg.write(Namespace.visual_observations, "c", "x", {"a": 1}, data_status="synthetic",
                   lineage=Lineage(inputs=[raw.key]))  # fmt: skip
    assert dmg.write(Namespace.visual_observations, "c", "x", {"a": 1}, data_status="synthetic").version == 1  # no-op
    v2 = dmg.write(Namespace.visual_observations, "c", "x", {"a": 2}, data_status="synthetic", expected_version=1)
    assert (v1.version, v2.version) == (1, 2) and len(dmg.history(Namespace.visual_observations, "c")) == 2
    with pytest.raises(VersionConflict):  # a stale writer
        dmg.write(Namespace.visual_observations, "c", "x", {"a": 3}, data_status="synthetic", expected_version=1)
    human = store.context(A, "human:eng")
    with pytest.raises(PermissionDenied):
        human.write(Namespace.visual_observations, "c", "x", {"a": 9}, data_status="human_verified")
    human.write(Namespace.review_decisions, "rev_1", "review_decision", {"record": v2.key, "decision": "confirmed"},
                data_status="human_verified", lineage=Lineage(inputs=[v2.key]))  # fmt: skip
    with pytest.raises(ImmutableRecord):
        human.write(Namespace.review_decisions, "rev_1", "review_decision", {"decision": "rejected"},
                    data_status="human_verified")  # fmt: skip
    assert [r.key for r in dmg.trace("review_decisions/rev_1@1")] == [
        "review_decisions/rev_1@1", "visual_observations/c@2"]  # fmt: skip


def test_concurrent_writers_never_lose_an_update(store):
    import threading

    ctx = store.context(A, "uncertainty_assessment")
    ctx.write(Namespace.uncertainty, "u", "x", {"n": 0}, data_status="synthetic")
    ok, conflicts = [], []

    def writer(i):
        try:
            ok.append(ctx.write(Namespace.uncertainty, "u", "x", {"n": i}, data_status="synthetic", expected_version=1))
        except VersionConflict:
            conflicts.append(i)

    ts = [threading.Thread(target=writer, args=(i,)) for i in range(1, 7)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ok) == 1 and len(conflicts) == 5 and ctx.latest(Namespace.uncertainty, "u").version == 2


# ================================================================ isolation between surveys
def test_no_cross_survey_contamination(store):
    a = store.context(A, "road_damage")
    b = store.context(B, "road_damage")
    a.write(Namespace.visual_observations, "c", "x", {"in": "A"}, data_status="synthetic")
    assert b.latest(Namespace.visual_observations, "c") is None and b.list() == []
    with pytest.raises(CrossSurvey):
        a.write(Namespace.visual_observations, "d", "x", {"survey_id": B}, data_status="synthetic")
    with pytest.raises(MissingLineage):  # a lineage key of survey A does not exist in survey B
        b.write(Namespace.visual_observations, "e", "x", {}, data_status="synthetic",
                lineage=Lineage(inputs=["visual_observations/c@1"]))  # fmt: skip
    bus_a, bus_b = MessageBus(store, A, RUN), MessageBus(store, B, RUN)
    bus_b.subscribe("topic:x", "evidence_verification", lambda m, h: pytest.fail("cross-survey delivery"))
    m = bus_a.envelope("road_damage", MessageKind.evidence_submission, "topic:x", _sub(), correlation_id="c")
    assert bus_b.publish(m).status == "rejected"
    assert bus_b.messages(MessageKind.evidence_submission) == [] and bus_a.messages() == []


# ================================================================ replay recovery
def test_replay_after_an_interrupted_job(store):
    calls = {"n": 0}

    class Crash(BaseException):  # not an Exception: like a killed worker, it escapes the bus
        pass

    def make(crash: bool):
        bus = MessageBus(store, A, RUN)

        def first(m, h):
            h.ctx.write(Namespace.geographic_estimates, "p", "pos", {"v": 1}, data_status="synthetic")
            h.publish(MessageKind.evidence_submission, "topic:step2", _sub("geographic_estimates/p"))

        def second(m, h):
            calls["n"] += 1
            if crash:
                raise Crash()
            h.ctx.write(Namespace.motion_events, "m", "motion", {"v": 2}, data_status="synthetic",
                        lineage=Lineage(inputs=["geographic_estimates/p@1"]))  # fmt: skip

        bus.subscribe("topic:step1", "geospatial_intelligence", first)
        bus.subscribe("topic:step2", "sensor_fusion", second)
        return bus

    bus = make(crash=True)
    with pytest.raises(Crash):
        bus.send("road_damage", MessageKind.evidence_submission, "topic:step1", _sub(), correlation_id="c")
    ctx = store.context(A, "system")
    assert ctx.latest(Namespace.geographic_estimates, "p") and ctx.latest(Namespace.motion_events, "m") is None
    bus2 = make(crash=False)  # a new worker over the same persistent store
    assert bus2.replay() >= 1
    assert ctx.latest(Namespace.motion_events, "m").version == 1
    assert ctx.latest(Namespace.geographic_estimates, "p").version == 1  # nothing duplicated
    assert bus2.replay() == 0  # everything processed


# ================================================================ the complete workflow on real engine outputs
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_complete_six_agent_workflow_is_traceable(tmp_path):
    from margatlas.agents import AgentContext, default_registry
    from margatlas.agents.adapters import default_tools
    from margatlas.agents.collab import run_collaboration
    from margatlas.agents.orchestrator import orchestrate
    from margatlas.package.synthetic import generate
    from test_agents import _calibrations, _fake_detect, _synthetic_detections, _test_model

    pkg = generate(tmp_path / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360),
                   video_fps=10)  # fmt: skip
    dev, mount = _calibrations(tmp_path)
    tools = default_tools()
    tools.replace("detect_damage", _fake_detect(_synthetic_detections(pkg, tmp_path)))
    reg = default_registry(tools)
    ctx = AgentContext(package=pkg, runs_dir=tmp_path / "runs", device_cal=dev, mount_cal=mount,
                       damage_model_dir=_test_model(tmp_path))  # fmt: skip
    plan, _res = orchestrate(ctx, reg)
    st = SharedStore.sqlite_file(tmp_path / "shared.sqlite")
    out = run_collaboration(st, plan.survey_id, plan.plan_id, pkg, dict(ctx.artefacts), device_cal=dev, mount_cal=mount)
    assert out["candidates"] >= 2 and len(out["review_requests"]) == out["candidates"]
    assert out["validation_failures"] == 0 and out["missing_information"] == []
    sc = st.context(plan.survey_id, "system")
    for rec in sc.list(Namespace.recommendations):
        chain = sc.trace(rec.key)
        producers = {r.producer for r in chain}
        assert producers == {"maintenance_planning", "uncertainty_assessment", "evidence_verification",
                             "road_damage", "geospatial_intelligence", "sensor_fusion"}  # fmt: skip
        cand = next(r for r in chain if r.namespace is Namespace.visual_observations)
        assert cand.lineage.engine_runs and cand.content["evidence"]  # back to engine runs and video frames
        assert rec.content["approval_status"] == "pending_engineer_review"
        ver = next(r for r in chain if r.namespace is Namespace.verification)
        assert ver.content["verdict"] == "consistent" and ver.content["model_prediction_only"] is True
    again = run_collaboration(st, plan.survey_id, plan.plan_id, pkg, dict(ctx.artefacts), device_cal=dev,
                              mount_cal=mount)  # fmt: skip
    assert again["stats"]["duplicates"] >= again["candidates"]  # re-running delivers nothing twice
    assert all(len(sc.history(r.namespace, r.record_id)) == 1 for r in sc.list())


# ================================================================ PostgreSQL store through the backend job
pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401


def test_backend_job_shares_state_in_postgres(env, tmp_path):  # noqa: F811
    import hashlib

    from margatlas.backend.jobs import work_once
    from margatlas.package.synthetic import generate
    from test_orchestration import _zip

    c, h = env["c"], env["h"]
    data = _zip(generate(tmp_path / "pkg", seed=23, duration_s=30))
    sid = upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"]
    j = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "m23"}, json={}).json()["job_id"]
    assert work_once(env["S"], 600) == "succeeded"
    col = c.get(f"/jobs/{j}/execution", headers=h["eng"]).json()
    with env["S"]() as s:
        st = SharedStore(s.get_bind())
    ctx = st.context(sid, "system")
    assert ctx.list(Namespace.raw_data) and ctx.list(Namespace.configuration)
    assert store_survey_ids(st) >= {sid}
    from sqlalchemy import text

    with st.engine.begin() as conn, pytest.raises(Exception, match="append-only"):
        conn.execute(text("UPDATE shared_records SET content = '{}'"))  # immutable in the database too
    assert col["status"] == "succeeded"


def store_survey_ids(st: SharedStore) -> set[str]:
    from sqlalchemy import select

    from margatlas.agents.shared import RECORDS

    with st.engine.connect() as c:
        return {r[0] for r in c.execute(select(RECORDS.c.survey_id).distinct())}
