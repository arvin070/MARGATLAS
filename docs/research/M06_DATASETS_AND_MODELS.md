# M06 research: road-damage datasets and model licences (checked 2026-12-18)

Scope: availability, licensing and suitability of datasets and model families for MARGATLAS road-damage
detection on an RTX 3050 (6 GB) laptop. Facts below were read from the official pages listed under each item;
anything not confirmed is marked **unverified**. This is not legal advice — licence interpretation for any
release or deployment needs the team's / institution's review.

## 1. Datasets

### RDD2022 (Arya et al., CRDDC'2022) — primary candidate
* Sources read: figshare API record 21431547; sekilab/RoadDamageDetector README; arXiv 2209.08538 (paper PDF).
* Content: 47,420 images, 6 countries; train set 38,385 images / 55,007 boxes; test images released **without
  labels**. Classes: **D00 longitudinal crack, D10 transverse crack, D20 alligator crack, D40 pothole**
  (RDD2018's D01, D11, D43 crosswalk blur, D44 white-line blur are dropped). Annotation: bounding boxes,
  PASCAL VOC XML (LabelImg/CVAT). No masks.
* India subset: 7,706 train + 1,959 test images, 6,831 train boxes (D00 1,555 · **D10 68** · D20 2,021 ·
  D40 3,187); car-mounted smartphones (dashboard/windshield), captured 960×720 and resized to 720×720;
  Delhi, Gurugram and Haryana roads. China_MotorBike: smartphone on motorbikes at ~30 km/h, 512×512 —
  closest to the two-wheeler setup. US subset: **Google Street View images** (640×640).
* Licence: sekilab README states the images are **CC BY-SA 4.0**; arXiv listing links CC BY-SA 4.0.
  The figshare record itself has **no licence set** (`license: null`). Faces/plates blurred where noticed.
* Download: figshare zip 13.26 GB; per-country packages on the authors' S3 (India 502 MB, China_MotorBike 183 MB).
* Concerns: (a) ShareAlike — adapted datasets must stay CC BY-SA; whether trained weights are "adaptations" is
  legally unsettled; (b) the US subset is Street View imagery whose own terms may restrict reuse — **exclude it**
  unless cleared; (c) no route / GPS / sequence IDs: images from one drive are near-duplicates, so random splits
  leak (see §4); (d) boxes only — no area/severity measurement.

### RDD2020 (Mendeley 10.17632/5ty2wb6gvg.1)
* 26,336 images (India, Japan, Czech), same four classes. Mendeley licence field: **CC BY-NC 3.0**
  (non-commercial). Superseded by RDD2022 (which contains the RDD2020 data); conflicting licence statements →
  use RDD2022 only.

### Crack500 (Yang et al., Temple University)
* Host: github.com/fyangneil/pavement-crack-detection (data on Google Drive / OneDrive / Baidu). Phone-captured
  pavement close-ups, pixel masks (CrackSeg9k reports 3,126 crops at 2000×1500). **No licence stated**; README
  only asks for citation → treat as **"all rights reserved / research use by permission"**: not usable for a
  distributed model without asking the authors. A Mendeley "noisy masks" derivative is CC BY 4.0 for its own
  label files only.

### CrackForest (CFD)
* github.com/cuilimeng/CrackForest-dataset: 118 images (480×320), hand-labelled contours. Terms: **"made
  available for non-commercial research purposes only."** Tiny; close-up top-down views, unlike our forward view.

### Merged crack sets
* CrackSeg9k (9,255 images, Harvard Dataverse) and khanhha/crack_segmentation (~11,200 images): no licence for
  the combined data; they include CFD (non-commercial) and Crack500 (no licence) → inherit the most restrictive
  terms; **not usable** beyond non-commercial research.

### Other candidates (not yet verified — would need a licence read before use)
* **Pothole Mix** (Mendeley kfth5g2xk3, 4,340 image/mask pairs, potholes + cracks) — licence value not seen.
* **Attain** (PMC12167439, 2,293 windshield smartphone images, includes ravelling and lane/shoulder drop-off with
  severity) — the only found source touching ravelling/shoulders; licence unverified.
* **PaveSync** (arXiv 2512.20011, 52,854 images, 13 conditions, merged) — merged-dataset licence issues likely.
* Roboflow re-uploads ("IndiaRoadDamage", pothole sets) say CC BY 4.0 but are third-party re-hosts of other
  sources; their stated licence cannot be trusted over the originals.
* IDD (Indian Driving Dataset) is scene segmentation (34 classes, no damage labels); licence not confirmed.

## 2. Target categories vs. available annotated data

| MARGATLAS category | Usable labelled data found | Status for M06 |
|---|---|---|
| Potholes | RDD2022 D40 (boxes; India 3,187) | **supported (detection)** |
| Longitudinal cracks | RDD2022 D00 | **supported (detection)** |
| Transverse cracks | RDD2022 D10 (India only 68 instances) | supported, India performance likely weak — measure |
| Alligator cracks | RDD2022 D20 | **supported (detection)** |
| Crack masks (segmentation) | Crack500 (no licence), CFD (NC), merged sets (NC/unknown) | **not supported without permission or own labels** |
| Edge failures, damaged shoulders | none verified (Attain partly, licence unknown) | **excluded** until custom-labelled |
| Waterlogging | none found | **excluded** |
| Ravelling, surface deterioration | Attain (ravelling, licence unknown) | **excluded** until verified/custom-labelled |

Per the brief, unsupported categories are not introduced. They need a labelled Indian dataset (MARGATLAS
captures + a labelling protocol), which is a data-collection task, not a modelling task.

## 3. Model families and licences

| Option | Code licence | Pretrained weights | Fit for RTX 3050 6 GB | Notes |
|---|---|---|---|---|
| Ultralytics YOLO (v8/11, det + seg) | **AGPL-3.0** (Enterprise licence for closed use) | release assets; licence not stated separately | yes (n/s at 640, batch 8–16) | easiest training/export; AGPL obligations if the model/service is distributed or offered over a network unless the whole system is AGPL-compatible |
| YOLOX | Apache-2.0 | not stated (COCO-trained) | yes (s) | older, solid; permissive code |
| RT-DETR (lyuwenyu) | Apache-2.0 | not stated (COCO / COCO+Objects365) | R18 yes, tighter | transformer detector, slower training |
| RTMDet (MMDetection) | Apache-2.0 | not stated | yes (tiny/s) | heavy framework dependency stack |
| U-Net (segmentation_models.pytorch) | MIT (per-file exceptions) | encoder-specific; **MiT/SegFormer encoder is NVIDIA non-commercial** | yes | only useful if a licensable mask dataset exists |
| SegFormer (NVIDIA) | NVIDIA Source Code Licence | **non-commercial (research/evaluation) only**, incl. fine-tuned derivatives | B0/B1 yes | excluded for anything beyond research |
| torchvision models | BSD-3 code | "may have their own licenses … derived from the dataset" | yes | ImageNet/COCO terms apply to weights |

All COCO/ImageNet-pretrained weights carry their training-data terms (COCO images are Flickr photos under
various licences; ImageNet terms are research-oriented). No option is licence-free; choose with the intended
release model in mind.

## 4. Leakage and evaluation design (applies whatever is chosen)
* RDD2022 has no route or sequence IDs, and adjacent frames from one drive are near-duplicates. Plan:
  (1) group images by perceptual-hash similarity + filename sequence within each country package, and assign
  whole groups to train/val/test; (2) report a **country-held-out** evaluation (e.g. train without India,
  test on India) next to the in-country split; (3) the official test labels are not public, so India test =
  group-split of the India train set, clearly labelled as such.
* MARGATLAS captures: split by survey route (and repeated passes of one road go to the same split).
* Metrics: per-class precision, recall, F1 at stated IoU/score thresholds, mAP@0.5 and mAP@0.5:0.95 (COCO
  evaluator); targets (precision ≥ 85 %, recall ≥ 80 %) reported as targets, never assumed met. RDD2022 was not
  collected at survey scale; published CRDDC F1 scores are around 0.6–0.7, so the targets may not be reached.

## 5. Recommendation (pending the team's licensing decision)
1. **Data:** RDD2022 without the US (Street View) subset; four box classes; India + Japan + Czech +
   China_MotorBike + Norway. Crack segmentation and the five unsupported categories deferred to own labels.
2. **Model:** if MARGATLAS is released as an open-source (AGPL-compatible) hackathon/research project →
   Ultralytics YOLO11n/s detection (fastest route to measured results on the 3050, CPU/ONNX export).
   If a permissive or closed licence is required → YOLOX-s (Apache-2.0) trained from the COCO checkpoint, or from
   ImageNet backbone weights, accepting more engineering.
3. **Not used:** SegFormer/MiT (non-commercial), CFD and merged crack sets (non-commercial / unlicensed),
   RDD2020 Mendeley copy (NC), Roboflow re-hosts.

## Sources read
* https://api.figshare.com/v2/articles/21431547 · https://github.com/sekilab/RoadDamageDetector ·
  https://arxiv.org/abs/2209.08538 (and PDF) · https://data.mendeley.com/datasets/5ty2wb6gvg/1
* https://github.com/fyangneil/pavement-crack-detection · https://github.com/cuilimeng/CrackForest-dataset ·
  https://data.mendeley.com/datasets/wddt4gbttd/1 · https://github.com/khanhha/crack_segmentation ·
  https://arxiv.org/abs/2208.13054
* https://github.com/ultralytics/ultralytics · https://huggingface.co/nvidia/mit-b0 ·
  https://github.com/NVlabs/SegFormer · https://github.com/qubvel-org/segmentation_models.pytorch ·
  https://github.com/lyuwenyu/RT-DETR · https://github.com/Megvii-BaseDetection/YOLOX ·
  https://github.com/open-mmlab/mmdetection · https://docs.pytorch.org/vision/stable/models.html
* Search leads only (not verified): data.mendeley.com/datasets/kfth5g2xk3 (Pothole Mix),
  ncbi.nlm.nih.gov/pmc/articles/PMC12167439 (Attain), arxiv.org/abs/2512.20011 (PaveSync), IDD.
