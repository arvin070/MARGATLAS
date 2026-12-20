"""Reproducible processing pipeline connecting the MARGATLAS modules for one stored survey package.

Stage order (each records ran / reused / skipped / failed with the reason):
  M03 ingest -> M04 align -> M05 orient (mount calibration given) -> M11 motion -> M08 width (device + mount
  calibration + orientation + video) -> M06 damage detection / M07 assets (model ids given) -> M09 tracking ->
  M10 geolocation -> M12 hazard fusion -> M13 assessment.

Reproducibility: every module derives its run id from the package manifest hash, its parameters and its inputs,
so re-running the pipeline reuses finished runs (a stage whose run directory exists is "reused") - this is also
how an interrupted job resumes after a failure. Stages whose prerequisites are missing are skipped, never faked.
"""

from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field
from pathlib import Path


class StageFailed(RuntimeError):
    def __init__(self, stage: str, error: str, stages: list[dict]):
        super().__init__(f"stage {stage} failed: {error}")
        self.stage, self.error, self.stages = stage, error, stages


@dataclass
class PipelineConfig:
    device_cal: Path | None = None
    mount_cal: Path | None = None
    damage_model_dir: Path | None = None
    asset_model_dir: Path | None = None
    review_events: Path | None = None
    sample_interval_s: float = 0.5
    fail_at_stage: str | None = None  # testing hook: inject a failure (recovery tests)
    extra: dict = field(default_factory=dict)


def _existing(e: FileExistsError) -> Path:
    return Path(str(e.args[0]).split(" exists")[0])


def _count_detections(run: Path) -> int:
    n = 0
    for name in ("detections.jsonl", "visual_detections.jsonl"):
        f = run / name
        if f.is_file():
            n += sum(1 for x in f.read_text().splitlines() if x.strip())
    return n


def run_pipeline(pkg: Path, runs_dir: Path, cfg: PipelineConfig) -> list[dict]:
    from ..alignment.pipeline import align_survey
    from ..assessment.pipeline import assess_survey
    from ..calibration.survey import orient_survey
    from ..hazards.pipeline import hazard_survey
    from ..ingest.pipeline import ProcessParams, process_survey
    from ..motion.pipeline import motion_survey

    stages: list[dict] = []
    out: dict[str, Path | None] = {}

    def stage(name, fn, needs_ok=True, reason=None):
        if not needs_ok:
            stages.append({"stage": name, "status": "skipped", "reason": reason})
            out[name] = None
            return None
        if cfg.fail_at_stage == name:
            stages.append({"stage": name, "status": "failed", "error": "injected failure (test)"})
            raise StageFailed(name, "injected failure (test)", stages)
        try:
            p = fn()
            stages.append({"stage": name, "status": "ran", "run_dir": str(p), "run_id": Path(p).name})
        except FileExistsError as e:
            p = _existing(e)
            stages.append({"stage": name, "status": "reused", "run_dir": str(p), "run_id": p.name})
        except Exception as e:  # noqa: BLE001 - record and stop the pipeline
            stages.append(
                {
                    "stage": name,
                    "status": "failed",
                    "error": f"{type(e).__name__}: {e}",
                    "trace": traceback.format_exc()[-2000:],
                }
            )
            raise StageFailed(name, f"{type(e).__name__}: {e}", stages) from e
        out[name] = Path(p)
        return Path(p)

    man = json.loads((pkg / "manifest.json").read_text())
    has_video = bool(man.get("video_segments"))
    ing = stage(
        "ingest",
        lambda: process_survey(pkg, runs_dir, ProcessParams(sample_interval_s=cfg.sample_interval_s, save_frames=True)),
    )
    ali = stage("align", lambda: align_survey(pkg, runs_dir, ingest_run=ing))
    ori = stage(
        "orient",
        lambda: orient_survey(pkg, runs_dir, cfg.mount_cal),
        cfg.mount_cal is not None,
        "no mount calibration registered",
    )
    mot = stage("motion", lambda: motion_survey(pkg, ali, runs_dir, mount_cal=cfg.mount_cal))
    calib = cfg.device_cal is not None and cfg.mount_cal is not None
    if calib and has_video and ori is not None:
        from ..width.pipeline import measure_survey

        wid = stage(
            "width", lambda: measure_survey(pkg, ing, ali, cfg.device_cal, cfg.mount_cal, runs_dir, orientation_run=ori)
        )
    else:
        wid = stage("width", None, False, "needs device + mount calibration, orientation run and video")
    dets = []
    if cfg.damage_model_dir is not None and has_video:
        from ..damage.registry import detect_survey

        dets.append(stage("damage_detection", lambda: detect_survey(pkg, ing, cfg.damage_model_dir, runs_dir)))
    else:
        stage("damage_detection", None, False, "no damage model configured or no video")
    if cfg.asset_model_dir is not None and has_video:
        from ..assets.pipeline import observe_survey

        dets.append(stage("asset_detection", lambda: observe_survey(pkg, ing, cfg.asset_model_dir, runs_dir)))
    else:
        stage("asset_detection", None, False, "no asset model configured or no video")
    dets = [d for d in dets if d is not None]
    n_dets = sum(_count_detections(d) for d in dets)
    pos = None
    if dets and calib and n_dets == 0:
        # a model that finds nothing is a valid result (e.g. a road without visible defects): later stages still run
        stage("tracking", None, False, "detection ran but produced no detections")
        stage("geolocation", None, False, "no detections to locate")
    elif dets and calib:
        from ..positioning.pipeline import locate_survey
        from ..tracking.pipeline import track_survey

        trk = stage("tracking", lambda: track_survey(pkg, ing, ali, cfg.device_cal, cfg.mount_cal, dets, runs_dir))
        pos = stage(
            "geolocation",
            lambda: locate_survey(pkg, ing, ali, cfg.device_cal, cfg.mount_cal, trk, runs_dir, orientation_run=ori),
        )
    else:
        stage("tracking", None, False, "needs detection runs and calibrations")
        stage("geolocation", None, False, "needs a tracking run")
    hz = stage("hazards", lambda: hazard_survey(pkg, ali, runs_dir, positioning_run=pos, motion_run=mot, width_run=wid))
    stage(
        "assessment",
        lambda: assess_survey(pkg, hz, runs_dir, device_cal=cfg.device_cal, review_events=cfg.review_events),
    )
    return stages
