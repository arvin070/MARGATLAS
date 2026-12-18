"""Detector backend (torchvision Faster R-CNN, MobileNetV3-Large FPN), augmentation and CPU training.

Licence notes (see docs/research/M06_DATASETS_AND_MODELS.md): torchvision code BSD-3-Clause; the COCO_V1
pretrained weights carry COCO dataset terms; fine-tuning data RDD2022 is CC BY-SA 4.0 (authors' README).
The backend interface allows another detector (e.g. Ultralytics YOLO, AGPL-3.0) to be added if the team
chooses that licence.

Device policy: CPU unless explicitly allowed (``device="cuda"`` must be requested; never automatic).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2
import numpy as np

from .dataset import CLASSES, ImageRecord

LABEL_TO_ID = {c: i + 1 for i, c in enumerate(CLASSES)}  # 0 = background
ID_TO_LABEL = {v: k for k, v in LABEL_TO_ID.items()}


def _torch():
    import torch
    import torchvision

    return torch, torchvision


def resolve_device(requested: str = "cpu") -> str:
    torch, _ = _torch()
    if requested == "cpu":
        return "cpu"
    if requested == "cuda" and torch.cuda.is_available():
        return "cuda"
    raise RuntimeError(f"device '{requested}' not available; CPU is the default (GPU use must be explicitly allowed)")


@dataclass(frozen=True)
class TrainConfig:
    min_size: int = 416
    max_size: int = 736
    epochs: int = 3
    batch_size: int = 4
    lr: float = 0.01
    momentum: float = 0.9
    weight_decay: float = 1e-4
    warmup_iters: int = 200
    max_train_images: int | None = 3000
    max_minutes: float = 90.0
    seed: int = 0
    num_threads: int = 8
    num_workers: int = 2
    hflip_p: float = 0.5
    photometric_p: float = 0.8
    countries: tuple[str, ...] = ("India", "Czech", "China_MotorBike")  # empty tuple = no source filter
    classes: tuple[str, ...] = CLASSES  # class list (M06 damage by default; M07 assets pass their taxonomy)
    device: str = "cpu"


def build_model(min_size: int, max_size: int, pretrained: bool = True, num_classes: int = len(CLASSES)):
    torch, tv = _torch()
    from torchvision.models.detection import (
        FasterRCNN_MobileNet_V3_Large_FPN_Weights,
        fasterrcnn_mobilenet_v3_large_fpn,
    )
    from torchvision.models.detection.faster_rcnn import FastRCNNPredictor

    weights = FasterRCNN_MobileNet_V3_Large_FPN_Weights.COCO_V1 if pretrained else None
    m = fasterrcnn_mobilenet_v3_large_fpn(weights=weights, min_size=min_size, max_size=max_size)
    m.roi_heads.box_predictor = FastRCNNPredictor(m.roi_heads.box_predictor.cls_score.in_features, num_classes + 1)
    return m


def pretrained_weights_info() -> dict:
    from torchvision.models.detection import FasterRCNN_MobileNet_V3_Large_FPN_Weights

    w = FasterRCNN_MobileNet_V3_Large_FPN_Weights.COCO_V1
    return {
        "name": "torchvision FasterRCNN_MobileNet_V3_Large_FPN_Weights.COCO_V1",
        "url": w.url,
        "terms": "torchvision: weights may carry the terms of their training data (COCO 2017)",
    }


# ------------------------------------------------------------------ data + augmentation


def augment(img: np.ndarray, boxes: np.ndarray, rng: random.Random, cfg: TrainConfig) -> tuple[np.ndarray, np.ndarray]:
    """Horizontal flip + photometric jitter only (no vertical flip / rotation: road geometry is not symmetric)."""
    h, w = img.shape[:2]
    if rng.random() < cfg.hflip_p:
        img = img[:, ::-1].copy()
        if len(boxes):
            boxes = boxes.copy()
            boxes[:, [0, 2]] = w - boxes[:, [2, 0]]
    if rng.random() < cfg.photometric_p:
        alpha = rng.uniform(0.75, 1.25)  # contrast
        beta = rng.uniform(-25, 25)  # brightness
        img = np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
        if rng.random() < 0.5:
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
            hsv[..., 1] = np.clip(hsv[..., 1] * rng.uniform(0.7, 1.3), 0, 255)
            img = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    return img, boxes


class RddDataset:
    def __init__(self, recs: list[ImageRecord], data_root: Path, cfg: TrainConfig, train: bool, seed: int = 0):
        self.recs, self.root, self.cfg, self.train = recs, data_root, cfg, train
        self.seed = seed

    def __len__(self):
        return len(self.recs)

    def __getitem__(self, i):
        torch, _ = _torch()
        r = self.recs[i]
        img = cv2.imread(str(self.root / r.image), cv2.IMREAD_COLOR)
        boxes = np.array([[b["x0"], b["y0"], b["x1"], b["y1"]] for b in r.boxes], np.float32).reshape(-1, 4)
        l2i = {c: i + 1 for i, c in enumerate(self.cfg.classes)}
        labels = np.array([l2i[b["label"]] for b in r.boxes], np.int64)
        if self.train:
            img, boxes = augment(img, boxes, random.Random(hash((self.seed, i, time.time_ns()))), self.cfg)
        t = torch.from_numpy(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).permute(2, 0, 1).float() / 255.0
        return t, {"boxes": torch.from_numpy(boxes), "labels": torch.from_numpy(labels)}


def _collate(b):
    return tuple(zip(*b, strict=True))


def _flush_print(msg: str) -> None:
    print(msg, flush=True)  # progress must reach logs immediately (stdout is block-buffered when piped)


def train(recs_train: list[ImageRecord], data_root: Path, out_dir: Path, cfg: TrainConfig, log=_flush_print) -> dict:
    """Time-budgeted training; writes out_dir/last.pt after each epoch and a JSON log. Resumable."""
    torch, _ = _torch()
    device = resolve_device(cfg.device)
    torch.manual_seed(cfg.seed)
    random.seed(cfg.seed)
    np.random.seed(cfg.seed)
    torch.set_num_threads(cfg.num_threads)
    out_dir.mkdir(parents=True, exist_ok=True)
    recs = [r for r in recs_train if (not cfg.countries or r.country in cfg.countries) and r.width > 0]
    rng = random.Random(cfg.seed)
    rng.shuffle(recs)
    if cfg.max_train_images:
        recs = recs[: cfg.max_train_images]
    ds = RddDataset(recs, data_root, cfg, train=True, seed=cfg.seed)
    g = torch.Generator().manual_seed(cfg.seed)
    dl = torch.utils.data.DataLoader(
        ds, batch_size=cfg.batch_size, shuffle=True, num_workers=cfg.num_workers, collate_fn=_collate, generator=g
    )
    model = build_model(cfg.min_size, cfg.max_size, num_classes=len(cfg.classes)).to(device)
    params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.SGD(params, lr=cfg.lr, momentum=cfg.momentum, weight_decay=cfg.weight_decay)
    total_iters = cfg.epochs * math.ceil(len(ds) / cfg.batch_size)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt,
        lambda it: (
            min(1.0, (it + 1) / cfg.warmup_iters) * 0.5 * (1 + math.cos(math.pi * min(it, total_iters) / total_iters))
        ),
    )
    start_epoch, it = 0, 0
    ck = out_dir / "last.pt"
    history = []
    if ck.is_file():
        st = torch.load(ck, map_location=device, weights_only=False)
        model.load_state_dict(st["model"])
        opt.load_state_dict(st["opt"])
        sched.load_state_dict(st["sched"])
        start_epoch, it, history = st["epoch"] + 1, st["iter"], st["history"]
        log(f"resumed from epoch {start_epoch}")
    t0 = time.time()
    stopped = None
    progress = out_dir / "progress.log"
    for epoch in range(start_epoch, cfg.epochs):
        model.train()
        losses = []
        for imgs, targets in dl:
            imgs = [i.to(device) for i in imgs]
            targets = [{k: v.to(device) for k, v in t.items()} for t in targets]
            loss_dict = model(imgs, targets)
            loss = sum(loss_dict.values())
            if not torch.isfinite(loss):
                raise FloatingPointError(f"non-finite loss at iteration {it}")
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 10.0)
            opt.step()
            sched.step()
            losses.append(float(loss.detach()))
            it += 1
            if it % 50 == 0:
                msg = f"epoch {epoch} iter {it} loss {np.mean(losses[-50:]):.3f} lr {opt.param_groups[0]['lr']:.4f} elapsed {(time.time() - t0) / 60:.1f} min"
                log(msg)
                with progress.open("a") as pf:
                    pf.write(msg + "\n")
            if (time.time() - t0) / 60 > cfg.max_minutes:
                stopped = f"time budget {cfg.max_minutes} min reached in epoch {epoch} at iteration {it}"
                break
        history.append(
            {
                "epoch": epoch,
                "iters": it,
                "mean_loss": float(np.mean(losses)) if losses else None,
                "minutes": round((time.time() - t0) / 60, 2),
                "partial": bool(stopped),
            }
        )
        torch.save(
            {
                "model": model.state_dict(),
                "opt": opt.state_dict(),
                "sched": sched.state_dict(),
                "epoch": epoch,
                "iter": it,
                "history": history,
            },
            ck,
        )
        log(f"epoch {epoch} done: mean loss {history[-1]['mean_loss']}")
        if stopped:
            log(stopped)
            break
    torch.save(model.state_dict(), out_dir / "model.pt")
    info = {
        "train_images": len(ds),
        "iterations": it,
        "history": history,
        "stopped_early": stopped,
        "device": device,
        "config": asdict(cfg),
        "train_image_list_sha256": hashlib.sha256("\n".join(r.image for r in recs).encode()).hexdigest(),
    }
    (out_dir / "train_log.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


class TorchvisionDetector:
    """Inference wrapper. predict() takes BGR uint8 images, returns per image [{label, x0, y0, x1, y1, score}]."""

    name = "torchvision_fasterrcnn_mobilenet_v3_large_fpn"

    def __init__(
        self,
        weights: Path,
        min_size: int,
        max_size: int,
        device: str = "cpu",
        num_threads: int = 8,
        score_floor: float = 0.05,
        classes: tuple[str, ...] = CLASSES,
    ):
        torch, _ = _torch()
        self.device = resolve_device(device)
        torch.set_num_threads(num_threads)
        self.id_to_label = {i + 1: c for i, c in enumerate(classes)}
        self.model = build_model(min_size, max_size, pretrained=False, num_classes=len(classes))
        self.model.load_state_dict(torch.load(weights, map_location=self.device, weights_only=True))
        self.model.roi_heads.score_thresh = score_floor
        self.model.eval().to(self.device)

    def predict(self, images: list[np.ndarray]) -> list[list[dict]]:
        torch, _ = _torch()
        with torch.inference_mode():
            ts = [
                torch.from_numpy(cv2.cvtColor(i, cv2.COLOR_BGR2RGB)).permute(2, 0, 1).float().div(255).to(self.device)
                for i in images
            ]
            outs = self.model(ts)
        res = []
        for o in outs:
            b = o["boxes"].cpu().numpy()
            s = o["scores"].cpu().numpy()
            lab = o["labels"].cpu().numpy()
            res.append(
                [
                    {
                        "label": self.id_to_label[int(c)],
                        "x0": float(x[0]),
                        "y0": float(x[1]),
                        "x1": float(x[2]),
                        "y1": float(x[3]),
                        "score": float(sc),
                    }
                    for x, sc, c in zip(b, s, lab, strict=True)
                    if int(c) in self.id_to_label
                ]
            )
        return res
