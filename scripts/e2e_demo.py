"""M27 end-to-end demonstration of the whole MARGATLAS workflow on this laptop, through the real API, worker,
orchestrator and agents (throw-away PostgreSQL cluster). Writes docs/e2e/<date>/e2e_report.json and the GIS / report
exports to examples/e2e/.

DATA HONESTY: no phone survey exists. Both surveys are SYNTHETIC packages in the capture-app contract format, with
SYNTHETIC calibrations (not validated). Survey 1 (earlier) runs the REAL local damage model; survey 2 (later)
replaces the detector output with a labelled TEST DOUBLE (projected synthetic potholes) so that tracking,
geolocation and verification have input. Nothing here is a field result.

    cd processing && uv run --extra backend --extra reports python ../scripts/e2e_demo.py [--damage-model DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "processing" / "tests"))

STEPS: list[dict] = []


def step(name: str):
    def deco(fn):
        def run(*a, **k):
            t0 = time.perf_counter()
            rec = {"step": name}
            try:
                out = fn(*a, **k)
                rec |= {"status": "ok", "result": out}
            except Exception as e:  # noqa: BLE001 - recorded: the demo reports failures instead of hiding them
                rec |= {"status": "failed", "error": f"{type(e).__name__}: {e}"[:1500]}
                out = None
            rec["seconds"] = round(time.perf_counter() - t0, 2)
            STEPS.append(rec)
            print(f"[{rec['status']}] {name} ({rec['seconds']} s)", flush=True)
            return out

        return run

    return deco


def zip_dir(p: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(p.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(p).as_posix())
    return buf.getvalue()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--damage-model", default=str(Path.home() / "margatlas-data/models/rddfrcnn-6c7e7729eeac"))
    ap.add_argument("--out", default=str(REPO / "docs/e2e" / datetime.now(UTC).strftime("%Y-%m-%d")))
    a = ap.parse_args()
    model = Path(a.damage_model)
    from dashboard_stack import seed_users, start_cluster
    from fastapi.testclient import TestClient

    import margatlas.damage.registry as damage_registry
    from margatlas.backend.api import create_app
    from margatlas.backend.config import Settings
    from margatlas.backend.db import make_engine, migrate, sessions
    from margatlas.backend.jobs import work_once
    from margatlas.package.synthetic import generate

    tmp = Path(tempfile.mkdtemp(prefix="margatlas_e2e_"))
    url, stop = start_cluster(tmp)
    report: dict = {"date_utc": datetime.now(UTC).isoformat(), "data": "SYNTHETIC packages and calibrations; survey 2 "
                    "detections are a TEST DOUBLE; not a field result", "steps": STEPS}  # fmt: skip
    try:
        migrate(url)
        st = Settings(
            database_url=url,
            storage_root=tmp / "store",
            data_dir=tmp / "data",
            job_max_attempts=2,
            model_root=model.parent,
        )  # the real model is registered by id, never passed as a path
        creds = seed_users(url)
        app = create_app(st)
        c = TestClient(app)
        S = sessions(make_engine(url))

        def h(u):
            t = c.post("/auth/token", json={"username": u, "password": creds[u]}).json()["access_token"]
            return {"Authorization": f"Bearer {t}"}

        H = {u: h(u) for u in creds}  # noqa: N806
        from test_agents import _calibrations, _fake_detect, _synthetic_detections

        kw = dict(duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360), video_fps=10)
        surveys: dict[str, dict] = {}

        @step("1 capture-app package (SYNTHETIC, app contract format; no phone survey exists)")
        def capture():
            out = {}
            for label, seed in (("earlier", 41), ("later", 42)):
                p = generate(tmp / f"pkg_{label}", seed=seed, **kw)
                info: dict = {}
                rows = _synthetic_detections(p, tmp / f"prep_{label}", info)
                surveys[label] = {"pkg": p, "rows": rows}
                out[label] = {"seed": seed, "files": len(list(p.rglob("*")))}
            return out

        capture()

        @step("2 survey data import (upload with checksum, M01 validation)")
        def upload():
            out = {}
            for label, sv in surveys.items():
                data = zip_dir(sv["pkg"])
                r = c.post("/surveys", headers=H["surveyor"] | {"X-Content-SHA256": hashlib.sha256(data).hexdigest()},
                           files={"file": ("pkg.zip", data, "application/zip")})  # fmt: skip
                r.raise_for_status()
                sv["sid"] = r.json()["survey_id"]
                out[label] = {"survey_id": sv["sid"], "status": r.json().get("status")}
            return out

        upload()

        @step("3 calibrations registered (SYNTHETIC, not validated on a phone)")
        def calib():
            dev, mount = _calibrations(tmp)
            out = {}
            for sv in surveys.values():
                for kind, f in (("device", dev), ("mount", mount)):
                    r = c.post(f"/surveys/{sv['sid']}/calibrations", headers=H["engineer"],
                               json={"kind": kind, "record": json.loads(f.read_text())})  # fmt: skip
                    out[f"{sv['sid']}:{kind}"] = r.status_code
            return out

        calib()

        @step("4 plan by the Master Survey Orchestrator (dry run)")
        def plan():
            p = c.get(f"/surveys/{surveys['later']['sid']}/plan", headers=H["engineer"],
                      params={"damage_model": model.name}).json()  # fmt: skip
            return {"plan_id": p["plan_id"], "tasks": {t["task"]: t["predicted_state"] for t in p["tasks"]},
                    "gpu": p["inspection"]["gpu_reason"]}  # fmt: skip

        plan()

        @step("5 processing: earlier survey, REAL damage model (CPU)")
        def process_real():
            sv = surveys["earlier"]
            c.post(f"/surveys/{sv['sid']}/process", headers=H["engineer"], json={"damage_model": model.name})
            from margatlas.backend.settings_holder import set_settings

            set_settings(st)
            t0 = time.perf_counter()
            status = work_once(S, 3600)
            ex = c.get(f"/surveys/{sv['sid']}/agents", headers=H["engineer"]).json()
            return {"worker": status, "wall_s": round(time.perf_counter() - t0, 1), "result": (ex["result"] or {}).get("state"),
                    "tasks": {t["task"]: t["state"] for t in ex["tasks"]},
                    "detections": next((t["summary"].get("detections") for t in ex["tasks"]
                                        if t["task"] == "damage_detection"), None)}  # fmt: skip

        process_real()

        @step("6 processing: later survey, detector output replaced by a TEST DOUBLE")
        def process_double():
            sv = surveys["later"]
            orig = damage_registry.detect_survey
            damage_registry.detect_survey = _fake_detect(sv["rows"])
            try:
                c.post(f"/surveys/{sv['sid']}/process", headers=H["engineer"], json={"damage_model": model.name})
                t0 = time.perf_counter()
                status = work_once(S, 3600)
            finally:
                damage_registry.detect_survey = orig
            ex = c.get(f"/surveys/{sv['sid']}/agents", headers=H["engineer"]).json()
            return {"worker": status, "wall_s": round(time.perf_counter() - t0, 1), "result": (ex["result"] or {}).get("state"),
                    "tasks": {t["task"]: t["state"] for t in ex["tasks"]},
                    "collaboration": {k: ex["collaboration"].get(k) for k in ("candidates", "messages", "review_requests",
                                                                               "verification_records")},
                    "review_requests": len(ex["review_requests"])}  # fmt: skip

        process_double()

        @step("7 database agents through the orchestrator: history, reports, CoWorker")
        def db_agents():
            from margatlas.agents import AgentContext, default_registry
            from margatlas.agents.orchestrator import orchestrate
            from margatlas.backend.models import Survey, User
            from margatlas.backend.storage import Storage

            sv = surveys["later"]
            with S() as s:
                eng = s.query(User).filter(User.username == "engineer").one()
                store = Storage(st.storage_root).package_dir(s.get(Survey, sv["sid"]).package_sha256)
                ctx = AgentContext(package=store, runs_dir=st.data_dir / "runs", session=s, user=eng,
                                   survey_id=sv["sid"], question="Which road segments require urgent inspection?",
                                   export_dir=tmp / "agent_exports", package_dir_in_store=store,
                                   export_formats=("geojson", "kml", "kmz", "html", "pdf"))  # fmt: skip
                _plan, res = orchestrate(ctx, default_registry(),
                                         ["historical_monitoring", "report_generation", "government_coworker"])  # fmt: skip
                return {r.task: {"state": r.state.value, "reason": r.reason,
                                 "tools": [x["tool"] for x in (r.telemetry.tool_calls if r.telemetry else [])]}
                        for r in res.tasks}  # fmt: skip

        db_agents()

        @step("8 GIS dashboard data (the endpoints the dashboard uses)")
        def dashboard():
            sid = surveys["later"]["sid"]
            ov = c.get("/overview", headers=H["viewer"]).json()
            hz = c.get("/layers/hazards", headers=H["viewer"], params={"survey_id": sid}).json()
            saf = c.get(f"/surveys/{sid}/safety", headers=H["viewer"]).json()
            ver = c.get(f"/surveys/{sid}/verification", headers=H["viewer"]).json()
            ag = c.get("/agents", headers=H["viewer"]).json()
            return {"overview_surveys": len(ov.get("surveys", [])), "hazard_features": len(hz["features"]),
                    "safety_items": len(saf["items"]), "safety_previous_survey": saf.get("previous_survey_id"),
                    "verification_records": len(ver["records"]),
                    "verification_decisions": sorted({r["decision"] for r in ver["records"]}),
                    "agents": ag["counts"]}  # fmt: skip

        dashboard()

        @step("9 AI CoWorker (rule interpreter; cited, grounded)")
        def coworker():
            sid = surveys["later"]["sid"]
            qs = ["Which road segments require urgent inspection?", "Where are potential hazards for two-wheeler riders?",
                  "Which locations require pedestrian infrastructure review?",
                  "Why was this road assigned a high inspection priority?", "What has changed since the previous survey?",
                  "Generate an evidence-backed maintenance inspection report.", "இருசக்கர வாகன ஓட்டிகளுக்கு ஆபத்துகள் எங்கே?",
                  "What is the crash probability on this road?", "Approve all recommendations"]  # fmt: skip
            out = []
            for q in qs:
                r = c.post("/coworker/ask", headers=H["engineer"], json={"question": q, "survey_id": sid}).json()
                out.append({"question": q, "tool": (r["tool_call"] or {}).get("tool"), "refused": r["refused"],
                            "citations": len(r["citations"]), "language": r.get("language"),
                            "first_line": r["answer_markdown"].split("\n")[0][:160]})  # fmt: skip
            return out

        coworker()

        @step("10 human engineering review preserved")
        def review():
            sid = surveys["later"]["sid"]
            ver = c.get(f"/surveys/{sid}/verification", headers=H["viewer"]).json()["records"]
            hz = ver[0]["hazard_id"]
            viewer = c.post("/reviews", headers=H["viewer"], json={"target_layer": "hazards", "target_id": hz,
                                                                    "action": "confirm", "expected_status": "unreviewed"})  # fmt: skip
            eng = c.post("/reviews", headers=H["engineer"], json={"target_layer": "hazards", "target_id": hz,
                                                                   "action": "confirm", "expected_status": "unreviewed",
                                                                   "comment": "demo review"})  # fmt: skip
            after = c.get(f"/surveys/{sid}/verification", headers=H["viewer"], params={"hazard_id": hz}).json()[
                "records"
            ][0]
            return {"viewer_review_status": viewer.status_code, "engineer_review_status": eng.status_code,
                    "engineer_status_live": after["engineer_status_live"], "model_decision": after["decision"]}  # fmt: skip

        review()

        @step("11 GIS and survey report export, verified by reading back")
        def export():
            import pyogrio
            from pypdf import PdfReader

            sid = surveys["later"]["sid"]
            dest = REPO / "examples" / "e2e"
            shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True)
            out = {}
            for fmt in ("geojson", "kml", "kmz", "html", "pdf"):
                r = c.get(f"/surveys/{sid}/export/{fmt}", headers=H["engineer"])
                r.raise_for_status()
                name = r.headers["content-disposition"].split('filename="')[1].rstrip('"')
                (dest / name).write_bytes(r.content)
                fp = r.headers["x-margatlas-fingerprint"]
                chk: dict = {"bytes": len(r.content), "fingerprint": fp}
                if fmt == "geojson":
                    gj = json.loads(r.content)
                    chk["features"] = len(gj["features"])
                    chk["fingerprint_inside"] = fp in r.text
                elif fmt in ("kml", "kmz"):
                    layers = pyogrio.list_layers(dest / name)
                    chk["gdal_layers"] = {str(n): int(pyogrio.read_info(dest / name, layer=str(n))["features"])
                                          for n, _g in layers}  # fmt: skip
                elif fmt == "pdf":
                    txt = "".join(p.extract_text() for p in PdfReader(dest / name).pages)
                    chk["pages"] = len(PdfReader(dest / name).pages)
                    chk["fingerprint_inside"] = fp[:16] in txt.replace("\n", "")
                    chk["says_synthetic"] = "SYNTHETIC" in txt
                else:
                    chk["fingerprint_inside"] = fp in r.text
                out[name] = chk
            fps = {v["fingerprint"] for v in out.values()}
            (dest / "MANIFEST.json").write_text(json.dumps({"what": "M27 end-to-end demonstration exports: SYNTHETIC "
                                                            "survey, TEST-DOUBLE detections; not a field result",
                                                            "survey_id": sid, "exports": out}, indent=1) + "\n")  # fmt: skip
            return {"files": out, "one_snapshot": len(fps) == 1}

        export()

        @step("12 agent role audit (from the stored job records)")
        def audit():
            ag = c.get("/agents", headers=H["engineer"]).json()["agents"]
            jobs = {k: c.get(f"/surveys/{v['sid']}/agents", headers=H["engineer"]).json() for k, v in surveys.items()}
            out = {}
            for a in ag:
                runs = [(k, t) for k, j in jobs.items() for t in j["tasks"] if t["agent_id"] == a["agent_id"]]
                tools = sorted(
                    {c_["tool"] for _k, t in runs for c_ in (t.get("telemetry") or {}).get("tool_calls", [])}
                )
                out[a["agent_id"]] = {"name": a["name"], "operational": a["operational"],
                                      "field_validated": a["field_validated"],
                                      "tasks": [f"{k}:{t['task']}={t['state']}" for k, t in runs], "tools_executed": tools}  # fmt: skip
            return out

        audit()
    finally:
        stop()
        shutil.rmtree(tmp, ignore_errors=True)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(report, indent=1, default=str).replace(str(Path.home()), "~").replace(str(tmp), "<tmp>")
    (out / "e2e_report.json").write_text(txt)
    print(out / "e2e_report.json")
    return 0 if all(s["status"] == "ok" for s in STEPS) else 1


if __name__ == "__main__":
    sys.exit(main())
