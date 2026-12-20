"""M14 tests against a REAL temporary PostgreSQL cluster (initdb, user-level, unix socket): Alembic migrations,
authentication and roles, uploads (valid, duplicate, checksum mismatch, corrupt, zip-slip, invalid package,
oversize), idempotent processing and import, processing failures and recovery, spatial queries, evidence access,
human verification and the append-only audit trail. PostGIS-specific checks are SKIPPED when the extension is
not installed (they are not reported as passed)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
pytest.importorskip("psycopg")
if not shutil.which("initdb") or not shutil.which("pg_ctl"):
    pytest.skip("PostgreSQL server binaries (initdb, pg_ctl) not available", allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from margatlas.backend.config import Settings  # noqa: E402

PW = "correct-horse-battery"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    d = tmp_path_factory.mktemp("pg")
    sock = d / "s"
    sock.mkdir()
    port = _free_port()
    subprocess.run(["initdb", "-D", str(d / "data"), "-A", "trust", "-U", "postgres"], check=True, capture_output=True)
    subprocess.run(
        [
            "pg_ctl",
            "-D",
            str(d / "data"),
            "-o",
            f"-k {sock} -p {port} -c listen_addresses=''",
            "-l",
            str(d / "log"),
            "-w",
            "start",
        ],
        check=True,
        capture_output=True,
    )
    base = f"postgresql+psycopg://postgres@/postgres?host={sock}&port={port}"
    eng = create_engine(base, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text("CREATE DATABASE app"))
        c.execute(text("CREATE DATABASE migr"))
    eng.dispose()
    yield {"url": lambda db: f"postgresql+psycopg://postgres@/{db}?host={sock}&port={port}"}
    subprocess.run(["pg_ctl", "-D", str(d / "data"), "-m", "fast", "stop"], capture_output=True)


@pytest.fixture(scope="module")
def env(pg, tmp_path_factory):
    from margatlas.backend.api import create_app
    from margatlas.backend.db import make_engine, migrate, sessions
    from margatlas.backend.models import User
    from margatlas.backend.security import hash_password

    root = tmp_path_factory.mktemp("store")
    url = pg["url"]("app")
    migrate(url)
    st = Settings(database_url=url, storage_root=root, data_dir=root / "data", job_max_attempts=2)
    os.environ["MARGATLAS_ALLOW_TEST_HOOKS"] = "1"
    app = create_app(st)
    S = sessions(make_engine(url))
    with S() as s:
        for name, role in [
            ("admin", "admin"),
            ("eng", "engineer"),
            ("ana", "analyst"),
            ("sur", "surveyor"),
            ("view", "viewer"),
        ]:
            s.add(
                User(
                    username=name, password_hash=hash_password(PW), role=role, active=True, created_at=datetime.now(UTC)
                )
            )
        s.commit()
    c = TestClient(app)
    tok = {
        n: c.post("/auth/token", json={"username": n, "password": PW}).json()["access_token"]
        for n in ("admin", "eng", "ana", "sur", "view")
    }
    hdr = {n: {"Authorization": f"Bearer {t}"} for n, t in tok.items()}
    return {"c": c, "h": hdr, "S": S, "st": st, "url": url, "app": app}


@pytest.fixture(scope="module")
def pkg_zip(tmp_path_factory):
    from margatlas.package.synthetic import generate

    d = tmp_path_factory.mktemp("pkg")
    p = generate(d / "survey", seed=9, duration_s=60)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(p.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(p).as_posix())
    data = buf.getvalue()
    return {"bytes": data, "sha": hashlib.sha256(data).hexdigest(), "dir": p}


def upload(env, who, data, sha):
    return env["c"].post(
        "/surveys",
        headers=env["h"][who] | {"X-Content-SHA256": sha},
        files={"file": ("pkg.zip", data, "application/zip")},
    )


def test_migrations_upgrade_downgrade_upgrade(pg):
    from margatlas.backend.db import downgrade, migrate

    url = pg["url"]("migr")
    migrate(url)
    eng = create_engine(url)
    with eng.connect() as c:
        tabs = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
    assert {
        "users",
        "surveys",
        "processing_jobs",
        "hazard_records",
        "review_decisions",
        "audit_log",
        "evidence_files",
        "quality_measures",
    } <= tabs
    downgrade(url)
    with eng.connect() as c:
        left = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
    assert left <= {"alembic_version"}
    migrate(url)
    eng.dispose()


def test_auth_and_role_permissions(env):
    c, h = env["c"], env["h"]
    assert c.get("/me").status_code == 401
    assert c.get("/me", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/auth/token", json={"username": "eng", "password": "wrong-password"}).status_code == 401
    assert c.get("/me", headers=h["eng"]).json()["role"] == "engineer"
    assert (
        c.post("/users", headers=h["eng"], json={"username": "xu1", "password": PW, "role": "viewer"}).status_code
        == 403
    )
    assert (
        c.post("/users", headers=h["admin"], json={"username": "xu1", "password": PW, "role": "viewer"}).status_code
        == 201
    )
    assert (
        c.post("/users", headers=h["admin"], json={"username": "xu1", "password": PW, "role": "viewer"}).status_code
        == 409
    )
    assert (
        c.post(
            "/surveys", headers=h["view"] | {"X-Content-SHA256": "0" * 64}, files={"file": ("a.zip", b"x")}
        ).status_code
        == 403
    )
    assert c.get("/audit", headers=h["eng"]).status_code == 403
    t = c.post("/auth/token", json={"username": "xu1", "password": PW}).json()["access_token"]
    assert c.post("/auth/logout", headers={"Authorization": f"Bearer {t}"}).status_code == 200
    assert c.get("/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_uploads_valid_duplicate_and_invalid(env, pkg_zip, tmp_path):
    r = upload(env, "sur", pkg_zip["bytes"], pkg_zip["sha"])
    assert r.status_code == 201, r.text
    sid = r.json()["survey_id"]
    assert r.json()["data_status"] == "synthetic"
    d = upload(env, "ana", pkg_zip["bytes"], pkg_zip["sha"])
    assert d.status_code == 409 and d.json()["survey_id"] == sid
    assert upload(env, "sur", pkg_zip["bytes"], "a" * 64).status_code == 400  # checksum mismatch
    assert upload(env, "sur", pkg_zip["bytes"], "xyz").status_code == 400
    bad = b"PK\x03\x04 this is not a zip"
    assert upload(env, "sur", bad, hashlib.sha256(bad).hexdigest()).status_code == 422
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../etc/evil.txt", "x")
    zs = buf.getvalue()
    r = upload(env, "sur", zs, hashlib.sha256(zs).hexdigest())
    assert r.status_code == 422 and "unsafe path" in r.json()["detail"]
    tam = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(pkg_zip["bytes"])) as zin, zipfile.ZipFile(tam, "w") as zout:
        for i in zin.infolist():
            b = zin.read(i)
            zout.writestr(i, b + b"\n1,2,3\n" if i.filename == "gnss.csv" else b)  # breaks the manifest hash
    tb = tam.getvalue()
    r = upload(env, "sur", tb, hashlib.sha256(tb).hexdigest())
    assert r.status_code == 422 and r.json()["issues"], r.text
    from margatlas.backend.api import create_app

    small = TestClient(create_app(replace(env["st"], max_upload_mb=0)))
    tk = small.post("/auth/token", json={"username": "sur", "password": PW}).json()["access_token"]
    r = small.post(
        "/surveys",
        headers={"Authorization": f"Bearer {tk}", "X-Content-SHA256": pkg_zip["sha"]},
        files={"file": ("p.zip", pkg_zip["bytes"])},
    )
    assert r.status_code == 413
    # surveyors see only their own surveys; viewers see all
    assert [s["survey_id"] for s in env["c"].get("/surveys", headers=env["h"]["sur"]).json()] == [sid]
    env["sid"] = sid


def test_processing_idempotent_import_and_resume(env):
    from margatlas.backend.jobs import work_once

    c, h, sid = env["c"], env["h"], env["sid"]
    a = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "run-1"}, json={})
    b = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "run-1"}, json={})
    assert (
        a.status_code == 202
        and b.status_code == 200
        and a.json()["job_id"] == b.json()["job_id"]
        and b.json()["created"] is False
    )
    assert c.post(f"/surveys/{sid}/process", headers=h["view"], json={}).status_code == 403
    assert work_once(env["S"], 600) == "succeeded"
    j = c.get(f"/jobs/{a.json()['job_id']}", headers=h["eng"]).json()
    st = {x["stage"]: x for x in j["stages"]}
    assert (
        j["status"] == "succeeded"
        and st["ingest"]["status"] == "ran"
        and st["width"]["status"] == "skipped"
        and st["width"]["reason"]
    )
    assert c.get(f"/surveys/{sid}", headers=h["eng"]).json()["status"] == "processed"
    segs = c.get("/segments", headers=h["view"], params={"survey_id": sid}).json()["features"]
    assert segs and segs[0]["geometry"]["type"] == "LineString"
    k = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "run-2"}, json={})
    assert work_once(env["S"], 600) == "succeeded"
    j2 = c.get(f"/jobs/{k.json()['job_id']}", headers=h["eng"]).json()
    assert {x["status"] for x in j2["stages"] if x["stage"] in ("ingest", "align", "motion")} == {
        "reused"
    }  # reproducible / resumable


def test_processing_failure_and_recovery(env):
    from margatlas.backend.jobs import claim, work_once
    from margatlas.backend.models import AuditLog, ProcessingJob

    c, h, sid = env["c"], env["h"], env["sid"]
    j = c.post(
        f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "fail-1"}, json={"fail_at_stage": "motion"}
    ).json()["job_id"]
    assert work_once(env["S"], 600) == "queued"  # attempt 1 failed, re-queued
    assert work_once(env["S"], 600) == "failed"  # max_attempts 2
    r = c.get(f"/jobs/{j}", headers=h["eng"]).json()
    assert r["status"] == "failed" and "motion" in r["error"] and any(s["status"] == "failed" for s in r["stages"])
    assert c.get(f"/surveys/{sid}", headers=h["eng"]).json()["status"] == "failed"
    assert c.post(f"/jobs/{j}/retry", headers=h["ana"]).status_code == 403
    assert c.post(f"/jobs/{j}/retry", headers=h["eng"]).json()["status"] == "queued"
    with env["S"]() as s:  # simulate a crashed worker: running with an expired lease
        jj = s.get(ProcessingJob, j)
        jj.status, jj.params, jj.lease_until, jj.worker = (
            "running",
            {},
            datetime.now(UTC) - timedelta(seconds=5),
            "dead-worker",
        )
        s.commit()
        got = claim(s, 600, "w2")
        assert got is not None and got.id == j and got.worker == "w2"
    with env["S"]() as s:
        assert (
            s.query(AuditLog).filter(AuditLog.action == "job.recovered_stale_lease", AuditLog.object_id == j).count()
            == 1
        )
    from margatlas.backend.jobs import run_job

    assert run_job(env["S"], j) == "succeeded"


def _seed_points(env):
    from margatlas.backend.models import HazardRow, ProcessingRun

    with env["S"]() as s:
        s.merge(
            ProcessingRun(
                run_id="run_" + "T" * 26,
                survey_id=env["sid"],
                job_id=None,
                module="test",
                status="succeeded",
                run_record={},
                run_dir="/x",
                created_at=datetime.now(UTC),
            )
        )
        s.flush()
        for i, (lon, lat, conf) in enumerate(
            [(80.2000, 13.0000, 0.9), (80.2005, 13.0000, 0.4), (80.2100, 13.0100, 0.8)]
        ):
            s.merge(
                HazardRow(
                    id=f"hzd_TEST{i:022d}",
                    survey_id=env["sid"],
                    run_id="run_" + "T" * 26,
                    hazard_type="pothole",
                    chainage_m=float(i),
                    detection_confidence=conf,
                    evidence_status="camera_only",
                    review_priority_level="P2",
                    review_status="unreviewed",
                    lon=lon,
                    lat=lat,
                    position_sigma_m=1.5,
                    record={"hazard_id": f"hzd_TEST{i:022d}"},
                )
            )
        s.commit()


def test_spatial_queries(env):
    _seed_points(env)
    c, h = env["c"], env["h"]
    near = c.get("/layers/hazards", headers=h["view"], params={"lon": 80.2, "lat": 13.0, "radius_m": 100}).json()
    ids = {f["properties"]["id"] for f in near["features"]}
    assert {
        "hzd_TEST" + "0" * 22,
        "hzd_TEST" + "0" * 21 + "1",
    } <= ids and "hzd_TEST" + "0" * 21 + "2" not in ids  # 54 m in, ~1.5 km out
    box = c.get("/layers/hazards", headers=h["view"], params={"bbox": "80.205,13.005,80.215,13.015"}).json()
    assert {f["properties"]["id"] for f in box["features"]} == {"hzd_TEST" + "0" * 21 + "2"}
    conf = c.get(
        "/layers/hazards", headers=h["view"], params={"lon": 80.2, "lat": 13.0, "radius_m": 100, "min_confidence": 0.5}
    ).json()
    assert len(conf["features"]) == 1
    assert c.get("/layers/hazards", headers=h["view"], params={"bbox": "1,2,3"}).status_code == 422
    assert c.get("/layers/hazards", headers=h["view"], params={"lon": 80.2, "lat": 13.0}).status_code == 422
    assert near["spatial_backend"] in ("postgis", "lonlat_index")


def test_postgis_backend_if_available(env):
    from margatlas.backend.db import has_postgis

    if not has_postgis(env["app"].state.engine):
        pytest.skip("PostGIS extension not installed on this PostgreSQL server (docker-compose uses postgis/postgis)")
    with env["app"].state.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM hazard_records WHERE geom IS NOT NULL")).scalar() >= 3


def test_evidence_access_and_privacy(env, pkg_zip):
    from margatlas.backend.models import AuditLog, EvidenceFile

    with env["S"]() as s:
        s.merge(
            EvidenceFile(
                id="evd_" + "E" * 26,
                survey_id=env["sid"],
                kind="imu_window",
                package_path="imu.csv",
                t_start_ns=0,
                t_end_ns=9 * 10**18,
                reference={},
            )
        )
        s.merge(
            EvidenceFile(
                id="evd_" + "F" * 26,
                survey_id=env["sid"],
                kind="imu_window",
                package_path="../../etc/passwd",
                reference={},
            )
        )
        s.commit()
    c, h = env["c"], env["h"]
    r = c.get("/evidence/evd_" + "E" * 26, headers=h["eng"])
    assert r.status_code == 200 and r.text.startswith("t_mono_ns") or "sensor" in r.text.splitlines()[0]
    assert c.get("/evidence/evd_" + "E" * 26, headers=h["view"]).status_code == 403  # unredacted data: restricted
    assert c.get("/evidence/evd_" + "F" * 26, headers=h["eng"]).status_code == 404  # no path traversal
    assert c.get("/evidence/evd_" + "Z" * 26, headers=h["eng"]).status_code == 404
    with env["S"]() as s:
        assert s.query(AuditLog).filter(AuditLog.action == "evidence.access").count() >= 2


def test_human_verification_and_append_only_audit(env):
    from margatlas.contracts.derived import ReviewEvent

    c, h = env["c"], env["h"]
    hid = "hzd_TEST" + "0" * 22
    body = {"target_layer": "hazards", "target_id": hid, "action": "confirm", "expected_status": "unreviewed"}
    assert c.post("/reviews", headers=h["ana"], json=body).status_code == 403  # analysts cannot confirm
    assert (
        c.post("/reviews", headers=h["ana"], json=body | {"action": "comment", "comment": "looks deep"}).status_code
        == 201
    )
    r = c.post("/reviews", headers=h["eng"], json=body)
    assert r.status_code == 201 and r.json()["new_status"] == "confirmed"
    assert c.post("/reviews", headers=h["eng"], json=body | {"action": "reject"}).status_code == 409  # stale view
    assert (
        c.post(
            "/reviews", headers=h["eng"], json=body | {"action": "correct", "expected_status": "confirmed"}
        ).status_code
        == 422
    )
    rec = c.get(f"/layers/hazards/{hid}", headers=h["view"]).json()
    assert rec["feature"]["properties"]["review_status"] == "confirmed" and [x["action"] for x in rec["reviews"]] == [
        "comment",
        "confirm",
    ]
    exp = c.get("/reviews/export", headers=h["eng"], params={"survey_id": env["sid"]}).text.splitlines()
    assert [ReviewEvent.model_validate_json(x).action for x in exp] == ["comment", "confirm"]
    log = c.get("/audit", headers=h["admin"]).json()
    assert any(a["action"] == "review.confirm" for a in log) and any(a["action"] == "survey.upload" for a in log)
    eng = create_engine(env["url"])
    for sql in ("UPDATE audit_log SET action = 'x'", "DELETE FROM review_decisions"):
        with eng.connect() as conn, pytest.raises(Exception, match="append-only"):
            conn.execute(text(sql))
    eng.dispose()
    json.dumps(log)


# ---------------------------------------------------------------- M15 dashboard support endpoints


def test_dashboard_overview_alignment_jobs_and_conditions(env):
    c, h, sid = env["c"], env["h"], env["sid"]
    ov = c.get("/overview", headers=h["view"]).json()
    s = next(x for x in ov["surveys"] if x["survey_id"] == sid)
    assert s["data_status"] == "synthetic" and s["status"] in ("processed", "failed", "validated")
    assert s["road_length_m"] is not None and s["road_length_m"] > 50  # M03 smoothed geodesic length is imported
    assert set(s["counts"]) == {"hazards", "defects", "assets", "width", "motion"}
    assert (
        ov["totals"]["surveys_by_data_status"]["synthetic"] >= 1 and ov["totals"]["road_length_m"] >= s["road_length_m"]
    )
    assert c.get("/overview", headers=h["sur"]).json()["surveys"][0]["survey_id"] == sid  # surveyor sees own upload
    al = c.get(f"/surveys/{sid}/alignment", headers=h["view"]).json()
    assert al["length_m"] == s["road_length_m"] and al["geojson"]["type"] == "FeatureCollection"
    assert c.get("/surveys/svy_NOPE/alignment", headers=h["view"]).status_code == 404
    jobs = c.get(f"/surveys/{sid}/jobs", headers=h["view"]).json()
    assert jobs and all({"job_id", "status", "stages", "attempts"} <= set(j) for j in jobs)
    assert all("trace" not in st for j in jobs for st in j["stages"])
    conds = c.get(f"/surveys/{sid}/segment-conditions", headers=h["view"]).json()
    segs = c.get("/segments", headers=h["view"], params={"survey_id": sid}).json()["features"]
    assert len(conds) == len(segs) and all(x["contract"] == "margatlas.SegmentCondition" for x in conds)
    hz = c.get("/layers/hazards", headers=h["view"], params={"survey_id": sid}).json()["features"]
    assert hz and all(f["properties"]["survey_data_status"] == "synthetic" for f in hz)
    assert c.get("/users", headers=h["eng"]).status_code == 403
    users = c.get("/users", headers=h["admin"]).json()
    assert {u["role"] for u in users} >= {"admin", "engineer", "analyst", "surveyor", "viewer"}
    assert all("password_hash" not in u for u in users)


def test_review_history_endpoint(env):
    c, h = env["c"], env["h"]
    hid = "hzd_TEST" + "0" * 22
    hist = c.get("/reviews", headers=h["view"], params={"target_layer": "hazards", "target_id": hid}).json()
    assert [(x["action"], x["reviewer"]) for x in hist][:2] == [("comment", "ana"), ("confirm", "eng")]
    assert hist[1]["previous_status"] == "unreviewed" and hist[1]["new_status"] == "confirmed"
    assert (
        c.get("/reviews", headers=h["view"], params={"target_layer": "hazards", "target_id": "hzd_X"}).status_code
        == 404
    )
    assert c.get("/reviews", headers=h["view"], params={"target_layer": "nope", "target_id": hid}).status_code == 422


def test_recommendation_approval_is_engineer_only_and_persistent(env):
    from margatlas.backend.models import RecommendationRow

    c, h, sid = env["c"], env["h"], env["sid"]
    rid = "irec_" + "T" * 26
    with env["S"]() as s:
        s.merge(
            RecommendationRow(
                id=rid,
                survey_id=sid,
                run_id="run_" + "T" * 26,
                intervention="surface_repair_inspection",
                approval_status="pending_engineer_review",
                record={"recommendation_id": rid, "approval_status": "pending_engineer_review"},
            )
        )
        s.commit()
    body = {
        "target_layer": "recommendations",
        "target_id": rid,
        "action": "confirm",
        "expected_status": "pending_engineer_review",
    }
    assert c.post("/reviews", headers=h["ana"], json=body).status_code == 403
    assert c.post("/reviews", headers=h["view"], json=body | {"action": "comment", "comment": "x"}).status_code == 403
    assert (
        c.post("/reviews", headers=h["eng"], json=body | {"action": "correct", "corrections": {"a": 1}}).status_code
        == 422
    )
    assert (
        c.post("/reviews", headers=h["ana"], json=body | {"action": "comment", "comment": "check site"}).status_code
        == 201
    )
    r = c.post("/reviews", headers=h["eng"], json=body)
    assert r.status_code == 201 and r.json()["new_status"] == "approved_by_engineer"
    assert c.post("/reviews", headers=h["eng"], json=body | {"action": "reject"}).status_code == 409  # stale view
    recs = c.get("/recommendations", headers=h["view"], params={"survey_id": sid}).json()
    got = next(x for x in recs if x["recommendation_id"] == rid)
    assert got["approval_status"] == "approved_by_engineer"
    with env["S"]() as s:  # the pipeline record itself is not rewritten
        assert s.get(RecommendationRow, rid).record["approval_status"] == "pending_engineer_review"
    hist = c.get("/reviews", headers=h["view"], params={"target_layer": "recommendations", "target_id": rid}).json()
    assert [x["new_status"] for x in hist] == ["pending_engineer_review", "approved_by_engineer"]
    ov = c.get("/overview", headers=h["view"]).json()
    assert (
        next(x for x in ov["surveys"] if x["survey_id"] == sid)["recommendations_by_approval"]["approved_by_engineer"]
        == 1
    )


def test_built_dashboard_is_served_when_configured(env, tmp_path, monkeypatch):
    from margatlas.backend.api import create_app

    (tmp_path / "index.html").write_text('<!doctype html><div id="root"></div>')
    monkeypatch.setenv("MARGATLAS_FRONTEND_DIST", str(tmp_path))
    c = TestClient(create_app(env["st"]))
    r = c.get("/app/")
    assert r.status_code == 200 and 'id="root"' in r.text
    monkeypatch.setenv("MARGATLAS_FRONTEND_DIST", str(tmp_path / "missing"))
    assert TestClient(create_app(env["st"])).get("/app/").status_code == 404
