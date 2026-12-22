"""M27 integration regressions found by the end-to-end run."""

from __future__ import annotations

import hashlib
import json

import pytest

pytest.importorskip("fastapi")
from test_backend import PW, env, pg, upload  # noqa: E402,F401


def test_one_calibration_serves_many_surveys(env, tmp_path):  # noqa: F811
    """Registering the same phone + mount calibration for a second survey used to move it away from the first."""
    from margatlas.package.synthetic import generate
    from test_agents import _calibrations
    from test_orchestration import _zip

    c, h = env["c"], env["h"]
    sids = []
    for seed in (61, 62):
        data = _zip(generate(tmp_path / f"p{seed}", seed=seed, duration_s=20))
        sids.append(upload(env, "sur", data, hashlib.sha256(data).hexdigest()).json()["survey_id"])
    dev, mount = _calibrations(tmp_path)
    for sid in sids:
        for kind, f in (("device", dev), ("mount", mount)):
            r = c.post(
                f"/surveys/{sid}/calibrations",
                headers=h["eng"],
                json={"kind": kind, "record": json.loads(f.read_text())},
            )
            assert r.status_code == 201, r.text
    for sid in sids:
        plan = c.get(f"/surveys/{sid}/plan", headers=h["eng"]).json()
        assert plan["inspection"]["mount_calibration"]["status"] == "valid", sid
        assert {t["task"]: t["predicted_state"] for t in plan["tasks"]}["orient"] == "READY"
    changed = json.loads(mount.read_text()) | {"height_m": 1.3}
    r = c.post(f"/surveys/{sids[0]}/calibrations", headers=h["eng"], json={"kind": "mount", "record": changed})
    assert r.status_code == 409  # same id, different content: refused, never overwritten
