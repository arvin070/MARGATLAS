"""RDD2022 preparation: VOC validation/conversion, near-duplicate grouping, leakage-safe splits.

Index rows (JSONL, one per image): {image, country, width, height, sha256, dhash, group, split, boxes:[{label,
x0,y0,x1,y1}], issues}. Boxes are pixel coordinates of the stored image (x right, y down), x0 < x1, y0 < y1.

Leakage control: RDD2022 has no route / sequence IDs. Measured on the India subset (2026-12-18): consecutive
file numbers are NOT more similar than random pairs (median thumbnail correlation 0.563 vs 0.574), so filename
order is not used. Near-duplicates (same place photographed again) are found by candidate search with a 256-bit
difference hash (k nearest within a country) and verified by ORB features + RANSAC homography: random pairs gave
<= 7 inliers (max of 60), true near-duplicates 20-355. Pairs with >= min_inliers are linked; connected groups go
to one split. The audit reports borderline pairs (between 12 and min_inliers inliers) that cross splits.
"""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

CLASSES = ("D00", "D10", "D20", "D40")
CLASS_NAMES = {"D00": "longitudinal_crack", "D10": "transverse_crack", "D20": "alligator_crack", "D40": "pothole"}
TARGET_CATEGORY = {"D00": "longitudinal_crack", "D10": "transverse_crack", "D20": "alligator_crack", "D40": "pothole"}


@dataclass
class ImageRecord:
    image: str
    country: str
    width: int
    height: int
    sha256: str
    dhash: int
    boxes: list[dict]
    issues: list[str] = field(default_factory=list)
    group: str = ""
    split: str = ""
    route: str = ""  # survey route id (MARGATLAS labelled data); empty for public datasets
    labelling_mode: str = ""  # from_scratch | model_assisted (MARGATLAS labelled data)
    source_task: str = ""

    def to_json(self) -> str:
        d = self.__dict__.copy()
        d["dhash"] = f"{self.dhash:016x}"
        return json.dumps(d, sort_keys=True)

    @staticmethod
    def from_json(s: str) -> ImageRecord:
        d = json.loads(s)
        d["dhash"] = int(d["dhash"], 16)
        return ImageRecord(**d)


def dhash(gray: np.ndarray) -> int:
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def extract_country_zip(zpath: Path, out_root: Path) -> Path:
    """Extract one country zip (train split only; the official test split has no labels) with path checks."""
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            n = info.filename
            if n.startswith("/") or ".." in Path(n).parts:
                raise ValueError(f"unsafe path in {zpath.name}: {n}")
        members = [i for i in z.infolist() if "/train/" in i.filename and not i.is_dir()]
        for i in members:
            target = out_root / i.filename
            if not target.is_file() or target.stat().st_size != i.file_size:
                z.extract(i, out_root)
    tops = {Path(i.filename).parts[0] for i in members}
    return out_root / sorted(tops)[0]


def parse_voc(xml_path: Path) -> tuple[tuple[int, int] | None, list[dict], list[str]]:
    issues: list[str] = []
    try:
        root = ET.parse(xml_path).getroot()
    except ET.ParseError as e:
        return None, [], [f"xml_parse_error: {e}"]
    size = root.find("size")
    wh = None
    if size is not None:
        try:
            wh = (int(float(size.findtext("width"))), int(float(size.findtext("height"))))
        except (TypeError, ValueError):
            issues.append("bad_size_tag")
    boxes = []
    for obj in root.findall("object"):
        name = (obj.findtext("name") or "").strip()
        bb = obj.find("bndbox")
        if bb is None:
            issues.append(f"object_without_box:{name}")
            continue
        try:
            x0, y0, x1, y1 = (float(bb.findtext(k)) for k in ("xmin", "ymin", "xmax", "ymax"))
        except (TypeError, ValueError):
            issues.append(f"bad_box_values:{name}")
            continue
        boxes.append({"label": name, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    return wh, boxes, issues


def clean_boxes(boxes: list[dict], w: int, h: int) -> tuple[list[dict], list[str]]:
    out, issues = [], []
    for b in boxes:
        if b["label"] not in CLASSES:
            issues.append(f"unsupported_label:{b['label']}")
            continue
        x0, y0, x1, y1 = max(0.0, b["x0"]), max(0.0, b["y0"]), min(float(w), b["x1"]), min(float(h), b["y1"])
        if (x0, y0, x1, y1) != (b["x0"], b["y0"], b["x1"], b["y1"]):
            issues.append(f"box_clipped:{b['label']}")
        if x1 - x0 < 2 or y1 - y0 < 2:
            issues.append(f"degenerate_box_dropped:{b['label']}")
            continue
        out.append(
            {"label": b["label"], "x0": round(x0, 1), "y0": round(y0, 1), "x1": round(x1, 1), "y1": round(y1, 1)}
        )
    return out, issues


def index_country(country_dir: Path, country: str, data_root: Path) -> list[ImageRecord]:
    img_dir = country_dir / "train" / "images"
    xml_dir = country_dir / "train" / "annotations" / "xmls"
    recs = []
    for img_path in sorted(img_dir.glob("*.jpg")):
        issues: list[str] = []
        raw = img_path.read_bytes()
        arr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        if arr is None:
            recs.append(
                ImageRecord(
                    str(img_path.relative_to(data_root)),
                    country,
                    0,
                    0,
                    hashlib.sha256(raw).hexdigest(),
                    0,
                    [],
                    ["unreadable_image"],
                )
            )
            continue
        h, w = arr.shape
        xml = xml_dir / (img_path.stem + ".xml")
        boxes: list[dict] = []
        if xml.is_file():
            wh, raw_boxes, iss = parse_voc(xml)
            issues += iss
            if wh and wh != (w, h):
                issues.append(f"xml_size_{wh[0]}x{wh[1]}_differs_from_image_{w}x{h}")
            boxes, iss2 = clean_boxes(raw_boxes, w, h)
            issues += iss2
        else:
            issues.append("missing_annotation_file")
        recs.append(
            ImageRecord(
                str(img_path.relative_to(data_root)),
                country,
                w,
                h,
                hashlib.sha256(raw).hexdigest(),
                dhash(arr),
                boxes,
                issues,
            )
        )
    return recs


def _dhash256(gray: np.ndarray) -> np.ndarray:
    small = cv2.resize(gray, (17, 16), interpolation=cv2.INTER_AREA)
    return np.packbits((small[:, 1:] > small[:, :-1]).ravel())


class _OrbVerifier:
    def __init__(self, data_root: Path, size: int = 360, features: int = 800):
        self.root, self.size = data_root, size
        self.orb = cv2.ORB_create(features)
        self.bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        self.cache: dict[str, tuple] = {}

    def gray(self, rel: str) -> np.ndarray:
        g = cv2.imread(str(self.root / rel), cv2.IMREAD_GRAYSCALE)
        return cv2.resize(g, (self.size, self.size), interpolation=cv2.INTER_AREA)

    def kp(self, rel: str):
        if rel not in self.cache:
            self.cache[rel] = self.orb.detectAndCompute(self.gray(rel), None)
        return self.cache[rel]

    def inliers(self, a: str, b: str) -> int:
        ka, da = self.kp(a)
        kb, db = self.kp(b)
        if da is None or db is None or len(ka) < 10 or len(kb) < 10:
            return 0
        ms = [m for m, n in (p for p in self.bf.knnMatch(da, db, k=2) if len(p) == 2) if m.distance < 0.75 * n.distance]
        if len(ms) < 8:
            return len(ms)
        A = np.float32([ka[m.queryIdx].pt for m in ms])
        B = np.float32([kb[m.trainIdx].pt for m in ms])
        _, mask = cv2.findHomography(A, B, cv2.RANSAC, 4.0)
        return int(mask.sum()) if mask is not None else 0


def candidate_pairs(recs: list[ImageRecord], data_root: Path, k: int = 10) -> list[tuple[int, int]]:
    """k nearest neighbours by 256-bit dHash within each country (chunked popcount, bounded memory)."""
    pairs: set[tuple[int, int]] = set()
    by_country: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(recs):
        if r.width > 0:
            by_country[r.country].append(i)
    for idx in by_country.values():
        H = np.array(
            [
                _dhash256(cv2.resize(cv2.imread(str(data_root / recs[i].image), cv2.IMREAD_GRAYSCALE), (360, 360)))
                for i in idx
            ]
        )
        bits = np.unpackbits(H, axis=1).astype(np.uint8)
        for s0 in range(0, len(idx), 512):
            blk = bits[s0 : s0 + 512]
            D = (blk[:, None, :] != bits[None, :, :]).sum(2)
            for r_ in range(len(blk)):
                D[r_, s0 + r_] = 10_000
            nn = np.argpartition(D, min(k, len(idx) - 1) - 1, axis=1)[:, :k]
            for r_ in range(len(blk)):
                a = idx[s0 + r_]
                for c in nn[r_]:
                    b = idx[int(c)]
                    if a != b:
                        pairs.add((min(a, b), max(a, b)))
    return sorted(pairs)


def assign_groups(recs: list[ImageRecord], data_root: Path, *, k: int = 10, min_inliers: int = 20, log=print) -> dict:
    """Union-find over ORB-verified near-duplicate pairs. Returns verification statistics."""
    parent = list(range(len(recs)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    ver = _OrbVerifier(data_root)
    cand = candidate_pairs(recs, data_root, k)
    linked, inl = 0, {}
    for n, (a, b) in enumerate(cand):
        v = ver.inliers(recs[a].image, recs[b].image)
        inl[(a, b)] = v
        if v >= min_inliers:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
            linked += 1
        if n and n % 20000 == 0:
            log(f"verified {n}/{len(cand)} candidate pairs")
    for i, r in enumerate(recs):
        root = recs[find(i)]
        r.group = f"{root.country}:{hashlib.sha1(root.image.encode()).hexdigest()[:12]}"
    sizes = Counter(r.group for r in recs)
    return {
        "candidate_pairs": len(cand),
        "linked_pairs": linked,
        "min_inliers": min_inliers,
        "k": k,
        "groups": len(sizes),
        "largest_group": max(sizes.values()) if sizes else 0,
        "images_in_multi_image_groups": sum(v for v in sizes.values() if v > 1),
        "_inliers": inl,
    }


def assign_splits(recs: list[ImageRecord], fractions=(0.7, 0.15, 0.15), seed: int = 0) -> None:
    """Deterministic group-level split per country (stable under re-runs: hash of group id + seed)."""
    t, v, _ = fractions
    for r in recs:
        u = int(hashlib.sha256(f"{seed}:{r.group}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        r.split = "train" if u < t else "val" if u < t + v else "test"


def leakage_audit(
    recs: list[ImageRecord], inliers: dict[tuple[int, int], int], min_inliers: int = 20, borderline: int = 12
) -> dict:
    """Cross-split pairs among the verified candidates: 'linked' must be 0 by construction; 'borderline'
    (borderline <= inliers < min_inliers) is a sensitivity indicator for possible residual leakage."""
    out: dict = {}
    for (a, b), v in inliers.items():
        c = out.setdefault(
            recs[a].country, {"candidate_pairs": 0, "cross_split_linked": 0, "cross_split_borderline": 0}
        )
        c["candidate_pairs"] += 1
        if recs[a].split != recs[b].split:
            if v >= min_inliers:
                c["cross_split_linked"] += 1
            elif v >= borderline:
                c["cross_split_borderline"] += 1
    return out


def summarize(recs: list[ImageRecord]) -> dict:
    s: dict = {"images": len(recs), "by_country": {}, "issues": Counter()}
    for r in recs:
        c = s["by_country"].setdefault(
            r.country, {"images": 0, "groups": set(), "splits": Counter(), "boxes": Counter()}
        )
        c["images"] += 1
        c["groups"].add(r.group)
        c["splits"][r.split] += 1
        for b in r.boxes:
            c["boxes"][f"{r.split}:{b['label']}"] += 1
        for i in r.issues:
            s["issues"][i if i.startswith("unsupported_label") else i.split(":")[0]] += 1
    for c in s["by_country"].values():
        c["groups"] = len(c["groups"])
        c["splits"] = dict(c["splits"])
        c["boxes"] = dict(sorted(c["boxes"].items()))
    s["issues"] = dict(s["issues"])
    return s
