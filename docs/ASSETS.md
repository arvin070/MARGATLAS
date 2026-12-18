# M07 — Roadside asset and pedestrian-infrastructure intelligence

Code: `processing/src/margatlas/assets/` · research: [research/M07_ASSET_COVERAGE.md](research/M07_ASSET_COVERAGE.md).

**Status: pipeline implemented; no category is validated.** No licensable pretrained model covers the ten
categories (COCO covers none; Mapillary Vistas-trained weights cover five but are CC BY-NC 4.0), and no
independently labelled evaluation data could be obtained (IDD and Vistas need account registration). Per-class
precision/recall therefore cannot be reported yet; the tooling to create and evaluate such data is in place.

## Categories (`assets/taxonomy.py`)

streetlight, bus_stop, culvert, drain (drainage channel / inlet), signboard, milestone, guardrail,
pedestrian_crossing, footpath, road_shoulder — each with a definition, labelling guideline (box or polygon) and the
external coverage found. Support level per category is derived from registered asset model cards:
`validated` (independent per-class test metrics with ≥ 30 instances) · `unvalidated` (a model predicts it) ·
`unsupported` (no model). `margatlas assets taxonomy` prints the current levels (all `unsupported` today).

## Contract (`AssetObservation`, additive changes, logged in STATUS migrations)

New classes milestone, guardrail, pedestrian_crossing, footpath, road_shoulder. Fields: `classification_status`
(**confirmed** only when an engineer review confirmed/corrected it; **uncertain** = automatic, validated category,
unreviewed; **unsupported** = no independently validated detector for that category), `confidence` (raw score),
`segment_id`, `frame_index`, `t_mono_ns`, `bbox_px`, `mask_polygon_px`, `operational_status` (must be
`not_assessed` for streetlights — operation is never inferred from imagery; forbidden for other classes).
Evidence = raw video frame (package path, SHA-256, frame index, bbox); model version via `provenance.model`.

## Workflow

```bash
cd processing
uv run margatlas assets export-labels <survey_id> --ingest-run <M03 run> --route R001   # CVAT task (images, manifest, labels.json, GUIDELINES.md)
#   ... label in CVAT ("CVAT for images 1.1" export); evaluation tasks: label from scratch, no pre-annotation
uv run margatlas assets import-labels <task_dir> annotations.xml --mode from_scratch --labeller LAB-01
uv run margatlas assets build-index                     # route groups + cross-route near-duplicates -> 70/15/15
uv run --extra vision-cuda margatlas assets train --device cuda
uv run margatlas assets evaluate <model_id> --split val # thresholds
uv run margatlas assets evaluate <model_id> --split test  # refused unless test labels are independent
uv run margatlas assets observe <model_id> <survey_id> --ingest-run <M03 run>
```

* **Import validation:** labels must be taxonomy keys; only boxes/polygons; image SHA-256 and size must match the
  exported task; shapes clipped (reported) or rejected if degenerate; task images missing from the export are
  treated as *not labelled* (excluded), never as negatives. Any error rejects the whole import.
* **Leakage control:** whole routes form groups; ORB/RANSAC-verified near-duplicates across routes (repeated
  surveys of the same road) merge groups; groups split 70/15/15 deterministically; summary lists routes per split
  and audits cross-split near-duplicates.
* **Independence gate:** test evaluation is refused if any test image was labelled `model_assisted` or any test
  route also appears in training. Classes with ≥ 30 independent test instances become `validated_classes` in the
  model card.
* **Observation run** (`runs/<survey_id>/<run_id>/`): `visual_detections.jsonl` (category asset),
  `asset_observations.jsonl`, `asset_coverage.json` (frames analysed, support level and count per category, and the
  statements "absence of a detection is never evidence of absence" and "streetlight operation not assessed").
  Positions are null with a reason until offset-aware geolocation is implemented (camera position per frame is in
  the M03 frame association).
* Detector: the M06 torchvision Faster R-CNN stack with the taxonomy as class list (polygons trained as their
  bounding boxes; polygon masks are preserved in the labelled data for a future segmentation model).

## Tests (`tests/test_assets.py`, 8)

Streetlight operation never inferred; confirmed requires review; bbox/mask/frame validation; taxonomy covers every
AssetClass and support levels derive from cards; export task contents and refusals; import of valid CVAT XML (boxes,
polygons, attributes) and rejection of unknown labels, unsupported shapes, size mismatch, tampered images and invalid
modes; repeated survey under another route id grouped into one split + independence gate refusing model-assisted /
shared-route test sets; observation run producing valid VisualDetection + AssetObservation records and coverage
statements (untrained model — plumbing only).

## Not done / limitations

No labelled data and no trained asset model yet → **no per-class precision/recall measured**. Segmentation masks
not predicted (box detector). No geolocation (positions null). Vistas-based pre-labelling not adopted (non-commercial
weights; needs a team licensing decision).
