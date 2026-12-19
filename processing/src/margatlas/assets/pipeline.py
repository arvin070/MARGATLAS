"""Asset model training/evaluation (reusing the M06 detector stack) and survey observation.

* Training uses the generic M06 registry with the asset taxonomy as the class list (prefix ``assetfrcnn``).
* Evaluation on ``test`` is refused unless every test image was labelled ``from_scratch`` and no test route was
  used in training (independence gate). Classes that pass are recorded as ``validated_classes`` in the model card,
  but only those with at least ``min_gt`` independent test instances.
* Observation writes ``VisualDetection`` (category asset) + ``AssetObservation`` per detection, and
  ``asset_coverage.json`` that states what was analysed. It never infers that an asset is absent, and never
  infers streetlight operation (operational_status = not_assessed).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import cv2

from .. import __version__
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import AssetObservation, VisualDetection
from ..contracts.ingest import FrameQuality
from ..damage.registry import evaluate_model, load_index, train_model
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .taxonomy import BY_KEY, KEYS, support_levels

MODULE = "processing.assets"
LICENCE = (
    "asset model fine-tuned on MARGATLAS labelled frames from torchvision COCO_V1 weights (COCO terms); "
    "code BSD-3-Clause; labelled data owned by the project"
)


class IndependenceError(ValueError):
    pass


def train_assets(index: Path, models_dir: Path, cfg, log=None) -> Path:
    from dataclasses import replace

    cfg = replace(cfg, classes=KEYS, countries=())
    return train_model(
        index,
        models_dir,
        cfg,
        log,
        prefix="assetfrcnn",
        licence=LICENCE,
        class_to_category={k: BY_KEY[k].asset_class.value for k in KEYS},
        extra_card={"kind": "asset_detector", "validated_classes": []},
    )


def check_independence(index: Path, split: str = "test") -> dict:
    recs = load_index(index)
    test = [r for r in recs if r.split == split]
    train_routes = {r.route for r in recs if r.split == "train"}
    bad_mode = sorted({r.source_task for r in test if r.labelling_mode != "from_scratch"})
    shared = sorted({r.route for r in test} & train_routes)
    if not test:
        raise IndependenceError(f"no images in split '{split}'")
    if bad_mode:
        raise IndependenceError(f"{split} split contains model-assisted (non-independent) labels from tasks {bad_mode}")
    if shared:
        raise IndependenceError(f"{split} routes also used in training: {shared}")
    return {"images": len(test), "routes": sorted({r.route for r in test}), "independent": True}


def evaluate_assets(model_dir: Path, index: Path, split: str, *, min_gt: int = 30, device: str = "cpu") -> dict:
    if split == "test":
        indep = check_independence(index, "test")
    rep = evaluate_model(model_dir, index, split, device=device, tag=f"assets_{split}", log=lambda *a: None)
    if split == "test":
        card_p = model_dir / "model_card.json"
        card = json.loads(card_p.read_text())
        card["validated_classes"] = sorted(c for c, p in rep["per_class"].items() if p["gt_boxes"] >= min_gt)
        card["validation_basis"] = {"split": "test", "min_independent_instances": min_gt, **indep}
        card_p.write_text(json.dumps(card, indent=2) + "\n")
        rep["validated_classes"] = card["validated_classes"]
    return rep


def observe_survey(
    pkg: Path, ingest_run: Path, model_dir: Path, runs_dir: Path, *, device: str = "cpu", force: bool = False
) -> Path:
    from ..damage.model import TorchvisionDetector

    started = datetime.now(UTC)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing = json.loads((ingest_run / "run.json").read_text())
    if ing.get("module") != "processing.ingest" or ing["inputs"].get("manifest.json") != msha:
        raise ValueError("ingest run does not belong to this package")
    card = json.loads((model_dir / "model_card.json").read_text())
    if card.get("kind") != "asset_detector":
        raise ValueError("not an asset detector model card")
    if not card.get("thresholds"):
        raise ValueError("model has no validation thresholds (evaluate on val first)")
    levels = support_levels([card])
    params = {
        "model_id": card["model_id"],
        "thresholds": card["thresholds"],
        "validated": card.get("validated_classes", []),
    }
    run_id = run_id_for(msha, params, MODULE, extra=ing["run_id"])
    final = runs_dir / man.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        det = TorchvisionDetector(
            model_dir / "model.pt",
            card["input"]["min_size"],
            card["input"]["max_size"],
            classes=tuple(card["classes"]),
            backbone=card.get("backbone", "mobilenet_v3_large_fpn"),
            device=device,
        )
        synthetic = man.data_status == "synthetic"
        created = started.isoformat().replace("+00:00", "Z")
        eval_ref = next(
            (f"models/{card['model_id']}/{v}" for k, v in card.get("evaluations", {}).items() if k.endswith("test")),
            None,
        )
        model_ref = {
            "name": card["backend"],
            "version": card["model_id"],
            "weights_sha256": card["weights_sha256"],
            "license": "project data + COCO terms (pretrained); see model card",
            "training_data": "MARGATLAS labelled frames",
            "validated_metrics_ref": eval_ref,
        }
        segs = {s.segment_id: s for s in man.video_segments}
        vds, obs = [], []
        frames_analysed = 0
        per_cat = {k: 0 for k in KEYS}
        for sdir in sorted((ingest_run / "video").iterdir()):
            seg = segs[sdir.name]
            vfe = next(f for f in man.files if f.path == seg.video_path)
            for line in (sdir / "frame_quality.jsonl").read_text().splitlines():
                q = FrameQuality.model_validate_json(line)
                if not q.image_path:
                    continue
                img = cv2.imread(str(ingest_run / q.image_path), cv2.IMREAD_COLOR)
                frames_analysed += 1
                for k, d in enumerate(det.predict([img])[0]):
                    if d["score"] < card["thresholds"][d["label"]]:
                        continue
                    key = d["label"]
                    level = levels[key]["level"]
                    box = (round(d["x0"], 1), round(d["y0"], 1), round(d["x1"], 1), round(d["y1"], 1))
                    flags = sorted(
                        {QualityFlag.MODEL_UNVALIDATED} if level != "validated" else set(), key=lambda f: f.value
                    )
                    flags += [
                        f
                        for f in q.quality_flags
                        if f in (QualityFlag.MOTION_BLUR, QualityFlag.LOW_LIGHT, QualityFlag.PRIVACY_UNREDACTED)
                    ]
                    if synthetic:
                        flags.append(QualityFlag.SYNTHETIC_INPUT)
                    flags = sorted(set(flags), key=lambda f: f.value)
                    prov = {
                        "data_status": "synthetic" if synthetic else "inferred",
                        "producer_module": MODULE,
                        "producer_version": __version__,
                        "algorithm": "frame_asset_detection",
                        "algorithm_version": "0.1.0",
                        "model": model_ref,
                        "run_id": run_id,
                        "input_ids": [man.survey_id],
                        "created_utc": created,
                    }
                    evd = [
                        {
                            "evidence_id": derived_id("evd", run_id, seg.segment_id, q.frame_index, k),
                            "kind": "video_frame",
                            "survey_id": man.survey_id,
                            "path": seg.video_path,
                            "file_sha256": vfe.sha256,
                            "frame_index": q.frame_index,
                            "bbox_px": box,
                            "note": f"raw score {d['score']:.3f}; support level {level}",
                        }
                    ]
                    did = derived_id("det", run_id, seg.segment_id, q.frame_index, k)
                    vds.append(
                        VisualDetection(
                            detection_id=did,
                            survey_id=man.survey_id,
                            segment_id=seg.segment_id,
                            frame_index=q.frame_index,
                            t_mono_ns=q.t_mono_ns,
                            category="asset",
                            class_label=key,
                            bbox_px=box,
                            score=round(d["score"], 4),
                            provenance=prov,
                            quality_flags=flags,
                            evidence=evd,
                        )
                    )
                    obs.append(
                        AssetObservation(
                            asset_observation_id=derived_id("ast", run_id, did),
                            survey_id=man.survey_id,
                            asset_class=BY_KEY[key].asset_class,
                            position=None,
                            position_unavailable_reason="single-frame observation: offset-aware geolocation not yet applied "
                            "(camera position at this frame is in the M03 frame_association)",
                            geolocation_method="none",
                            detection_ids=[did],
                            classification_status="uncertain" if level == "validated" else "unsupported",
                            confidence=round(d["score"], 4),
                            segment_id=seg.segment_id,
                            frame_index=q.frame_index,
                            t_mono_ns=q.t_mono_ns,
                            bbox_px=box,
                            operational_status="not_assessed" if key == "streetlight" else None,
                            provenance=prov,
                            quality_flags=flags,
                            evidence=evd,
                        )
                    )
                    per_cat[key] += 1
        w.write_jsonl("visual_detections.jsonl", iter(vds))
        w.write_jsonl("asset_observations.jsonl", iter(obs))
        w.write_json(
            "asset_coverage.json",
            {
                "survey_id": man.survey_id,
                "model_id": card["model_id"],
                "frames_analysed": frames_analysed,
                "categories": {
                    k: {
                        "support_level": levels[k]["level"],
                        "observations": per_cat[k],
                        "interpretation": (
                            "observations need engineer review"
                            if per_cat[k]
                            else "no detection in the analysed frames - this does NOT mean the asset is absent"
                        ),
                    }
                    for k in KEYS
                },
                "statements": [
                    "Absence of a detection is never evidence of absence of an asset.",
                    "Streetlight operation is not assessed from imagery (operational_status = not_assessed).",
                    "classification_status 'unsupported' = no independently validated detector for that category.",
                ],
            },
        )
        w.finish(
            run_id,
            params,
            {
                "manifest.json": msha,
                "ingest_run.json": sha256_file(ingest_run / "run.json"),
                "model.pt": card["weights_sha256"],
            },
            started,
            "succeeded",
        )
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(final)
        return final
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
