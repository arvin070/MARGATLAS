# M07 research: roadside-asset class coverage of available models and datasets (checked 2026-12-18)

Not legal advice. "Unverified" = could not be confirmed from an official page (JS-rendered page, image-only class
list, or login wall).

## Pretrained models / datasets vs. MARGATLAS asset categories

| MARGATLAS category | COCO (torchvision weights in use) | Mapillary Vistas v1.2 (65 classes) | IDD (34 classes) |
|---|---|---|---|
| Streetlights | — | **Street Light** | unverified |
| Bus stops | — (only "bus" vehicle, "bench") | — | unverified |
| Culverts | — | — | unverified |
| Drainage channels | — | partial: **Catch Basin** (inlet), Manhole | unverified |
| Signboards | partial: "stop sign" only | **Traffic Sign (Front)**, Traffic Sign (Back), Traffic Sign Frame, **Billboard**, **Banner** | "billboard" (named on IDD details page); others unverified |
| Road milestones | — | — | unverified |
| Guardrails | — | **Guard Rail** (also Barrier) | unverified |
| Pedestrian crossings | — | **Crosswalk - Plain**, **Lane Marking - Crosswalk** | unverified |
| Visible footpaths | — | **Sidewalk**, Pedestrian Area | unverified |
| Road shoulders | — | — (Curb, Curb Cut only) | "drivable areas besides the road" (wording only) |

Sources: COCO list read from the installed `torchvision` weights metadata (`FasterRCNN_MobileNet_V3_Large_FPN_Weights
.COCO_V1.meta["categories"]`); Vistas class names from the `id2label` map of
https://huggingface.co/facebook/mask2former-swin-large-mapillary-vistas-semantic/raw/main/config.json; IDD from
https://idd.insaan.iiit.ac.in/dataset/details/ and arXiv 1811.10200 (class hierarchy only as images).

## Licences and access

| Item | Licence / terms | Access |
|---|---|---|
| Mask2Former Mapillary Vistas weights (Swin-L) | Mask2Former MODEL_ZOO.md: all downloadable models "licensed under the Creative Commons Attribution-NonCommercial 4.0" (HF card says "other") | public download (~0.9 GB); heavy on CPU |
| Mask2Former code | MIT (parts Apache-2.0) | public; repository archived |
| Mapillary Vistas dataset | **unverified** (dataset page is JS-rendered; repo LICENSE is MIT for scripts only) | unverified (account likely) |
| Mapillary Traffic Sign Dataset | unverified (JS-rendered page) | unverified |
| IDD | licence "displayed before downloading" (not public) | **registration / login required** |
| Cityscapes (and models trained on it, e.g. SegFormer/OneFormer Cityscapes) | "non-commercial purposes"; no commercial use of derivatives | registration |

## Consequences for M07

* No pretrained model available under clear terms detects bus stops, culverts, milestones, drainage channels or
  road shoulders. Vistas-trained weights cover streetlights, signboards, guardrails, crossings and footpaths but
  are **non-commercial** and were not adopted without a team licensing decision.
* No independently labelled evaluation data could be obtained without account registration (IDD, likely Vistas),
  which the team must do itself if it wants those sources.
* Therefore every category starts as **unsupported** (no validated detector). The deliverable is the pipeline,
  taxonomy, labelling workflow for custom Indian data, detector training/evaluation reuse, and the observation
  contract — and per-class metrics are reported only once independently labelled data exist.
