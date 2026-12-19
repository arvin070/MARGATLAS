"""M06 tests that need no downloaded data and no GPU: evaluator, VOC validation, grouping/splits/leakage audit,
augmentation geometry, ranged ZIP reading, CPU-only device policy, detector round trip on a tiny model."""

import io
import random
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

from margatlas.damage import remote_zip
from margatlas.damage.dataset import (
    ImageRecord,
    assign_groups,
    assign_splits,
    clean_boxes,
    dhash,
    index_country,
    leakage_audit,
    parse_voc,
)
from margatlas.damage.evaluate import average_precision, evaluate, iou_matrix, prf_at

HAS_TORCH = __import__("importlib.util").util.find_spec("torch") is not None
needs_torch = pytest.mark.skipif(not HAS_TORCH, reason="vision extra (torch) not installed")
if HAS_TORCH:
    import torch


def box(label, x0, y0, x1, y1, score=None):
    d = {"label": label, "x0": x0, "y0": y0, "x1": x1, "y1": y1}
    if score is not None:
        d["score"] = score
    return d


# ------------------------------------------------------------------ evaluator


def test_iou():
    a = np.array([[0, 0, 10, 10]], float)
    b = np.array([[5, 0, 15, 10], [20, 20, 30, 30]], float)
    assert np.allclose(iou_matrix(a, b), [[50 / 150, 0]])


def test_perfect_and_empty_predictions():
    gts = [[box("D40", 0, 0, 10, 10)], [box("D00", 5, 5, 50, 20)]]
    preds = [[box("D40", 0, 0, 10, 10, 0.9)], [box("D00", 5, 5, 50, 20, 0.8)]]
    r = evaluate(preds, gts, ("D00", "D40"))
    assert r["map50"] == pytest.approx(1.0) and r["micro"]["f1"] == pytest.approx(1.0)
    r0 = evaluate([[], []], gts, ("D00", "D40"), thresholds={"D00": 0.5, "D40": 0.5})
    assert r0["map50"] == 0.0 and r0["micro"]["recall"] == 0.0


def test_hand_computed_ap_and_prf():
    # 2 GT; predictions: TP(0.9), FP(0.8), TP(0.7)  -> precision envelope 1, 2/3 ; AP101 = (51*1 + 50*2/3)/101
    gts = [[box("D10", 0, 0, 10, 10), box("D10", 20, 20, 30, 30)]]
    preds = [[box("D10", 0, 0, 10, 10, 0.9), box("D10", 50, 50, 60, 60, 0.8), box("D10", 20, 20, 30, 30, 0.7)]]
    r = evaluate(preds, gts, ("D10",), thresholds={"D10": 0.75})
    assert r["per_class"]["D10"]["ap50"] == pytest.approx((51 + 50 * 2 / 3) / 101, abs=1e-9)
    p = r["per_class"]["D10"]
    assert (p["tp"], p["fp"], p["fn"]) == (1, 1, 1) and p["precision"] == 0.5 and p["recall"] == 0.5


def test_duplicate_detections_count_as_false_positives():
    gts = [[box("D20", 0, 0, 10, 10)]]
    preds = [[box("D20", 0, 0, 10, 10, 0.9), box("D20", 1, 1, 10, 10, 0.85)]]
    p = prf_at(*__import__("margatlas.damage.evaluate", fromlist=["_match"])._match(preds, gts, "D20", 0.5), 0.5)
    assert (p["tp"], p["fp"]) == (1, 1)


def test_wrong_class_and_low_iou_are_not_matches():
    gts = [[box("D00", 0, 0, 10, 10)]]
    r = evaluate(
        [[box("D40", 0, 0, 10, 10, 0.9), box("D00", 8, 8, 20, 20, 0.9)]],
        gts,
        ("D00", "D40"),
        thresholds={"D00": 0.5, "D40": 0.5},
    )
    assert r["per_class"]["D00"]["tp"] == 0 and r["per_class"]["D40"]["fp"] == 1
    assert r["per_class"]["D40"]["ap50"] is None  # no GT for D40: AP undefined, not 0
    assert average_precision([], 0) is None


def test_val_thresholds_are_reused_on_test():
    gts = [[box("D40", 0, 0, 10, 10)]]
    preds = [[box("D40", 0, 0, 10, 10, 0.3)]]
    tuned = evaluate(preds, gts, ("D40",))
    assert tuned["thresholds"]["D40"] <= 0.3
    fixed = evaluate(preds, gts, ("D40",), thresholds={"D40": 0.5})
    assert fixed["per_class"]["D40"]["tp"] == 0


# ------------------------------------------------------------------ VOC parsing and validation


def _voc(path: Path, w, h, objs, size=True):
    o = "".join(
        f"<object><name>{n}</name><bndbox><xmin>{a}</xmin><ymin>{b}</ymin><xmax>{c}</xmax><ymax>{d}</ymax></bndbox></object>"
        for n, a, b, c, d in objs
    )
    s = f"<size><width>{w}</width><height>{h}</height></size>" if size else ""
    path.write_text(f"<annotation>{s}{o}</annotation>")


def test_voc_parse_and_clean(tmp_path):
    x = tmp_path / "a.xml"
    _voc(x, 100, 80, [("D00", 10, 10, 50, 30), ("D43", 1, 1, 9, 9), ("D40", 90, 70, 130, 95), ("D20", 5, 5, 6, 6)])
    wh, boxes, issues = parse_voc(x)
    assert wh == (100, 80) and not issues
    clean, iss = clean_boxes(boxes, 100, 80)
    assert [b["label"] for b in clean] == ["D00", "D40"]
    assert clean[1]["x1"] == 100 and clean[1]["y1"] == 80
    assert any(i.startswith("unsupported_label:D43") for i in iss)
    assert any(i.startswith("box_clipped:D40") for i in iss) and any(
        i.startswith("degenerate_box_dropped") for i in iss
    )
    (tmp_path / "bad.xml").write_text("<annotation><object>")
    assert parse_voc(tmp_path / "bad.xml")[2][0].startswith("xml_parse_error")


def test_index_country_detects_problems(tmp_path):
    c = tmp_path / "India" / "train"
    (c / "images").mkdir(parents=True)
    (c / "annotations" / "xmls").mkdir(parents=True)
    rng = np.random.default_rng(0)
    for i in range(3):
        cv2.imwrite(str(c / "images" / f"India_{i:06d}.jpg"), rng.integers(0, 255, (60, 80, 3), dtype=np.uint8))
    _voc(c / "annotations" / "xmls" / "India_000000.xml", 80, 60, [("D40", 10, 10, 40, 40)])
    _voc(c / "annotations" / "xmls" / "India_000001.xml", 640, 480, [("D00", 1, 1, 30, 30)])
    (c / "images" / "India_000003.jpg").write_bytes(b"not a jpeg")
    recs = index_country(tmp_path / "India", "India", tmp_path)
    by = {Path(r.image).stem: r for r in recs}
    assert by["India_000000"].boxes and not by["India_000000"].issues
    assert any("differs_from_image" in i for i in by["India_000001"].issues)
    assert "missing_annotation_file" in by["India_000002"].issues
    assert by["India_000003"].issues == ["unreadable_image"]


# ------------------------------------------------------------------ grouping, splits, leakage


def _scene(rng, h=360, w=480):
    img = cv2.GaussianBlur(rng.integers(0, 255, (h, w), dtype=np.uint8), (0, 0), 1.2)
    for _ in range(25):
        x, y = int(rng.integers(0, w - 40)), int(rng.integers(0, h - 40))
        cv2.rectangle(
            img, (x, y), (x + int(rng.integers(10, 40)), y + int(rng.integers(10, 40))), int(rng.integers(0, 255)), -1
        )
    return img


def _write_set(tmp_path, n_scenes=12, seed=0):
    """Each scene is photographed twice (second shot shifted + rescaled) -> true near-duplicate pairs."""
    rng = np.random.default_rng(seed)
    d = tmp_path / "India" / "train" / "images"
    d.mkdir(parents=True)
    recs = []
    for s in range(n_scenes):
        base = _scene(rng)
        shots = [base, cv2.resize(base[12:, 15:], (480, 360))]
        for k, img in enumerate(shots):
            name = f"India_{s * 2 + k:06d}.jpg"
            cv2.imwrite(str(d / name), img)
            recs.append(ImageRecord(f"India/train/images/{name}", "India", 480, 360, f"{s}{k}", dhash(img), []))
    return recs


def test_orb_grouping_links_true_duplicates_only(tmp_path):
    recs = _write_set(tmp_path)
    st = assign_groups(recs, tmp_path, k=5)
    inl = st.pop("_inliers")
    for s in range(12):
        assert recs[2 * s].group == recs[2 * s + 1].group  # re-shot of the same scene
    assert st["groups"] == 12 and st["largest_group"] == 2
    assign_splits(recs, seed=1)
    a = leakage_audit(recs, inl)["India"]
    assert a["cross_split_linked"] == 0


def test_random_split_leaks_and_audit_detects_it(tmp_path):
    recs = _write_set(tmp_path, seed=2)
    st = assign_groups(recs, tmp_path, k=5)
    inl = st.pop("_inliers")
    for i, r in enumerate(recs):
        r.split = "train" if i % 2 == 0 else "test"  # naive alternating split separates each re-shot pair
    assert leakage_audit(recs, inl)["India"]["cross_split_linked"] == 12


def test_splits_deterministic_and_group_level(tmp_path):
    recs = _write_set(tmp_path, seed=3)
    assign_groups(recs, tmp_path, k=5)
    a = [r.group for r in recs]
    assign_splits(recs, seed=7)
    first = [r.split for r in recs]
    assign_splits(recs, seed=7)
    assert first == [r.split for r in recs] and a == [r.group for r in recs]
    groups: dict[str, set] = {}
    for r in recs:
        groups.setdefault(r.group, set()).add(r.split)
    assert all(len(v) == 1 for v in groups.values())


# ------------------------------------------------------------------ augmentation


@needs_torch
def test_hflip_boxes_consistent():
    from margatlas.damage.model import TrainConfig, augment

    img = np.zeros((50, 100, 3), np.uint8)
    img[10:20, 5:25] = 255
    boxes = np.array([[5, 10, 25, 20]], np.float32)
    out, b, keep = augment(img, boxes, random.Random(0), TrainConfig(hflip_p=1.0, photometric_p=0.0))
    assert keep.tolist() == [True]
    assert np.allclose(b, [[75, 10, 95, 20]])
    ys, xs = np.nonzero(out[..., 0])
    assert xs.min() == 75 and xs.max() == 94


# ------------------------------------------------------------------ ranged ZIP


def test_remote_zip_reads_only_requested_members(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("RDD2022/India.zip", b"I" * 5000, compress_type=zipfile.ZIP_STORED)
        z.writestr("RDD2022/Norway.zip", b"N" * 9000, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("RDD2022/Japan.zip", b"J" * 7000, compress_type=zipfile.ZIP_DEFLATED)
    data = buf.getvalue()
    calls = []

    def fake_get(url, s, e, timeout=0):
        calls.append((s, e))
        return data[s : e + 1]

    monkeypatch.setattr(remote_zip, "_get", fake_get)
    ms = remote_zip.central_directory("x", len(data))
    assert [m.name for m in ms] == ["RDD2022/India.zip", "RDD2022/Norway.zip", "RDD2022/Japan.zip"]
    res = remote_zip.fetch_prefixes("x", len(data), ["RDD2022/India", "RDD2022/Japan"], tmp_path, workers=1)
    assert res["fetched"] == 2 and not res["failed"]
    assert (tmp_path / "RDD2022/India.zip").read_bytes() == b"I" * 5000 and (
        tmp_path / "RDD2022/Japan.zip"
    ).read_bytes() == b"J" * 7000
    assert not (tmp_path / "RDD2022/Norway.zip").exists()
    m = ms[0]
    bad = remote_zip.Member(m.name, m.method, m.crc ^ 1, m.csize, m.usize, m.header_offset)
    with pytest.raises(ValueError, match="CRC"):
        remote_zip.fetch_member("x", bad, tmp_path / "bad.bin")


# ------------------------------------------------------------------ device policy + model round trip (CPU)


@needs_torch
def test_cpu_only_device_policy():
    from margatlas.damage.model import resolve_device

    assert resolve_device("cpu") == "cpu"
    if not torch.cuda.is_available():
        with pytest.raises(RuntimeError, match="not available"):
            resolve_device("cuda")


@needs_torch
def test_detector_round_trip_untrained_weights(tmp_path):
    from margatlas.damage.model import TorchvisionDetector, build_model

    m = build_model(160, 256, pretrained=False)
    torch.save(m.state_dict(), tmp_path / "m.pt")
    det = TorchvisionDetector(tmp_path / "m.pt", 160, 256, device="cpu", num_threads=2)
    out = det.predict([np.zeros((120, 160, 3), np.uint8)])
    assert isinstance(out, list) and len(out) == 1
    assert all(d["label"] in ("D00", "D10", "D20", "D40") for d in out[0])


@needs_torch
@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None, reason="ffmpeg missing")
def test_detect_survey_writes_valid_visual_detections(tmp_path):
    """End-to-end on a SYNTHETIC package with an UNTRAINED tiny model (contract/plumbing test, not accuracy)."""
    import json

    from margatlas.contracts.records import validate_jsonl
    from margatlas.damage.model import build_model
    from margatlas.damage.registry import detect_survey
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate

    pkg = generate(tmp_path / "pkg", seed=5, duration_s=8, with_video=True, video_size=(320, 180), video_fps=10)
    ing = process_survey(pkg, tmp_path / "runs", ProcessParams(sample_interval_s=1.0))
    mdir = tmp_path / "models" / "rddfrcnn-test"
    mdir.mkdir(parents=True)
    torch.manual_seed(0)
    torch.save(build_model(160, 288, pretrained=False).state_dict(), mdir / "model.pt")
    card = {
        "model_id": "rddfrcnn-test",
        "backend": "torchvision_fasterrcnn_mobilenet_v3_large_fpn",
        "classes": ["D00", "D10", "D20", "D40"],
        "weights_sha256": "0" * 64,
        "input": {"min_size": 160, "max_size": 288},
        "thresholds": {c: 0.0 for c in ("D00", "D10", "D20", "D40")},
        "evaluations": {},
        "training": {"countries": ["India"]},
    }
    (mdir / "model_card.json").write_text(json.dumps(card))
    out = detect_survey(pkg, ing, mdir, tmp_path / "runs")
    s = json.loads((out / "detection_summary.json").read_text())
    assert s["frames"] >= 6 and s["device"] == "cpu"
    rep = validate_jsonl(out / "detections.jsonl")
    assert rep.valid, rep.issues
    for line in (out / "detections.jsonl").read_text().splitlines():
        d = json.loads(line)
        assert "MODEL_UNVALIDATED" in d["quality_flags"] and "SYNTHETIC_INPUT" in d["quality_flags"]
        assert d["evidence"][0]["kind"] == "video_frame" and d["evidence"][0]["path"] == "video/seg_000.mp4"
        assert d["provenance"]["model"]["validated_metrics_ref"] is None
    with pytest.raises(FileExistsError):
        detect_survey(pkg, ing, mdir, tmp_path / "runs")
    card["thresholds"] = None
    (mdir / "model_card.json").write_text(json.dumps(card))
    with pytest.raises(ValueError, match="thresholds"):
        detect_survey(pkg, ing, mdir, tmp_path / "runs2")


@needs_torch
def test_scale_crop_keeps_boxes_consistent():
    from margatlas.damage.model import TrainConfig, augment

    img = np.zeros((200, 300, 3), np.uint8)
    boxes = np.array([[0, 0, 20, 20], [120, 80, 180, 140], [290, 190, 300, 200]], np.float32)
    cfg = TrainConfig(hflip_p=0.0, photometric_p=0.0, scale_crop_p=1.0, motion_blur_p=1.0, noise_p=1.0)
    for seed in range(20):
        out, b, keep = augment(img, boxes, random.Random(seed), cfg)
        h, w = out.shape[:2]
        assert 0.7 * 200 - 1 <= h <= 200 and 0.7 * 300 - 1 <= w <= 300
        assert len(b) == int(keep.sum()) and keep.dtype == bool
        assert np.all(b[:, 0] >= 0) and np.all(b[:, 2] <= w) and np.all(b[:, 1] >= 0) and np.all(b[:, 3] <= h)
        assert np.all(b[:, 2] > b[:, 0]) and np.all(b[:, 3] > b[:, 1])
