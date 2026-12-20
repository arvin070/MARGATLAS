"""M18 security tests against the real API + temporary PostgreSQL: authentication bypass attempts, role escalation,
cross-user access (IDOR), injection probes, sign-in throttling, security headers, disabled API docs, redacted
evidence by default with audited admin-only originals, and audit trail of security events. Synthetic data only."""

from __future__ import annotations

import hashlib
import io
import shutil
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401  (module-scoped fixtures: own cluster for this module)


@pytest.fixture(scope="module")
def sec(env, tmp_path_factory):  # noqa: F811
    from margatlas.backend.models import EvidenceFile, ProcessingRun, RoadDefect, User
    from margatlas.backend.security import hash_password
    from margatlas.package.synthetic import generate

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg needed for a package with video")
    p = generate(
        tmp_path_factory.mktemp("secpkg") / "s", seed=31, duration_s=20, with_video=True, video_size=(320, 180)
    )
    video = next(f.relative_to(p).as_posix() for f in p.rglob("*.mp4"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in sorted(p.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(p).as_posix())
    data = buf.getvalue()
    r = upload(env, "sur", data, hashlib.sha256(data).hexdigest())
    assert r.status_code == 201, r.text
    sid = r.json()["survey_id"]
    with env["S"]() as s:
        s.add(
            User(
                username="sur2",
                password_hash=hash_password(PW),
                role="surveyor",
                active=True,
                created_at=datetime.now(UTC),
            )
        )
        s.add(
            ProcessingRun(
                run_id="run_" + "Q" * 26,
                survey_id=sid,
                job_id=None,
                module="t",
                status="succeeded",
                run_record={},
                run_dir="/x",
                created_at=datetime.now(UTC),
            )
        )
        s.flush()
        s.add(
            RoadDefect(
                id="obj_" + "K" * 26,
                survey_id=sid,
                run_id="run_" + "Q" * 26,
                defect_class="pothole",
                status="resolved",
                lon=80.2,
                lat=13.0,
                position_sigma_m=1.0,
                record={"provenance": {"data_status": "synthetic"}},
            )
        )
        s.add(
            EvidenceFile(
                id="evd_" + "K" * 26,
                survey_id=sid,
                kind="video_frame",
                package_path=video,
                frame_index=20,
                record_id="obj_" + "K" * 26,
                reference={"bbox_px": [140, 100, 180, 130]},
            )
        )
        s.commit()
    c = env["c"]
    t2 = c.post("/auth/token", json={"username": "sur2", "password": PW}).json()["access_token"]
    return {"sid": sid, "h2": {"Authorization": f"Bearer {t2}"}}


def test_unauthenticated_requests_are_refused_on_every_protected_route(env):  # noqa: F811
    c = env["c"]
    public = {"/health", "/auth/token"}
    checked = 0
    for route in env["app"].routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or set()
        if not methods or path in public or path.startswith("/app"):
            continue
        url = path.replace("{", "").replace("}", "")  # placeholder values are fine: auth is checked first
        for m in methods - {"HEAD", "OPTIONS"}:
            r = c.request(m, url, headers={"Authorization": "Bearer forged-token"})
            assert r.status_code in (401, 422), (m, path, r.status_code)  # 422 only for body validation before auth
            if r.status_code == 401:
                checked += 1
            r = c.request(m, url)
            assert r.status_code in (401, 422), (m, path)
    assert checked >= 25


def test_expired_and_revoked_tokens(env):  # noqa: F811
    from margatlas.backend.models import ApiToken
    from margatlas.backend.security import token_sha

    c = env["c"]
    tok = c.post("/auth/token", json={"username": "view", "password": PW}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/me", headers=h).status_code == 200
    with env["S"]() as s:
        t = s.query(ApiToken).filter(ApiToken.token_sha256 == token_sha(tok)).one()
        t.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        s.commit()
    assert c.get("/me", headers=h).status_code == 401
    tok2 = c.post("/auth/token", json={"username": "view", "password": PW}).json()["access_token"]
    h2 = {"Authorization": f"Bearer {tok2}"}
    assert c.post("/auth/logout", headers=h2).json() == {"revoked": True}
    assert c.get("/me", headers=h2).status_code == 401


def test_role_escalation_is_refused(env, sec):  # noqa: F811
    c, h = env["c"], env["h"]
    assert (
        c.post(
            "/users", headers=h["view"], json={"username": "evil", "password": "x" * 12, "role": "admin"}
        ).status_code
        == 403
    )
    assert (
        c.post("/users", headers=h["eng"], json={"username": "evil", "password": "x" * 12, "role": "admin"}).status_code
        == 403
    )
    assert c.get("/audit", headers=h["eng"]).status_code == 403
    assert c.get("/evidence/evd_" + "K" * 26, headers=h["view"]).status_code == 403
    assert c.get("/evidence/evd_" + "K" * 26, headers=h["eng"], params={"unredacted": True}).status_code == 403
    assert c.post(f"/surveys/{sec['sid']}/process", headers=h["sur"], json={}).status_code == 403
    assert (
        c.post(
            "/history/interventions",
            headers=h["ana"],
            json={
                "survey_id": sec["sid"],
                "chainage_start_m": 0,
                "chainage_end_m": 1,
                "intervention": "other",
                "performed_on": "2026-01-01",
            },
        ).status_code
        == 403
    )


def test_surveyors_cannot_reach_other_surveyors_data(env, sec):  # noqa: F811
    c, h2, sid = env["c"], sec["h2"], sec["sid"]
    assert c.get(f"/surveys/{sid}", headers=h2).status_code == 404
    assert c.get(f"/surveys/{sid}/export/geojson", headers=h2).status_code == 404
    assert c.get(f"/surveys/{sid}/jobs", headers=h2).status_code == 404
    assert c.get("/layers/defects/obj_" + "K" * 26, headers=h2).status_code == 404
    assert c.get("/layers/defects", headers=h2, params={"survey_id": sid}).json()["features"] == []
    assert sid not in {s["survey_id"] for s in c.get("/overview", headers=h2).json()["surveys"]}
    assert c.get("/history/candidates", headers=h2, params={"survey_id": sid}).status_code == 404


def test_injection_probes_do_not_reach_sql(env, sec):  # noqa: F811
    c, h = env["c"], env["h"]
    for bad in ("1,2,3,4); DROP TABLE users;--", "80.1,13,80.3,13.1' OR '1'='1", "nan,nan,nan,nan"):
        assert c.get("/layers/hazards", headers=h["view"], params={"bbox": bad}).status_code == 422
    r = c.get("/layers/defects", headers=h["view"], params={"type": "pothole' OR '1'='1"})
    assert r.status_code == 200 and r.json()["features"] == []  # parameterised: the probe matches nothing
    r = c.get("/layers/defects", headers=h["view"], params={"survey_id": "x'; DELETE FROM surveys; --"})
    assert r.status_code == 200 and r.json()["features"] == []
    assert c.get("/me", headers=h["view"]).status_code == 200  # users table still intact
    assert c.get("/layers/defects", headers=h["view"], params={"limit": 10**9}).status_code == 422


def test_sign_in_throttling_and_audit(env):  # noqa: F811
    c = env["c"]
    for _ in range(5):
        assert c.post("/auth/token", json={"username": "lockme", "password": "wrong-password"}).status_code == 401
    r = c.post("/auth/token", json={"username": "lockme", "password": "wrong-password"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) == 900
    log = c.get("/audit", headers=env["h"]["admin"], params={"limit": 50}).json()
    assert any(a["action"] == "auth.locked" and a["object_id"] == "lockme" for a in log)


def test_security_headers_and_docs_disabled(env):  # noqa: F811
    c = env["c"]
    r = c.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_evidence_is_redacted_by_default_and_originals_are_audited(env, sec):  # noqa: F811
    import cv2
    import numpy as np

    c, h = env["c"], env["h"]
    url = "/evidence/evd_" + "K" * 26
    red = c.get(url, headers=h["eng"])
    assert red.status_code == 200 and red.headers["content-type"] == "image/jpeg"
    assert red.headers["x-redaction"].startswith("focus")
    orig = c.get(url, headers=h["admin"], params={"unredacted": True})
    assert orig.status_code == 200 and orig.headers["x-redaction"] == "none"
    a = cv2.imdecode(np.frombuffer(red.content, np.uint8), cv2.IMREAD_GRAYSCALE).astype(float)
    b = cv2.imdecode(np.frombuffer(orig.content, np.uint8), cv2.IMREAD_GRAYSCALE).astype(float)
    assert a.shape == b.shape
    outside = np.abs(np.diff(a[:60, :100], axis=1)).mean() / max(1e-6, np.abs(np.diff(b[:60, :100], axis=1)).mean())
    assert outside < 0.6  # detail outside the defect box removed (synthetic frames are smooth, so the ratio is loose)
    log = c.get("/audit", headers=h["admin"], params={"limit": 100}).json()
    acts = [(x["action"], x["object_id"]) for x in log]
    assert ("evidence.access_unredacted", "evd_" + "K" * 26) in acts
    assert ("evidence.unredacted_denied", "evd_" + "K" * 26) in acts
    kmz = c.get(f"/surveys/{sec['sid']}/export/kmz", headers=h["admin"])
    z = zipfile.ZipFile(io.BytesIO(kmz.content))
    jpg = [n for n in z.namelist() if n.endswith(".jpg")]
    assert jpg and z.read(jpg[0]) != orig.content  # exports carry the redacted frame, never the original
