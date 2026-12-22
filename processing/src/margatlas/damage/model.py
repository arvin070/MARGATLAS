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
    backbone: str = "mobilenet_v3_large_fpn"  # or "resnet50_fpn_v2"
    amp: bool = False  # mixed precision (CUDA only)
    train_min_sizes: tuple[int, ...] = ()  # multi-scale training: shorter side drawn from these; () = min_size only
    scale_crop_p: float = 0.0  # random crop keeping 70-100 % of each side
    motion_blur_p: float = 0.0
    noise_p: float = 0.0
    val_every_epoch: bool = False  # evaluate a fixed validation sample each epoch and keep the best checkpoint
    val_max_images: int = 600


BACKBONES = ("mobilenet_v3_large_fpn", "resnet50_fpn_v2")


def build_model(
    min_size,
    max_size: int,
    pretrained: bool = True,
    num_classes: int = len(CLASSES),
    backbone: str = "mobilenet_v3_large_fpn",
):
    """min_size may be a tuple (torchvision then picks one at random per training batch = multi-scale)."""
    torch, tv = _torch()
    from torchvision.models.detection import (
        FasterRCNN_MobileNet_V3_Large_FPN_Weights,
        FasterRCNN_ResNet50_FPN_V2_Weights,
        fasterrcnn_mobilenet_v3_large_fpn,
        fasterrcnn_resnet50_fpn_v2,
    )
    from torchvision.models.detection.faster_rcnn import FastRCNNPredictor

    if backbone == "mobilenet_v3_large_fpn":
        weights = FasterRCNN_MobileNet_V3_Large_FPN_Weights.COCO_V1 if pretrained else None
        m = fasterrcnn_mobilenet_v3_large_fpn(weights=weights, min_size=min_size, max_size=max_size)
    elif backbone == "resnet50_fpn_v2":
        weights = FasterRCNN_ResNet50_FPN_V2_Weights.COCO_V1 if pretrained else None
        m = fasterrcnn_resnet50_fpn_v2(weights=weights, min_size=min_size, max_size=max_size)
    else:
        raise ValueError(f"unknown backbone {backbone}; choose from {BACKBONES}")
    m.roi_heads.box_predictor = FastRCNNPredictor(m.roi_heads.box_predictor.cls_score.in_features, num_classes + 1)
    return m


def pretrained_weights_info(backbone: str = "mobilenet_v3_large_fpn") -> dict:
    from torchvision.models.detection import (
        FasterRCNN_MobileNet_V3_Large_FPN_Weights,
        FasterRCNN_ResNet50_FPN_V2_Weights,
    )

    w = (
        FasterRCNN_ResNet50_FPN_V2_Weights.COCO_V1
        if backbone == "resnet50_fpn_v2"
        else FasterRCNN_MobileNet_V3_Large_FPN_Weights.COCO_V1
    )
    return {
        "name": f"torchvision {type(w).__name__}.COCO_V1",
        "url": w.url,
        "terms": "torchvision: weights may carry the terms of their training data (COCO 2017)",
    }


# ------------------------------------------------------------------ data + augmentation


def augment(
    img: np.ndarray, boxes: np.ndarray, rng: random.Random, cfg: TrainConfig
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Flip, photometric jitter, optional scale-crop / motion blur / sensor noise (no vertical flip or rotation:
    road geometry is not symmetric). Returns (image, kept boxes, keep mask over the input boxes)."""
    h, w = img.shape[:2]
    keep = np.ones(len(boxes), dtype=bool)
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
    if cfg.scale_crop_p and rng.random() < cfg.scale_crop_p:
        img, boxes, keep = _scale_crop(img, boxes, rng)
    if cfg.motion_blur_p and rng.random() < cfg.motion_blur_p:
        k = rng.choice([5, 7, 9, 11])
        kern = np.zeros((k, k), np.float32)
        if rng.random() < 0.7:
            kern[k // 2, :] = 1.0 / k  # horizontal (camera pan / vibration)
        else:
            kern[:, k // 2] = 1.0 / k  # vertical (road bumps)
        img = cv2.filter2D(img, -1, kern)
    if cfg.noise_p and rng.random() < cfg.noise_p:
        img = np.clip(
            img.astype(np.float32) + np.random.default_rng(rng.getrandbits(32)).normal(0, rng.uniform(3, 8), img.shape),
            0,
            255,
        ).astype(np.uint8)
    return img, boxes, keep


def _scale_crop(
    img: np.ndarray, boxes: np.ndarray, rng: random.Random, min_keep: float = 0.4
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Random crop keeping 70-100 % of each side; boxes clipped, dropped if < min_keep of their area remains."""
    h, w = img.shape[:2]
    cw, ch = int(w * rng.uniform(0.7, 1.0)), int(h * rng.uniform(0.7, 1.0))
    x0, y0 = rng.randint(0, w - cw), rng.randint(0, h - ch)
    out = img[y0 : y0 + ch, x0 : x0 + cw]
    if not len(boxes):
        return out, boxes, np.ones(0, dtype=bool)
    b = boxes.copy()
    area = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    b[:, [0, 2]] = np.clip(b[:, [0, 2]] - x0, 0, cw)
    b[:, [1, 3]] = np.clip(b[:, [1, 3]] - y0, 0, ch)
    keep = ((b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])) >= min_keep * np.maximum(area, 1e-6)
    keep &= (b[:, 2] - b[:, 0] >= 2) & (b[:, 3] - b[:, 1] >= 2)
    return out, b[keep], keep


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
            img, boxes, keep = augment(img, boxes, random.Random(hash((self.seed, i, time.time_ns()))), self.cfg)
            labels = labels[keep]
        t = torch.from_numpy(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).permute(2, 0, 1).float() / 255.0
        return t, {"boxes": torch.from_numpy(boxes), "labels": torch.from_numpy(labels)}


def _collate(b):
    return tuple(zip(*b, strict=True))


def _flush_print(msg: str) -> None:
    print(msg, flush=True)  # progress must reach logs immediately (stdout is block-buffered when piped)


def _val_map50(model, recs_val: list[ImageRecord], data_root: Path, cfg: TrainConfig, device: str) -> float | None:
    """mAP50 of the current model on a fixed validation sample (model selection only; test is never used)."""
    torch, _ = _torch()
    from .evaluate import evaluate

    model.eval()
    preds = []
    i2l = {i + 1: c for i, c in enumerate(cfg.classes)}
    with torch.inference_mode():
        for k in range(0, len(recs_val), 4):
            batch = recs_val[k : k + 4]
            ts = [
                torch.from_numpy(cv2.cvtColor(cv2.imread(str(data_root / r.image)), cv2.COLOR_BGR2RGB))
                .permute(2, 0, 1)
                .float()
                .div(255)
                .to(device)
                for r in batch
            ]
            with torch.autocast("cuda", enabled=cfg.amp and device == "cuda"):
                outs = model(ts)
            for o in outs:
                preds.append(
                    [
                        {
                            "label": i2l[int(c)],
                            "x0": float(b[0]),
                            "y0": float(b[1]),
                            "x1": float(b[2]),
                            "y1": float(b[3]),
                            "score": float(s),
                        }
                        for b, s, c in zip(
                            o["boxes"].float().cpu().numpy(),
                            o["scores"].float().cpu().numpy(),
                            o["labels"].cpu().numpy(),
                            strict=True,
                        )
                        if int(c) in i2l
                    ]
                )
    model.train()
    return evaluate(preds, [r.boxes for r in recs_val], cfg.classes)["map50"]


def train(
    recs_train: list[ImageRecord],
    data_root: Path,
    out_dir: Path,
    cfg: TrainConfig,
    log=_flush_print,
    recs_val: list[ImageRecord] | None = None,
) -> dict:
    """Time-budgeted training; writes out_dir/last.pt after each epoch and a JSON log. Resumable.
    With cfg.val_every_epoch, a fixed validation sample is scored after every epoch and the best checkpoint
    (by validation mAP50) becomes model.pt."""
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
    sizes = tuple(cfg.train_min_sizes) + (cfg.min_size,) if cfg.train_min_sizes else cfg.min_size  # eval uses the last
    model = build_model(sizes, cfg.max_size, num_classes=len(cfg.classes), backbone=cfg.backbone).to(device)
    use_amp = cfg.amp and device == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    val_sample: list[ImageRecord] = []
    if cfg.val_every_epoch and recs_val:
        vr = sorted(
            [r for r in recs_val if r.width > 0 and (not cfg.countries or r.country in cfg.countries)],
            key=lambda r: r.image,
        )
        vrng = random.Random(cfg.seed + 1)
        val_sample = vrng.sample(vr, min(cfg.val_max_images, len(vr)))
    best = {"map50": -1.0, "epoch": None}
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
        best = st.get("best", best)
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
            with torch.autocast("cuda", enabled=use_amp):
                loss_dict = model(imgs, targets)
                loss = sum(loss_dict.values())
            if not torch.isfinite(loss):
                raise FloatingPointError(f"non-finite loss at iteration {it}")
            opt.zero_grad()
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(params, 10.0)
            scaler.step(opt)
            scaler.update()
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
        if val_sample:
            vm = _val_map50(model, val_sample, data_root, cfg, device)
            history[-1]["val_map50"] = vm
            if vm is not None and vm > best["map50"]:
                best = {"map50": vm, "epoch": epoch}
                torch.save(model.state_dict(), out_dir / "best.pt")
            log(f"epoch {epoch} val-sample mAP50 {vm:.4f} (best {best['map50']:.4f} @ epoch {best['epoch']})")
        torch.save(
            {
                "model": model.state_dict(),
                "opt": opt.state_dict(),
                "sched": sched.state_dict(),
                "epoch": epoch,
                "iter": it,
                "history": history,
                "best": best,
            },
            ck,
        )
        log(f"epoch {epoch} done: mean loss {history[-1]['mean_loss']}")
        if stopped:
            log(stopped)
            break
    if val_sample and (out_dir / "best.pt").is_file():
        import shutil

        shutil.copy2(out_dir / "best.pt", out_dir / "model.pt")
    else:
        torch.save(model.state_dict(), out_dir / "model.pt")
    info = {
        "selection": {
            "by": "val_sample_map50",
            "best_epoch": best["epoch"],
            "best_val_sample_map50": best["map50"],
            "val_sample_images": len(val_sample),
        }
        if val_sample
        else {"by": "last_epoch"},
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
        backbone: str = "mobilenet_v3_large_fpn",
    ):
        torch, _ = _torch()
        self.device = resolve_device(device)
        torch.set_num_threads(num_threads)
        self.id_to_label = {i + 1: c for i, c in enumerate(classes)}
        self.model = build_model(min_size, max_size, pretrained=False, num_classes=len(classes), backbone=backbone)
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


# ---------------------------------------------------------------- M26 model cache (one large model at a time)
_CACHE: dict = {}
CACHE_STATS = {"hits": 0, "loads": 0, "evictions": 0}


def release_models() -> None:
    """Drop cached detectors and return GPU memory to the driver."""
    import gc

    if _CACHE:
        CACHE_STATS["evictions"] += len(_CACHE)
    _CACHE.clear()
    gc.collect()
    try:
        torch, _ = _torch()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001 - torch absent: nothing to release
        pass


def cached_detector(weights: Path, min_size: int, max_size: int, *, classes, backbone, device: str = "cpu"):
    """A worker processes survey after survey with the same model: keep ONE loaded detector (keyed by the weights
    file, its size and mtime, the input sizes, classes, backbone and device); loading another one evicts it first, so
    two large models are never resident together."""
    st = Path(weights).stat()
    key = (str(weights), st.st_size, st.st_mtime_ns, min_size, max_size, tuple(classes), backbone, device)
    if key in _CACHE:
        CACHE_STATS["hits"] += 1
        return _CACHE[key]
    release_models()
    det = TorchvisionDetector(Path(weights), min_size, max_size, device=device, classes=tuple(classes),
                              backbone=backbone)  # fmt: skip
    CACHE_STATS["loads"] += 1
    _CACHE[key] = det
    return det
