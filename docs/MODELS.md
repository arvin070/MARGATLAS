# Models and datasets: acquisition and licensing (M19)

**No model weights and no dataset images are distributed with MARGATLAS**, in the repository or in the release ZIP.
They are large, and the licence position of weights trained on share-alike data has not been settled. Each team
reproduces them locally with the commands below. This is not legal advice: check the licences yourself before any
use beyond research.

## What exists

| Item | Source | Licence (as checked 2026-12-18) | Distributed? |
|---|---|---|---|
| Detector code: torchvision Faster R-CNN (MobileNetV3-FPN, ResNet50-FPN v2) | PyTorch / torchvision | BSD-3-Clause | as a pip dependency |
| Pretrained backbone weights `COCO_V1` | download.pytorch.org (fetched by torchvision on first training run) | torchvision model weights; trained on COCO (annotations CC BY 4.0; images under Flickr terms) | no (downloaded by each user) |
| RDD2022 road-damage dataset (India, Czech, China_MotorBike used) | figshare file 38030910 (13.26 GB) | CC BY-SA 4.0 per the authors' README (the figshare record has no licence field) | no |
| MARGATLAS damage models `rddfrcnn-*` (best: `rddfrcnn-6c7e7729eeac`) | trained locally from RDD2022 | derived from CC BY-SA 4.0 data, so share-alike may apply to the weights: **unresolved**, hence not distributed | no |
| Roadside asset model | none (no licensable labelled data) | — | — |
| Face / plate detector | OpenCV Haar cascades **unavailable** in opencv 5.1 | — | — |

Details and rejected datasets (non-commercial or unlicensed): `research/M06_DATASETS_AND_MODELS.md`; training
record: `DAMAGE.md` and `benchmarks/m06/` (model cards include weights SHA-256, training-data hash and evaluation).

## Reproduce the damage model

```bash
cd processing
# 1. fetch only the needed country zips from the official archive (HTTP range requests, CRC-checked)
uv run margatlas damage prepare --countries India Czech China_MotorBike       # data -> $MARGATLAS_DATA_DIR/datasets/rdd2022
# 2. train (CPU, time-budgeted and resumable) - or on a GPU only where its use is allowed
uv run --extra vision margatlas damage train --epochs 4 --max-images 0 --max-minutes 150
# 3. evaluate: thresholds chosen on validation, then the test split
uv run --extra vision margatlas damage evaluate <model_id> --split val
uv run --extra vision margatlas damage evaluate <model_id> --split test
```

Models are written to `$MARGATLAS_DATA_DIR/models/<model_id>/` (`model.pt` plus a model card). To use one in the
backend, the directory must sit in the model root (`MARGATLAS_MODEL_ROOT`, default `$MARGATLAS_DATA_DIR/models`;
copy, mount or symlink it there), and a processing request names it by id (`damage_model`). The API refuses server
paths (audit finding F1, fixed); `GET /models` lists the registered ids.
Expect the measured performance in EVALUATION.md: precision 0.58 and recall 0.48 on the RDD2022 test split. These
are **below the provisional targets**, and the model has not been validated on MARGATLAS phone footage.

## Rules

* Keep weights and datasets outside the repository: `models/`, `*.pt`, `*.pth` and `*.onnx` are git-ignored, and the
  release script refuses them.
* Every detection record carries a `ModelRef` (model id, weights SHA-256, licence, training data, evaluation
  report). A model without a measured evaluation is flagged `MODEL_UNVALIDATED`.
* Before adding a dataset, read its licence at the official source and record it in the research note.
  Non-commercial (for example RDD2020 on Mendeley, CC BY-NC 3.0) or unlicensed data is not used.

## Runtime model handling (M26)

* One detector is cached per worker process; loading a different model evicts the first, so two large models are
  never resident together. The orchestrator's `large_model` slot keeps detection and the CoWorker's model calls apart
  within a job.
* **Device selection reads the actual GPU state.**
  * With the locked CPU-only torch build (`vision` extra) the detector runs on the CPU at batch 1, with that reason
    recorded.
  * With the `vision-cuda` extra and the team's permission, the batch size is chosen by profiling one forward pass
    against the measured free VRAM (80 % headroom, at most 8). A CUDA error falls back to the CPU.
  * The CUDA path has not been executed on this laptop.
* The model is never chosen automatically: an engineer names a registered model id (`damage_model`) for each processing request.
  Weights are verified against the model card's SHA-256 before use.
