"""Audit finding F1: the API names models by registered id only, never by server path."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from margatlas.backend.model_store import ModelNotRegistered, list_models, resolve_model
from test_backend import PW, env, pg, upload  # noqa: F401


def _register(root: Path, model_id: str) -> Path:
    d = root / model_id
    d.mkdir(parents=True)
    (d / "model.pt").write_bytes(b"test double, not a model")
    card = {"model_id": model_id, "status": "test_double_not_a_model", "backend": "none",
            "weights_sha256": hashlib.sha256(b"test double, not a model").hexdigest()}  # fmt: skip
    (d / "model_card.json").write_text(json.dumps(card))
    return d


@pytest.mark.parametrize(
    "bad", ["", "..", "../x", "a/b", "/etc", "a\\b", ".hidden", "x" * 65, "a..b", "a b", "a\x00b", "\u00e4"]
)
def test_resolve_rejects_anything_but_one_safe_component(tmp_path, bad):
    with pytest.raises(ModelNotRegistered) as e:
        resolve_model(tmp_path, bad)
    assert str(tmp_path) not in str(e.value)


def test_resolve_and_list_registered_models(tmp_path):
    root = tmp_path / "models"
    d = _register(root, "rdd-test.1")
    (root / "no-card").mkdir()
    (root / "broken").mkdir()
    (root / "broken" / "model_card.json").write_text("{not json")
    (root / "stray.txt").write_text("x")
    assert resolve_model(root, "rdd-test.1") == d
    with pytest.raises(ModelNotRegistered, match="not registered"):
        resolve_model(root, "no-card")
    with pytest.raises(ModelNotRegistered, match="not registered"):
        resolve_model(root, "missing")
    listed = {m["model_id"]: m for m in list_models(root)}
    assert set(listed) == {"broken", "rdd-test.1"}
    assert listed["rdd-test.1"]["status"] == "test_double_not_a_model" and "error" in listed["broken"]
    assert not any(str(tmp_path) in json.dumps(m) for m in listed.values())
    assert list_models(tmp_path / "absent") == []


def _zip(p: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in sorted(p.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(p).as_posix())
    return buf.getvalue()


def test_api_takes_registered_ids_only(env, tmp_path):  # noqa: F811
    from margatlas.backend.jobs import enqueue, run_job
    from margatlas.backend.model_store import model_root
    from margatlas.backend.models import ProcessingJob, Survey, User
    from margatlas.package.synthetic import generate

    c, h, st = env["c"], env["h"], env["st"]
    data = _zip(generate(tmp_path / "pkg", seed=77, duration_s=30))
    sid = upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"]
    root = model_root(st)
    _register(root, "f1-test-model")
    secret = tmp_path / "outside"
    _register(secret.parent, secret.name)  # a well-formed model directory outside the root

    # the plan hashes weights: read-only roles may not run it
    assert c.get(f"/surveys/{sid}/plan", headers=h["view"]).status_code == 403
    assert c.get(f"/surveys/{sid}/plan", headers=h["sur"]).status_code == 403
    assert c.get("/models", headers=h["view"]).status_code == 403

    # paths are refused before anything is read
    for bad in (str(secret), "../outside", "/etc/passwd", "a/b"):
        assert c.get(f"/surveys/{sid}/plan", headers=h["eng"], params={"damage_model": bad}).status_code == 422
        r = c.post(f"/surveys/{sid}/process", headers=h["eng"], json={"damage_model": bad})
        assert r.status_code == 422
    r = c.get(f"/surveys/{sid}/plan", headers=h["eng"], params={"damage_model_dir": str(secret)})
    assert r.status_code == 400 and "no longer accepted" in r.json()["detail"]
    r = c.post(f"/surveys/{sid}/process", headers=h["eng"], json={"damage_model_dir": str(secret)})
    assert r.status_code == 422  # unknown field refused, not silently ignored

    # an unknown id is a 404 that reveals no path
    for call in (
        lambda: c.get(f"/surveys/{sid}/plan", headers=h["eng"], params={"damage_model": "nope"}),
        lambda: c.post(f"/surveys/{sid}/process", headers=h["eng"], json={"asset_model": "nope"}),
    ):
        r = call()
        assert r.status_code == 404 and "not registered" in r.json()["detail"]
        assert str(root) not in r.text and str(st.data_dir) not in r.text

    # a registered id works end to end
    listed = c.get("/models", headers=h["ana"]).json()["models"]
    assert [m["model_id"] for m in listed] == ["f1-test-model"] and str(root) not in json.dumps(listed)
    plan = c.get(f"/surveys/{sid}/plan", headers=h["eng"], params={"damage_model": "f1-test-model"}).json()
    assert plan["inspection"]["damage_model"]["status"] == "valid"
    assert plan["inspection"]["damage_model"]["model_id"] == "f1-test-model"
    r = c.post(f"/surveys/{sid}/process", headers=h["eng"] | {"Idempotency-Key": "f1-ok"},
               json={"damage_model": "f1-test-model"})  # fmt: skip
    assert r.status_code == 202
    with env["S"]() as s:
        j = s.get(ProcessingJob, r.json()["job_id"])
        assert j.params == {"damage_model": "f1-test-model"}
        j.status = "cancelled"  # not run here: the model is a test double
        s.commit()

    # a job stored before the fix with a server path fails permanently in the worker without reading the path
    with env["S"]() as s:
        sv, u = s.get(Survey, sid), s.query(User).filter(User.username == "eng").one()
        j, _ = enqueue(s, sv, {"damage_model_dir": str(secret)}, u.id, "f1-legacy", st.job_max_attempts)
        j.status, jid = "running", j.id
        s.commit()
    from margatlas.backend.settings_holder import set_settings

    set_settings(st)
    assert run_job(env["S"], jid) == "failed"
    with env["S"]() as s:
        j = s.get(ProcessingJob, jid)
        assert j.status == "failed" and "no longer accepted" in j.error and str(secret) not in j.error
