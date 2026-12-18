"""M07 tests: asset contract rules, taxonomy, labelling export/import/validation, route-aware splits,
independence gate, and survey observation (plumbing with an untrained model, not accuracy)."""

import json
import shutil

import pytest
from pydantic import ValidationError

from margatlas.assets import labelling as L
from margatlas.assets.pipeline import IndependenceError, check_independence, observe_survey
from margatlas.assets.taxonomy import BY_KEY, KEYS, support_levels
from margatlas.contracts.common import derived_id
from margatlas.contracts.derived import AssetClass, AssetObservation
from margatlas.contracts.records import validate_jsonl
from margatlas.damage.dataset import ImageRecord

RUN = "run_5YNTHET1C00000000000000000"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg missing")
HAS_TORCH = __import__("importlib.util").util.find_spec("torch") is not None


def _obs(**kw):
    base = dict(
        asset_observation_id=derived_id("ast", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        asset_class="signboard",
        position=None,
        position_unavailable_reason="not geolocated",
        geolocation_method="none",
        detection_ids=[derived_id("det", RUN, 1)],
        classification_status="unsupported",
        confidence=0.7,
        provenance=dict(
            data_status="synthetic",
            producer_module="t",
            producer_version="0",
            algorithm="a",
            run_id=RUN,
            created_utc="2026-01-01T00:00:00Z",
        ),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[
            dict(
                evidence_id=derived_id("evd", RUN, 1),
                kind="record",
                survey_id=derived_id("svy", RUN, 1),
                record_id=derived_id("det", RUN, 1),
            )
        ],
    )
    return {**base, **kw}


# ------------------------------------------------------------------ contract + taxonomy


def test_streetlight_operation_never_inferred():
    with pytest.raises(ValidationError, match="not_assessed"):
        AssetObservation.model_validate(_obs(asset_class="streetlight"))
    AssetObservation.model_validate(_obs(asset_class="streetlight", operational_status="not_assessed"))
    with pytest.raises(ValidationError, match="streetlights only"):
        AssetObservation.model_validate(_obs(operational_status="not_assessed"))


def test_confirmed_requires_engineer_review():
    with pytest.raises(ValidationError, match="confirmed"):
        AssetObservation.model_validate(_obs(classification_status="confirmed"))
    with pytest.raises(ValidationError, match="confirmed"):
        AssetObservation.model_validate(
            _obs(
                review_status="confirmed",
                classification_status="uncertain",
                provenance=_obs()["provenance"] | {"review_event_ids": [derived_id("rev", RUN, 1)]},
            )
        )


def test_bbox_mask_and_frame_fields_validated():
    with pytest.raises(ValidationError, match="bbox"):
        AssetObservation.model_validate(_obs(bbox_px=(10, 10, 5, 20)))
    with pytest.raises(ValidationError):
        AssetObservation.model_validate(_obs(mask_polygon_px=[(0, 0), (1, 1)]))
    with pytest.raises(ValidationError, match="segment_id"):
        AssetObservation.model_validate(_obs(frame_index=3))
    AssetObservation.model_validate(_obs(mask_polygon_px=[(0, 0), (10, 0), (5, 8)], bbox_px=(0, 0, 10, 8)))


def test_taxonomy_covers_all_asset_classes_and_support_levels():
    assert {BY_KEY[k].asset_class for k in KEYS} == set(AssetClass) - {AssetClass.other}
    assert all(v["level"] == "unsupported" for v in support_levels([]).values())
    lv = support_levels(
        [{"model_id": "m", "classes": ["streetlight", "signboard"], "validated_classes": ["signboard"]}]
    )
    assert (
        lv["signboard"]["level"] == "validated"
        and lv["streetlight"]["level"] == "unvalidated"
        and lv["culvert"]["level"] == "unsupported"
    )


# ------------------------------------------------------------------ labelling


@pytest.fixture(scope="module")
def survey(tmp_path_factory):
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate

    root = tmp_path_factory.mktemp("m07")
    pkg = generate(root / "pkg", seed=13, duration_s=8, with_video=True, video_size=(320, 180), video_fps=10)
    ing = process_survey(pkg, root / "runs", ProcessParams(sample_interval_s=1.0))
    return root, pkg, ing


def _cvat(task, shapes_for, width=320, height=180):
    man = json.loads((task / "manifest.json").read_text())
    imgs = []
    for i, f in enumerate(man["frames"]):
        sh = "".join(shapes_for(i))
        imgs.append(f'<image id="{i}" name="{f["file"]}" width="{width}" height="{height}">{sh}</image>')
    x = task / "annotations.xml"
    x.write_text(f'<?xml version="1.0"?><annotations><version>1.1</version>{"".join(imgs)}</annotations>')
    return x


@needs_ffmpeg
def test_export_task_files(survey, tmp_path):
    root, pkg, ing = survey
    t = L.export_task(pkg, ing, tmp_path / "lab", "R001")
    man = json.loads((t / "manifest.json").read_text())
    assert len(man["frames"]) >= 6 and man["route"] == "R001" and "unredacted" in man["privacy"]
    labels = json.loads((t / "labels.json").read_text())
    assert [x["name"] for x in labels] == list(KEYS)
    assert "streetlight" in (t / "GUIDELINES.md").read_text()
    with pytest.raises(FileExistsError):
        L.export_task(pkg, ing, tmp_path / "lab", "R001")
    with pytest.raises(ValueError, match="route"):
        L.export_task(pkg, ing, tmp_path / "lab2", "bad/route")


@needs_ffmpeg
def test_import_valid_and_invalid(survey, tmp_path):
    root, pkg, ing = survey
    t = L.export_task(pkg, ing, tmp_path / "lab", "R002")
    ok = _cvat(
        t,
        lambda i: (
            [
                '<box label="signboard" occluded="0" xtl="10" ytl="10" xbr="40" ybr="50"><attribute name="facing">front</attribute></box>',
                '<polygon label="footpath" occluded="0" points="0,170;100,150;120,180"/>',
            ]
            if i % 2 == 0
            else []
        ),
    )
    rep = L.import_task(t, ok, tmp_path / "ds", mode="from_scratch", labeller="LAB-01")
    assert rep["status"] == "imported" and rep["instances"]["signboard"] >= 3 and rep["instances"]["footpath"] >= 3
    recs = [
        ImageRecord.from_json(x)
        for x in (tmp_path / "ds" / "tasks" / rep["task_id"] / "records.jsonl").read_text().splitlines()
    ]
    poly = next(b for r in recs for b in r.boxes if b["label"] == "footpath")
    assert len(poly["polygon"]) == 3 and poly["y1"] == 180
    assert all(r.route == "R002" and r.labelling_mode == "from_scratch" for r in recs)
    bad = _cvat(
        t,
        lambda i: [
            '<box label="waterlogging" occluded="0" xtl="1" ytl="1" xbr="20" ybr="20"/>',
            '<polyline label="guardrail" points="0,0;10,10"/>',
        ],
    )
    rep2 = L.import_task(t, bad, tmp_path / "ds2", mode="from_scratch", labeller="LAB-01")
    assert rep2["status"] == "rejected"
    assert any("not in the taxonomy" in e for e in rep2["errors"]) and any(
        "unsupported shape" in e for e in rep2["errors"]
    )
    wrong = _cvat(t, lambda i: [], width=640, height=360)
    assert any(
        "annotation size" in e
        for e in L.import_task(t, wrong, tmp_path / "ds3", mode="from_scratch", labeller="X")["errors"]
    )
    (t / "images" / json.loads((t / "manifest.json").read_text())["frames"][0]["file"]).write_bytes(b"tampered")
    assert any(
        "SHA-256" in e for e in L.import_task(t, ok, tmp_path / "ds4", mode="from_scratch", labeller="X")["errors"]
    )
    with pytest.raises(ValueError, match="mode"):
        L.import_task(t, ok, tmp_path / "ds5", mode="auto", labeller="X")


@needs_ffmpeg
def test_route_grouping_repeated_survey_and_independence_gate(survey, tmp_path):
    root, pkg, ing = survey
    ds = tmp_path / "ds"
    shapes = lambda i: ['<box label="milestone" occluded="0" xtl="30" ytl="40" xbr="60" ybr="90"/>']  # noqa: E731
    t1 = L.export_task(pkg, ing, tmp_path / "lab", "R010")
    L.import_task(t1, _cvat(t1, shapes), ds, mode="from_scratch", labeller="A")
    # the same frames exported again under another route id = a repeated survey of the same road
    t2 = L.export_task(pkg, ing, tmp_path / "labB", "R011")
    L.import_task(t2, _cvat(t2, shapes), ds, mode="model_assisted", labeller="B")
    idx = L.build_index(ds, log=lambda *a: None)
    recs = [ImageRecord.from_json(x) for x in idx.read_text().splitlines()]
    assert len({r.group for r in recs}) == 1  # identical frames across routes linked -> one group, one split
    s = json.loads((ds / "index_summary.json").read_text())
    assert s["routes_shared_across_splits"] == [] and all(
        v["cross_split_linked"] == 0 for v in s["leakage_audit"].values()
    )
    # force a test split containing model-assisted labels -> gate refuses
    for r in recs:
        r.split = "test"
    recs[0].split = "train"
    idx.write_text("".join(r.to_json() + "\n" for r in recs))
    with pytest.raises(IndependenceError, match="model-assisted|routes also used"):
        check_independence(idx)


@needs_ffmpeg
@pytest.mark.skipif(not HAS_TORCH, reason="vision extra not installed")
def test_observe_survey_writes_valid_records_and_coverage(survey, tmp_path):
    import torch

    from margatlas.damage.model import build_model

    root, pkg, ing = survey
    m = tmp_path / "models" / "assetfrcnn-test"
    m.mkdir(parents=True)
    torch.manual_seed(1)
    torch.save(build_model(160, 288, pretrained=False, num_classes=len(KEYS)).state_dict(), m / "model.pt")
    (m / "model_card.json").write_text(
        json.dumps(
            {
                "model_id": "assetfrcnn-test",
                "kind": "asset_detector",
                "backend": "torchvision_fasterrcnn_mobilenet_v3_large_fpn",
                "classes": list(KEYS),
                "weights_sha256": "0" * 64,
                "input": {"min_size": 160, "max_size": 288},
                "thresholds": {k: 0.0 for k in KEYS},
                "validated_classes": [],
                "evaluations": {},
            }
        )
    )
    out = observe_survey(pkg, ing, m, tmp_path / "runs")
    cov = json.loads((out / "asset_coverage.json").read_text())
    assert cov["frames_analysed"] >= 6
    assert all(
        c["support_level"] == "unvalidated" for c in cov["categories"].values()
    )  # predicted, not independently validated
    assert any(
        "does NOT mean the asset is absent" in c["interpretation"] or c["observations"]
        for c in cov["categories"].values()
    )
    assert validate_jsonl(out / "visual_detections.jsonl").valid
    rows = [
        AssetObservation.model_validate_json(x) for x in (out / "asset_observations.jsonl").read_text().splitlines()
    ]
    for r in rows:
        assert r.classification_status == "unsupported" and r.position is None and r.frame_index is not None
        assert (r.operational_status == "not_assessed") == (r.asset_class is AssetClass.streetlight)
        assert "MODEL_UNVALIDATED" in [f.value for f in r.quality_flags]
