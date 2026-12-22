"""M24 verification run: reads the survey's engine runs, verifies every hazard, writes ``verification_records.jsonl``
(contract VerificationRecord) to a deterministic run directory, like every other module."""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from ..contracts.capture import SurveyManifest
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .engine import Inputs, VerificationParams, verify

MODULE = "processing.verification"


def _jsonl(p: Path | None) -> list[dict]:
    if p is None or not Path(p).is_file():
        return []
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def evidence_checker(pkg: Path):
    root = Path(pkg).resolve()
    cache: dict[Path, str] = {}

    def check(e: dict) -> str | None:
        if not e.get("path"):
            return None
        p = (root / e["path"]).resolve()
        if not p.is_relative_to(root):
            return f"{e['path']}: outside the package"
        if not p.is_file():
            return f"{e['path']}: missing"
        if e.get("file_sha256"):
            if p not in cache:
                cache[p] = sha256_file(p)
            if cache[p] != e["file_sha256"]:
                return f"{e['path']}: SHA-256 mismatch"
        return None

    return check


def _cal_status(p: Path | None, kind: str) -> str:
    if p is None or not Path(p).is_file():
        return "missing"
    from ..contracts.calibration import MountCalibration
    from ..contracts.capture import DeviceCalibration

    try:
        (DeviceCalibration if kind == "device" else MountCalibration).model_validate_json(Path(p).read_text())
        return "valid"
    except ValueError:
        return "invalid"


def verify_survey(
    pkg: Path,
    hazards_run: Path,
    runs_dir: Path,
    *,
    tracking_run: Path | None = None,
    positioning_run: Path | None = None,
    motion_run: Path | None = None,
    width_run: Path | None = None,
    assessment_run: Path | None = None,
    detection_runs: list[Path] = (),
    device_cal: Path | None = None,
    mount_cal: Path | None = None,
    review_events: Path | None = None,
    history: dict | None = None,
    params: VerificationParams = VerificationParams(),
    force: bool = False,
) -> Path:
    started = datetime.now(UTC)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    used = {"hazards": hazards_run, "tracking": tracking_run, "positioning": positioning_run, "motion": motion_run,
            "width": width_run, "assessment": assessment_run}  # fmt: skip
    inputs = {"manifest.json": msha}
    # input runs by their deterministic run ids (their run.json files carry timestamps; hashing them would give a
    # different verification run id on every reprocessing - found by the M26 interrupted-job benchmark)
    for k, d in used.items():
        if d is not None:
            inputs[f"{k}_run"] = Path(d).name
    for i, d in enumerate(sorted(detection_runs, key=lambda p: Path(p).name)):
        inputs[f"detection_run_{i}"] = Path(d).name
    for k, f in (("device_cal", device_cal), ("mount_cal", mount_cal), ("review_events", review_events)):
        if f is not None and Path(f).is_file():
            inputs[k] = sha256_file(Path(f))
    pd = {k: getattr(params, k) for k in params.__dataclass_fields__} | {"history": sorted((history or {}).items())}
    run_id = run_id_for(msha, pd, MODULE, extra="|".join(f"{k}={v}" for k, v in sorted(inputs.items())))
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    x = Inputs(
        survey_id=man.survey_id,
        data_status=man.data_status,
        tracks={t["object_track_id"]: t for t in _jsonl(tracking_run and Path(tracking_run) / "object_tracks.jsonl")},
        detections={d["detection_id"]: d for r in detection_runs
                    for n in ("detections.jsonl", "visual_detections.jsonl") for d in _jsonl(Path(r) / n)},
        locations={o["object_location_id"]: o
                   for o in _jsonl(positioning_run and Path(positioning_run) / "object_locations.jsonl")},
        motion={e["motion_event_id"]: e for e in _jsonl(motion_run and Path(motion_run) / "motion_events.jsonl")},
        width_profile=[w for w in _jsonl(width_run and Path(width_run) / "width_profile.jsonl") if w.get("width_m")],
        assessments_by_subject={a["subject_id"]: a
                                for a in _jsonl(assessment_run and Path(assessment_run) / "hazard_assessments.jsonl")},
        reviews=_jsonl(review_events),
        history=dict(history or {}),
        history_available=history is not None,
        calibration={"device": _cal_status(device_cal, "device"), "mount": _cal_status(mount_cal, "mount")},
        evidence_check=evidence_checker(pkg),
        params=params,
    )  # fmt: skip
    recs = verify(_jsonl(Path(hazards_run) / "hazard_records.jsonl"), x, started)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        w.write_jsonl("verification_records.jsonl", recs)
        summary = {
            "hazards": len(recs),
            "decisions": {d: sum(r.decision == d for r in recs) for d in sorted({r.decision for r in recs})},
            "prediction_status": {
                s: sum(r.prediction_status == s for r in recs) for s in sorted({r.prediction_status for r in recs})
            },  # fmt: skip
            "duplicates_merged": sum(r.duplicate_of is not None for r in recs),
            "possible_duplicates": sum(bool(r.possible_duplicates) for r in recs),
            "engineer_reviewed": sum(r.engineer_status != "unreviewed" for r in recs),
        }
        w.write_json("verification_summary.json", summary)
        w.finish(run_id, pd, inputs, started, "succeeded")
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return final
