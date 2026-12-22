"""Model registry and the end-to-end M06 workflows (prepare -> train -> evaluate -> infer).

<data_dir>/datasets/rdd2022/index.jsonl                  ImageRecord rows (+ index_summary.json)
<data_dir>/models/<model_id>/model.pt                    weights (state_dict)
<data_dir>/models/<model_id>/model_card.json             what, how, data, licences, metrics refs
<data_dir>/models/<model_id>/eval_<split>.json           measured evaluation reports
<data_dir>/runs/<survey_id>/<run_id>/detections.jsonl    VisualDetection records (M06 inference run)
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from .. import __version__
from ..contracts.capture import SurveyManifest
from ..contracts.common import QualityFlag, derived_id
from ..contracts.derived import VisualDetection
from ..contracts.ingest import FrameQuality
from ..ingest.runs import RunWriter, run_id_for
from ..package.validate import sha256_file
from .dataset import (
    TARGET_CATEGORY,
    ImageRecord,
    assign_groups,
    assign_splits,
    extract_country_zip,
    index_country,
    leakage_audit,
    summarize,
)
from .evaluate import evaluate

MODULE = "processing.damage"
LICENCE_NOTE = (
    "model fine-tuned on RDD2022 (CC BY-SA 4.0 per authors) from torchvision COCO_V1 weights (COCO terms); "
    "code BSD-3-Clause (torchvision); not cleared for commercial use - see docs/research/M06_DATASETS_AND_MODELS.md"
)


# ------------------------------------------------------------------ dataset preparation


def prepare_dataset(raw_dir: Path, out_dir: Path, countries: list[str], seed: int = 0, log=print) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    recs: list[ImageRecord] = []
    for c in countries:
        z = raw_dir / f"{c}.zip"
        if not z.is_file():
            raise FileNotFoundError(z)
        cdir = extract_country_zip(z, out_dir / "images")
        rs = index_country(cdir, c, out_dir)
        log(f"{c}: {len(rs)} images indexed")
        recs += rs
    gstats = assign_groups(recs, out_dir, log=log)
    inl = gstats.pop("_inliers")
    assign_splits(recs, seed=seed)
    idx = out_dir / "index.jsonl"
    idx.write_text("".join(r.to_json() + "\n" for r in recs))
    s = summarize(recs)
    s["grouping"] = gstats
    s["leakage_audit"] = leakage_audit(recs, inl)
    s["index_sha256"] = sha256_file(idx)
    s["split_policy"] = (
        "group-level per country: consecutive-filename blocks of 30 + dHash (<=10 bits) within a 40-image window; 70/15/15"
    )
    (out_dir / "index_summary.json").write_text(json.dumps(s, indent=2) + "\n")
    return idx


def load_index(idx: Path) -> list[ImageRecord]:
    return [ImageRecord.from_json(line) for line in idx.read_text().splitlines() if line.strip()]


# ------------------------------------------------------------------ training + evaluation


def train_model(
    index: Path,
    models_dir: Path,
    cfg,
    log=None,
    *,
    prefix: str = "rddfrcnn",
    licence: str | None = None,
    class_to_category: dict | None = None,
    extra_card: dict | None = None,
) -> Path:
    from dataclasses import asdict

    from .model import pretrained_weights_info, train

    recs = load_index(index)
    cfg_hash = hashlib.sha256(json.dumps(asdict(cfg), sort_keys=True, default=str).encode()).hexdigest()[:12]
    work = models_dir / ".training" / cfg_hash  # resume only an identical configuration
    kw = {"recs_val": [r for r in recs if r.split == "val"]}
    if log:
        kw["log"] = log
    info = train([r for r in recs if r.split == "train"], index.parent, work, cfg, **kw)
    w = work / "model.pt"
    wsha = sha256_file(w)
    model_id = f"{prefix}-" + wsha[:12]
    out = models_dir / model_id
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(w, out / "model.pt")
    shutil.copy2(work / "train_log.json", out / "train_log.json")
    card = {
        "model_id": model_id,
        "backend": f"torchvision_fasterrcnn_{cfg.backbone}",
        "classes": list(cfg.classes),
        "class_to_category": class_to_category or TARGET_CATEGORY,
        "input": {"min_size": cfg.min_size, "max_size": cfg.max_size, "color": "RGB float 0..1"},
        "weights_sha256": wsha,
        "pretrained": pretrained_weights_info(cfg.backbone),
        "backbone": cfg.backbone,
        "licence": licence or LICENCE_NOTE,
        "training": {
            "index_sha256": sha256_file(index),
            "countries": list(cfg.countries),
            "config": asdict(cfg),
            "train_images": info["train_images"],
            "iterations": info["iterations"],
            "stopped_early": info["stopped_early"],
            "device": info["device"],
            "history": info["history"],
            "selection": info.get("selection"),
        },
        "created_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "margatlas_version": __version__,
        "thresholds": None,
        "evaluations": {},
        "status": "trained_not_evaluated",
        **(extra_card or {}),
    }
    (out / "model_card.json").write_text(json.dumps(card, indent=2) + "\n")
    return out


def _predict_records(det, recs: list[ImageRecord], root: Path, batch: int = 4) -> list[list[dict]]:
    preds = []
    for i in range(0, len(recs), batch):
        imgs = [cv2.imread(str(root / r.image), cv2.IMREAD_COLOR) for r in recs[i : i + batch]]
        preds += det.predict(imgs)
    return preds


def evaluate_model(
    model_dir: Path,
    index: Path,
    split: str,
    *,
    countries: list[str] | None = None,
    max_images: int | None = None,
    tag: str | None = None,
    device: str = "cpu",
    log=print,
) -> dict:
    """Evaluate on a split. 'val' selects per-class thresholds (max F1) and stores them in the model card;
    'test' uses the stored thresholds unchanged (never tuned on test)."""
    from .model import TorchvisionDetector

    card = json.loads((model_dir / "model_card.json").read_text())
    recs = [
        r
        for r in load_index(index)
        if r.split == split and r.width > 0 and (countries is None or r.country in countries)
    ]
    recs.sort(key=lambda r: r.image)
    if max_images:
        rng = np.random.default_rng(0)
        recs = [recs[i] for i in sorted(rng.choice(len(recs), min(max_images, len(recs)), replace=False))]
    det = TorchvisionDetector(
        model_dir / "model.pt",
        card["input"]["min_size"],
        card["input"]["max_size"],
        classes=tuple(card["classes"]),
        backbone=card.get("backbone", "mobilenet_v3_large_fpn"),
        device=device,
    )
    t = time.time()
    preds = _predict_records(det, recs, index.parent)
    secs = time.time() - t
    thresholds = None if split == "val" else card.get("thresholds")
    if split != "val" and thresholds is None:
        raise ValueError("no validation thresholds stored: evaluate on 'val' first")
    rep = evaluate(preds, [r.boxes for r in recs], tuple(card["classes"]), thresholds)
    rep.update(
        {
            "split": split,
            "countries": countries or "all",
            "images": len(recs),
            "seconds_per_image": round(secs / max(1, len(recs)), 3),
            "device": device,
            "model_id": card["model_id"],
            "index_sha256": sha256_file(index),
            "note": "IoU 0.5 for P/R/F1; thresholds chosen on val by max F1",
        }
    )
    name = f"eval_{tag or split}.json"
    (model_dir / name).write_text(json.dumps(rep, indent=2) + "\n")
    if split == "val":
        card["thresholds"] = rep["thresholds"]
    card["evaluations"][tag or split] = name
    card["status"] = "evaluated_on_rdd2022" if any(k != "val" for k in card["evaluations"]) else card["status"]
    (model_dir / "model_card.json").write_text(json.dumps(card, indent=2) + "\n")
    log(f"{split}: mAP50 {rep['map50']}, micro F1 {rep['micro']['f1']}")
    return rep


# ------------------------------------------------------------------ survey inference -> VisualDetection


def detect_survey(
    pkg: Path,
    ingest_run: Path,
    model_dir: Path,
    runs_dir: Path,
    *,
    save_crops: bool = True,
    force: bool = False,
    device: str = "cpu",
    batch_size: int = 1,
) -> Path:
    """Run the detector on the frames extracted by an M03 ingest run and write VisualDetection records."""

    started = datetime.now(UTC)
    manifest = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    msha = sha256_file(pkg / "manifest.json")
    ing = json.loads((ingest_run / "run.json").read_text())
    if ing.get("module") != "processing.ingest" or ing["inputs"].get("manifest.json") != msha:
        raise ValueError("ingest run does not belong to this package")
    card = json.loads((model_dir / "model_card.json").read_text())
    if not card.get("thresholds"):
        raise ValueError("model has no validated thresholds (evaluate on val first)")
    params = {"model_id": card["model_id"], "thresholds": card["thresholds"], "save_crops": save_crops}
    if device != "cpu" or batch_size != 1:  # M26: part of the run identity only when not the defaults
        params |= {"device": device, "batch_size": batch_size}
    run_id = run_id_for(msha, params, MODULE, extra=ing["run_id"])
    final = runs_dir / manifest.survey_id / run_id
    if final.exists():
        if not force:
            raise FileExistsError(final)
        shutil.rmtree(final)
    runs_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=runs_dir))
    w = RunWriter(tmp, MODULE)
    try:
        from .model import cached_detector

        det = cached_detector(
            model_dir / "model.pt",
            card["input"]["min_size"],
            card["input"]["max_size"],
            classes=tuple(card["classes"]),
            backbone=card.get("backbone", "mobilenet_v3_large_fpn"),
            device=device,
        )
        eval_ref = next((f"models/{card['model_id']}/{v}" for k, v in card["evaluations"].items() if k != "val"), None)
        model_ref = {
            "name": card["backend"],
            "version": card["model_id"],
            "weights_sha256": card["weights_sha256"],
            "license": "CC-BY-SA-4.0 (training data) + COCO terms (pretrained); see model card",
            "training_data": "RDD2022 subsets " + ",".join(card["training"]["countries"]),
            "validated_metrics_ref": eval_ref,
        }
        synthetic = manifest.data_status == "synthetic"
        segs = {s.segment_id: s for s in manifest.video_segments}
        out = []
        n_frames = 0
        for sdir in sorted((ingest_run / "video").iterdir()):
            seg = segs.get(sdir.name)
            fq = [FrameQuality.model_validate_json(x) for x in (sdir / "frame_quality.jsonl").read_text().splitlines()]
            vfe = next(f for f in manifest.files if f.path == seg.video_path)
            frames = [q for q in fq if q.image_path]

            def _batches(frames=frames):
                for i in range(0, len(frames), max(1, batch_size)):
                    chunk = frames[i : i + max(1, batch_size)]
                    imgs = [cv2.imread(str(ingest_run / q.image_path), cv2.IMREAD_COLOR) for q in chunk]
                    yield from zip(chunk, imgs, det.predict(imgs), strict=True)

            for q, img, pred in _batches():
                n_frames += 1
                for k, d in enumerate(pred):
                    if d["score"] < card["thresholds"][d["label"]]:
                        continue
                    did = derived_id("det", run_id, seg.segment_id, q.frame_index, k)
                    box = (round(d["x0"], 1), round(d["y0"], 1), round(d["x1"], 1), round(d["y1"], 1))
                    flags = [QualityFlag.MODEL_UNVALIDATED]  # not validated on MARGATLAS field data
                    flags += [
                        f
                        for f in q.quality_flags
                        if f
                        in (
                            QualityFlag.MOTION_BLUR,
                            QualityFlag.LOW_LIGHT,
                            QualityFlag.PRIVACY_UNREDACTED,
                            QualityFlag.SYNTHETIC_INPUT,
                        )
                    ]
                    if synthetic and QualityFlag.SYNTHETIC_INPUT not in flags:
                        flags.append(QualityFlag.SYNTHETIC_INPUT)
                    if save_crops:
                        x0, y0, x1, y1 = (int(v) for v in box)
                        crop = img[max(0, y0) : y1, max(0, x0) : x1]
                        if crop.size:
                            rel = f"evidence/{did}.jpg"
                            w.path(rel).write_bytes(
                                cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
                            )
                            w.register(rel)
                    out.append(
                        VisualDetection(
                            detection_id=did,
                            survey_id=manifest.survey_id,
                            segment_id=seg.segment_id,
                            frame_index=q.frame_index,
                            t_mono_ns=q.t_mono_ns,
                            category="defect",
                            class_label=TARGET_CATEGORY[d["label"]],
                            bbox_px=box,
                            score=round(d["score"], 4),
                            provenance={
                                "data_status": "synthetic" if synthetic else "inferred",
                                "producer_module": MODULE,
                                "producer_version": __version__,
                                "algorithm": "frame_detection",
                                "algorithm_version": "0.1.0",
                                "model": model_ref,
                                "run_id": run_id,
                                "input_ids": [manifest.survey_id],
                                "created_utc": started.isoformat().replace("+00:00", "Z"),
                            },
                            quality_flags=sorted(set(flags), key=lambda f: f.value),
                            evidence=[
                                {
                                    "evidence_id": derived_id("evd", run_id, did),
                                    "kind": "video_frame",
                                    "survey_id": manifest.survey_id,
                                    "path": seg.video_path,
                                    "file_sha256": vfe.sha256,
                                    "frame_index": q.frame_index,
                                    "bbox_px": box,
                                    "note": f"raw score {d['score']:.3f} (uncalibrated); crop evidence/{did}.jpg in run dir",
                                }
                            ],
                        )
                    )
        w.write_jsonl("detections.jsonl", iter(out))
        w.write_json(
            "detection_summary.json",
            {
                "survey_id": manifest.survey_id,
                "model_id": card["model_id"],
                "frames": n_frames,
                "detections": len(out),
                "by_class": {c: sum(1 for d in out if d.class_label == c) for c in TARGET_CATEGORY.values()},
                "thresholds": card["thresholds"],
                "device": det.device,
                "note": "no detection does NOT mean no damage; scores are uncalibrated; engineer review required",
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


def model_hash(model_dir: Path) -> str:
    return hashlib.sha256((model_dir / "model.pt").read_bytes()).hexdigest()
