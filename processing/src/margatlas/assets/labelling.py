"""Custom asset dataset tooling: export MARGATLAS frames for labelling, import CVAT annotations, build splits.

Workflow (labelling itself is done by people, in CVAT or any tool exporting "CVAT for images 1.1" XML):

1. ``assets export-labels``: frames extracted by an M03 ingest run -> ``<task>/images/*.jpg``, ``manifest.json``
   (survey, route, segment, frame index, monotonic time, image SHA-256), ``labels.json`` (CVAT label constructor),
   ``GUIDELINES.md`` (from the taxonomy). Images contain unredacted scenes: keep tasks on local / project storage.
2. Label in CVAT. For an EVALUATION set, label from scratch (no model pre-annotation) - "independent labels".
3. ``assets import-labels --mode from_scratch|model_assisted --labeller <code>``: validates the XML against the
   manifest and taxonomy and stores records under ``<data_dir>/datasets/assets/tasks/<task_id>/``.
4. ``assets build-index``: groups images by route, links near-duplicates across routes (repeated surveys of the
   same road) with ORB/RANSAC, assigns whole groups to train/val/test, and audits leakage.

No labels are generated automatically: absent labels mean "not labelled", never "absent asset".
"""

from __future__ import annotations

import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from ..contracts.capture import SurveyManifest
from ..contracts.ingest import FrameAssociation, FrameQuality
from ..damage.dataset import ImageRecord, assign_groups, assign_splits, dhash, leakage_audit
from ..package.validate import sha256_file
from .taxonomy import BY_KEY, CATEGORIES, KEYS

MODES = ("from_scratch", "model_assisted")


def _route_ok(route: str) -> str:
    if not route or any(c in route for c in "/\\ :"):
        raise ValueError("route id must be non-empty without '/', '\\', ':' or spaces")
    return route


def export_task(pkg: Path, ingest_run: Path, out_root: Path, route: str, *, every_n: int = 1) -> Path:
    """Write a labelling task from the frames an M03 run extracted (every_n-th sampled frame)."""
    route = _route_ok(route)
    man = SurveyManifest.model_validate_json((pkg / "manifest.json").read_bytes())
    ing = json.loads((ingest_run / "run.json").read_text())
    if ing.get("module") != "processing.ingest" or ing["inputs"].get("manifest.json") != sha256_file(
        pkg / "manifest.json"
    ):
        raise ValueError("ingest run does not belong to this package")
    task_id = "lt_" + hashlib.sha256(f"{man.survey_id}|{ing['run_id']}|{route}|{every_n}".encode()).hexdigest()[:12]
    task = out_root / task_id
    if task.exists():
        raise FileExistsError(task)
    (task / "images").mkdir(parents=True)
    frames = []
    for sdir in sorted((ingest_run / "video").iterdir()):
        assoc = {}
        fa = sdir / "frame_association.jsonl"
        if fa.is_file():
            for line in fa.read_text().splitlines():
                a = FrameAssociation.model_validate_json(line)
                assoc[a.frame_index] = a
        rows = [FrameQuality.model_validate_json(x) for x in (sdir / "frame_quality.jsonl").read_text().splitlines()]
        for k, q in enumerate(r for r in rows if r.image_path):
            if k % every_n:
                continue
            name = f"{man.survey_id}_{sdir.name}_{q.frame_index:06d}.jpg"
            shutil.copy2(ingest_run / q.image_path, task / "images" / name)
            a = assoc.get(q.frame_index)
            frames.append(
                {
                    "file": name,
                    "segment_id": sdir.name,
                    "frame_index": q.frame_index,
                    "t_mono_ns": q.t_mono_ns,
                    "image_sha256": sha256_file(task / "images" / name),
                    "width_px": q.width_px,
                    "height_px": q.height_px,
                    "lat_deg": a.lat_deg if a else None,
                    "lon_deg": a.lon_deg if a else None,
                    "position_uncertainty_m": a.position_uncertainty_m if a else None,
                }
            )
    manifest = {
        "task_id": task_id,
        "survey_id": man.survey_id,
        "route": route,
        "data_status": man.data_status,
        "ingest_run_id": ing["run_id"],
        "created_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "taxonomy": list(KEYS),
        "frames": frames,
        "privacy": "unredacted imagery - keep local; redact faces/plates before any sharing",
    }
    (task / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    labels = [
        {
            "name": c.key,
            "type": "rectangle" if c.annotate_as == "box" else "polygon",
            "attributes": [{"name": "occluded", "input_type": "checkbox", "values": ["false", "true"]}]
            + (
                [{"name": "facing", "input_type": "select", "values": ["front", "back"]}]
                if c.key == "signboard"
                else []
            ),
        }
        for c in CATEGORIES
    ]
    (task / "labels.json").write_text(json.dumps(labels, indent=2) + "\n")
    g = [
        "# MARGATLAS asset labelling guidelines",
        "",
        "Label every visible instance of each category. Leave a frame empty only if it truly contains none.",
        "For EVALUATION tasks: label from scratch, without model pre-annotations (import with --mode from_scratch).",
        "",
    ]
    for c in CATEGORIES:
        g += [f"## {c.key} ({c.annotate_as})", c.definition, "", c.guideline, ""]
    (task / "GUIDELINES.md").write_text("\n".join(g))
    return task


def _parse_points(s: str) -> list[tuple[float, float]]:
    pts = []
    for p in s.split(";"):
        x, y = p.split(",")
        pts.append((float(x), float(y)))
    return pts


def parse_cvat_xml(xml_path: Path) -> dict[str, dict]:
    """CVAT for images 1.1 -> {image name: {width, height, shapes: [{label, kind, box|points, attributes}]}}."""
    root = ET.parse(xml_path).getroot()
    out = {}
    for im in root.iter("image"):
        shapes = []
        for el in im:
            attrs = {a.get("name"): (a.text or "").strip() for a in el.findall("attribute")}
            if el.tag == "box":
                b = tuple(float(el.get(k)) for k in ("xtl", "ytl", "xbr", "ybr"))
                shapes.append(
                    {
                        "label": el.get("label"),
                        "kind": "box",
                        "box": b,
                        "attributes": attrs,
                        "occluded": el.get("occluded") == "1",
                    }
                )
            elif el.tag == "polygon":
                shapes.append(
                    {
                        "label": el.get("label"),
                        "kind": "polygon",
                        "points": _parse_points(el.get("points", "")),
                        "attributes": attrs,
                        "occluded": el.get("occluded") == "1",
                    }
                )
            elif el.tag in ("polyline", "points", "mask", "ellipse", "cuboid", "skeleton", "tag"):
                shapes.append({"label": el.get("label"), "kind": el.tag})
        out[im.get("name").split("/")[-1]] = {
            "width": int(im.get("width")),
            "height": int(im.get("height")),
            "shapes": shapes,
        }
    return out


def import_task(task_dir: Path, xml_path: Path, dataset_dir: Path, *, mode: str, labeller: str) -> dict:
    """Validate a CVAT export against the task manifest + taxonomy and store image records. Returns a report."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not labeller or len(labeller) > 64:
        raise ValueError("labeller must be a short pseudonymous code")
    man = json.loads((task_dir / "manifest.json").read_text())
    frames = {f["file"]: f for f in man["frames"]}
    ann = parse_cvat_xml(xml_path)
    errors, warnings = [], []
    unknown = sorted(set(ann) - set(frames))
    if unknown:
        errors.append(f"{len(unknown)} annotated images not in the task manifest, e.g. {unknown[:3]}")
    missing = sorted(set(frames) - set(ann))
    if missing:
        warnings.append(f"{len(missing)} task images absent from the export (treated as NOT labelled, excluded)")
    out_dir = dataset_dir / "tasks" / man["task_id"]
    recs, counts = [], Counter()
    for name, a in sorted(ann.items()):
        if name not in frames:
            continue
        f = frames[name]
        src = task_dir / "images" / name
        if sha256_file(src) != f["image_sha256"]:
            errors.append(f"{name}: image changed since export (SHA-256 mismatch)")
            continue
        img = cv2.imread(str(src), cv2.IMREAD_GRAYSCALE)
        h, w = img.shape
        if (a["width"], a["height"]) != (w, h):
            errors.append(f"{name}: annotation size {a['width']}x{a['height']} != image {w}x{h}")
            continue
        boxes, issues = [], []
        for s in a["shapes"]:
            if s["label"] not in BY_KEY:
                errors.append(f"{name}: label '{s['label']}' not in the taxonomy")
                continue
            if s["kind"] not in ("box", "polygon"):
                errors.append(f"{name}: unsupported shape type '{s['kind']}' for {s['label']}")
                continue
            if s["kind"] == "polygon":
                pts = np.array(s["points"], float)
                if len(pts) < 3:
                    errors.append(f"{name}: polygon with < 3 points ({s['label']})")
                    continue
                x0, y0 = pts.min(0)
                x1, y1 = pts.max(0)
            else:
                x0, y0, x1, y1 = s["box"]
                pts = None
            cx0, cy0, cx1, cy1 = max(0.0, x0), max(0.0, y0), min(float(w), x1), min(float(h), y1)
            if (cx0, cy0, cx1, cy1) != (x0, y0, x1, y1):
                issues.append(f"shape_clipped:{s['label']}")
            if cx1 - cx0 < 2 or cy1 - cy0 < 2:
                errors.append(f"{name}: degenerate {s['label']} shape")
                continue
            b = {
                "label": s["label"],
                "x0": round(cx0, 1),
                "y0": round(cy0, 1),
                "x1": round(cx1, 1),
                "y1": round(cy1, 1),
                "occluded": s.get("occluded", False),
            }
            if pts is not None:
                b["polygon"] = [[round(float(px), 1), round(float(py), 1)] for px, py in np.clip(pts, 0, [w, h])]
            if s.get("attributes"):
                b["attributes"] = s["attributes"]
            boxes.append(b)
            counts[s["label"]] += 1
        rel = f"tasks/{man['task_id']}/images/{name}"
        recs.append(
            ImageRecord(
                rel,
                "MARGATLAS",
                w,
                h,
                f["image_sha256"],
                dhash(img),
                boxes,
                issues,
                route=man["route"],
                labelling_mode=mode,
                source_task=man["task_id"],
            )
        )
    report = {
        "task_id": man["task_id"],
        "route": man["route"],
        "survey_id": man["survey_id"],
        "mode": mode,
        "labeller": labeller,
        "images": len(recs),
        "instances": dict(counts),
        "errors": errors,
        "warnings": warnings,
        "xml_sha256": sha256_file(xml_path),
        "imported_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "data_status": man["data_status"],
    }
    if errors:
        report["status"] = "rejected"
        return report
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    for r in recs:
        shutil.copy2(task_dir / "images" / Path(r.image).name, dataset_dir / r.image)
    (out_dir / "records.jsonl").write_text("".join(r.to_json() + "\n" for r in recs))
    report["status"] = "imported"
    (out_dir / "import_report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def build_index(dataset_dir: Path, *, seed: int = 0, log=print) -> Path:
    """Merge imported tasks; group by route + cross-route near-duplicates; split 70/15/15 by group; audit."""
    recs: list[ImageRecord] = []
    for rf in sorted((dataset_dir / "tasks").glob("*/records.jsonl")):
        recs += [ImageRecord.from_json(x) for x in rf.read_text().splitlines() if x.strip()]
    if not recs:
        raise ValueError("no imported labelling tasks")
    stats = assign_groups(recs, dataset_dir, log=log)  # ORB near-duplicates across all routes
    inl = stats.pop("_inliers")
    # merge ORB groups with route groups (union-find over group labels)
    parent: dict[str, str] = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for r in recs:
        a, b = find("route:" + r.route), find("orb:" + r.group)
        if a != b:
            parent[max(a, b)] = min(a, b)
    for r in recs:
        r.group = "g:" + hashlib.sha1(find("route:" + r.route).encode()).hexdigest()[:12]
    assign_splits(recs, seed=seed)
    idx = dataset_dir / "index.jsonl"
    idx.write_text("".join(r.to_json() + "\n" for r in recs))
    by_split = Counter(r.split for r in recs)
    routes = {s: sorted({r.route for r in recs if r.split == s}) for s in ("train", "val", "test")}
    shared = set(routes["train"]) & (set(routes["val"]) | set(routes["test"]))
    summary = {
        "images": len(recs),
        "splits": dict(by_split),
        "routes_by_split": routes,
        "routes_shared_across_splits": sorted(shared),
        "instances_by_split": {
            s: dict(Counter(b["label"] for r in recs if r.split == s for b in r.boxes)) for s in by_split
        },
        "labelling_modes_by_split": {
            s: dict(Counter(r.labelling_mode for r in recs if r.split == s)) for s in by_split
        },
        "grouping": stats,
        "leakage_audit": leakage_audit(recs, inl),
        "index_sha256": sha256_file(idx),
        "split_policy": "whole routes plus ORB-verified cross-route near-duplicates form one group; groups split 70/15/15",
    }
    (dataset_dir / "index_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return idx
