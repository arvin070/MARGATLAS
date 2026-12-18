# M06 — Road damage intelligence

Code: `processing/src/margatlas/damage/` · research and licences: [research/M06_DATASETS_AND_MODELS.md](research/M06_DATASETS_AND_MODELS.md).

**Scope actually implemented:** bounding-box detection of the four classes with verified, licensable annotated
data — RDD2022 D00 longitudinal crack, D10 transverse crack, D20 alligator crack, D40 pothole. Edge failures,
waterlogging, ravelling, surface deterioration and damaged shoulders are **not** introduced (no suitable annotated
data with a verified licence). Crack/pothole **segmentation masks are not produced** (no licensable mask dataset).
Engineers review every detection; scores are uncalibrated; absence of a detection does not mean absence of damage.

**Compute policy:** CPU only (the GPU is not to be used). The `vision` extra installs the CPU build of PyTorch
(`torch 2.16.0+cpu`, `torchvision 0.29.1+cpu`); `resolve_device` never selects CUDA unless explicitly requested.

## Commands

```bash
cd processing && uv sync --extra vision
uv run margatlas damage prepare --countries India Czech China_MotorBike     # extract, validate, group, split, audit
uv run margatlas damage train --epochs 4 --max-images 0 --max-minutes 150   # CPU, resumable, time-budgeted
uv run margatlas damage evaluate <model_id> --split val                     # selects per-class thresholds (max F1)
uv run margatlas damage evaluate <model_id> --split test [--countries India --tag test_india]
uv run margatlas damage detect <model_id> <survey_id> --ingest-run <M03 run dir>   # VisualDetection records
```

## Data (RDD2022 subset)

* Source: official figshare file 38030910 (13.26 GB zip, MD5 published by figshare). The authors' per-country
  S3 links returned HTTP 403 (2026-12-18); only the needed nested country zips were fetched with HTTP range
  requests (`damage/remote_zip.py`), each verified by CRC-32 and a full zip integrity test.
* Used: India (7,706 train images), Czech (2,829), China_MotorBike (1,977) = 12,512 images. Not used: Japan (team
  decision), Norway (different camera rig, 9.9 GB), United States (Google Street View imagery — terms not cleared),
  China_Drone (top-down). The official test split has no public labels and is not used.
* Validation: unreadable images, missing/invalid XML, XML vs image size mismatch, boxes clipped to the image,
  degenerate boxes dropped, labels outside the official label map excluded and counted: D44 1,062, Repair 277,
  D01 179, D43 57, D11 45, D50 28, `D0w0` 1 (D01/D11 construction-joint cracks are not merged into D00/D10).
* Licence: CC BY-SA 4.0 per the authors' README (figshare record carries no licence). Data stays outside the
  repository in `<data_dir>/datasets/rdd2022/`.

## Leakage-safe splits

Measured on India: consecutive file numbers are not more similar than random pairs (median thumbnail correlation
0.563 vs 0.574), so filename order is not evidence of adjacency. Near-duplicates (same place re-photographed) are
found with 256-bit dHash candidates (10 nearest per image, per country) verified by ORB + RANSAC homography
(random pairs ≤ 7 inliers; true near-duplicates 20–355; link threshold 20). Groups go whole to one split
(deterministic 70/15/15 by group hash).

Result: 101,124 candidate pairs, 11,318 linked; 5,972 groups; **67 % of images (8,352) have a verified
near-duplicate** (largest group 89) — a random image split would have leaked heavily. Audit: cross-split linked
pairs = 0 (by construction); borderline pairs (12–19 inliers) crossing splits: India 351, Czech 182,
China_MotorBike 23 — residual risk, reported not hidden.

| Country | train / val / test images | train boxes D00/D10/D20/D40 | test boxes D00/D10/D20/D40 |
|---|---|---|---|
| India | 5,415 / 1,157 / 1,134 | 1,074 / 49 / 1,406 / 2,214 | 215 / 10 / 331 / 396 |
| Czech | 1,972 / 437 / 420 | 615 / 234 / 122 / 134 | 174 / 68 / 20 / 30 |
| China_MotorBike | 1,484 / 296 / 197 | 2,162 / 711 / 497 / 103 | 200 / 174 / 42 / 57 |

## Model

torchvision Faster R-CNN, MobileNetV3-Large FPN backbone, COCO_V1 weights (download.pytorch.org), new 5-way box
head (background + 4). Input resized to min side 416 px (max 736). Augmentation: horizontal flip, contrast /
brightness / saturation jitter (no vertical flip or rotation — road scenes are not symmetric that way). SGD
(lr 0.01, momentum 0.9, wd 1e-4), warm-up 200 iterations, cosine decay, gradient clipping, seed 0, batch 4,
8 CPU threads. Models go to `<data_dir>/models/<model_id>/` with `model.pt`, `model_card.json` (backend, classes,
input size, weights SHA-256, pretrained source, licence note, training data hash and configuration, history,
validation thresholds, evaluation report references) and `eval_*.json`.

Inference (`damage detect`) runs on frames extracted by an M03 run and writes `VisualDetection` records:
class (MARGATLAS category name), raw score, bbox in decoded-frame pixels, frame index and monotonic time from
M03, `ModelRef` (backend, model id, weights SHA-256, licence, training data, evaluation report), quality flags
(`MODEL_UNVALIDATED` — not validated on MARGATLAS field data; frame `MOTION_BLUR` / `LOW_LIGHT`;
`PRIVACY_UNREDACTED`; `SYNTHETIC_INPUT` where applicable), evidence = the raw video frame (package path +
SHA-256 + frame index + bbox) plus a JPEG crop in the run directory. Per-class thresholds come from the
validation split, never from test.

## Measured results (2026-12-18, CPU only, model `rddfrcnn-681cfa5f70f0`)

Training: 8,871 train-split images (India 5,415, Czech 1,972, China_MotorBike 1,484), 4 epochs (first epoch run
under a 10-epoch schedule, then resumed with a 4-epoch cosine schedule), 8,872 iterations, ~35 + 95 min on 8 CPU
threads with other desktop load; epoch mean losses 0.336, 0.378, 0.394, 0.370. Inference ≈ 0.05 s/image on CPU at 416 px.
Reports: `docs/benchmarks/m06/` (model card, eval JSONs, train log, dataset summary).

IoU 0.5; P/R/F1 at per-class thresholds chosen on validation (D00 0.30, D10 0.35, D20 0.45, D40 0.20) and
applied unchanged to test. Per-class cells: AP50 / F1.

| Evaluation | Images | mAP50 | mAP50:95 | Precision | Recall | F1 | D00 | D10 | D20 | D40 |
|---|---|---|---|---|---|---|---|---|---|---|
| Validation (thresholds chosen here) | 1890 | 0.348 | 0.159 | 0.47 | 0.31 | 0.37 | 0.25 / 0.32 | 0.43 / 0.50 | 0.59 / 0.62 | 0.13 / 0.21 |
| Test, all 3 countries | 1751 | 0.316 | 0.133 | 0.45 | 0.30 | 0.36 | 0.23 / 0.31 | 0.43 / 0.49 | 0.45 / 0.47 | 0.15 / 0.26 |
| Test, India | 1134 | 0.188 | 0.071 | 0.41 | 0.28 | 0.33 | 0.10 / 0.21 | 0.00 / 0.00 | 0.50 / 0.51 | 0.15 / 0.25 |
| Test, Czech | 420 | 0.065 | 0.021 | 0.33 | 0.12 | 0.18 | 0.16 / 0.26 | 0.04 / 0.00 | 0.06 / 0.00 | 0.00 / 0.00 |
| Test, China_MotorBike | 197 | 0.384 | 0.183 | 0.57 | 0.44 | 0.50 | 0.41 / 0.44 | 0.59 / 0.61 | 0.25 / 0.30 | 0.29 / 0.40 |
| Train sample, India (500) — fit check | 500 | 0.283 | 0.138 | 0.48 | 0.36 | 0.41 | 0.23 / 0.29 | 0.00 / 0.00 | 0.70 / 0.70 | 0.21 / 0.29 |

**The provisional targets (precision ≥ 85 %, recall ≥ 80 %) are not met — far from it.** Findings:
* Potholes (D40) underfit even on training images (train-sample AP 0.21): at the 416 px training input the median
  India pothole box is 39 px across (China_MotorBike 19 px). Alligator cracks (median 129 px) fit well (train AP 0.70).
* India transverse cracks: 49 training boxes → AP 0. Czech generalises poorly (mAP50 0.07; few boxes per class).
* Likely improvements (not done, compute-bound on CPU): native 720 px input, more epochs, lower LR for batch 4
  (0.005), small-object anchors, more Indian training data. Each CPU run at higher resolution would take many hours.
* All figures are on RDD2022 (group-split, leakage-audited); none is a measurement on MARGATLAS field captures,
  hence every inferred detection carries `MODEL_UNVALIDATED`.
