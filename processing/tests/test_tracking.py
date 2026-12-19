"""M09 tests: association rules (two-stage, relative gating, cannot-link, duplicates, class switches), lifecycle
(exit, loss, re-identification, stationary camera), cross-track merge vs M10 candidates, summaries (class
consistency, confidence, best evidence), contracts, SYNTHETIC evaluation bounds and an end-to-end survey run."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pytest
from pydantic import ValidationError

from margatlas.contracts.common import derived_id
from margatlas.tracking.crosstrack import best_evidence, class_summary, confidence, cross_track
from margatlas.tracking.tracker import TDet, Tracker, TrackParams, View

RUN = "run_" + "0" * 26
NS = 1_000_000_000


class LineView(View):
    """Camera moving +y (north) at 10 m/s, 2 frames per s, heading north; pinhole with a flat-road pitch."""

    size = (1280, 720)

    def project(self, e, n, seq):
        x = n - 5.0 * seq  # forward distance
        y = -e  # left (east is right)
        if x <= 0.5:
            return (0.0, 721.0, x)
        u = 640 - 1000 * y / x
        v = 360 + 1000 * 1.2 / x
        return (u, v, x)


def det(i, seq, e, n, label="pothole", score=0.8, sig=0.3, pose_var=1.0, box=None):
    v = LineView().project(e, n, seq)
    if box is None:
        u, vv, x = v
        box = (u - 15, vv - 8, u + 15, vv + 8)
    cov = np.eye(2) * (sig**2 + pose_var)
    return TDet(f"d{i}", label, score, seq, seq * NS // 2, box, e, n, cov, pose_var, v[2], None, 1.0, (1280, 720))


def run(frames, params=TrackParams(), stationary=None):
    tr = Tracker(params, LineView())
    for s, ds in enumerate(frames):
        tr.step(s, s * NS // 2, ds, stationary=bool(stationary and stationary[s]))
    return tr, tr.finish()


def test_static_object_one_track_and_exits_view():
    frames = [[det(k, k, 1.0, 20.0)] for k in range(3)] + [[], [], []]
    tr, tracks = run(frames)
    assert len(tracks) == 1 and len(tracks[0].members) == 3 and tracks[0].end == "exited_view"
    assert [r["decision"] for r in tr.log] == ["new_track", "matched", "matched"]
    assert all(r["reason"] for r in tr.log)


def test_neighbouring_potholes_stay_apart_and_are_cannot_linked():
    frames = [[det(2 * k, k, 0.0, 20.0, sig=0.15), det(2 * k + 1, k, 0.8, 20.0, sig=0.15)] for k in range(3)]
    tr, tracks = run(frames)
    assert len(tracks) == 2 and all(len(t.members) == 3 for t in tracks)
    a, b = tracks
    assert b.tid in a.cannot and {m.e for m in a.members} != {m.e for m in b.members}
    kept, merges, cands = cross_track(tracks)
    assert len(kept) == 2 and not merges and not cands  # co-occurring tracks are never merge candidates


def test_absolute_gating_would_merge_neighbours_but_relative_does_not():
    # pothole A seen in frames 0-1, neighbour B (0.9 m away) only in frame 2 (A missed): different objects
    frames = [[det(0, 0, 0.0, 20.0, sig=0.1)], [det(1, 1, 0.0, 20.0, sig=0.1)], [det(2, 2, 0.9, 20.0, sig=0.1)]]
    _, rel = run(frames)
    _, ab = run(frames, TrackParams(relative_gating=False))
    assert len(rel) == 2
    assert len(ab) == 1  # absolute pose covariance (1 m GNSS) swallows the neighbour


def test_duplicate_boxes_attached_not_counted():
    d0 = det(0, 0, 1.0, 20.0)
    dup = det(1, 0, 1.0, 20.0, score=0.6, box=tuple(np.array(d0.box) + 1))
    tr, tracks = run([[d0, dup], [det(2, 1, 1.0, 20.0)]])
    assert len(tracks) == 1 and [m.det_id for m in tracks[0].dups] == ["d1"]
    assert any(r["decision"] == "duplicate_in_frame" and r["duplicate_of"] == "d0" for r in tr.log)


def test_low_score_second_stage_and_low_score_cannot_steal():
    frames = [[det(0, 0, 1.0, 20.0)], [det(1, 1, 1.0, 20.0, score=0.3)], [det(2, 2, 1.0, 20.0)]]
    tr, tracks = run(frames)
    assert len(tracks) == 1
    assert [r["decision"] for r in tr.log] == ["new_track", "matched_low_score", "matched"]
    tr2, t2 = run([[det(0, 0, 1.0, 20.0, score=0.3)]])
    assert tr2.log[0]["decision"] == "new_track_low_score"


def test_class_switch_within_cracks_but_not_across_groups():
    frames = [
        [det(0, 0, 1.0, 20.0, "longitudinal_crack")],
        [det(1, 1, 1.0, 20.0, "transverse_crack")],
        [det(2, 2, 1.0, 20.0, "pothole")],
    ]
    _, tracks = run(frames)
    groups = sorted(len(t.members) for t in tracks)
    assert groups == [1, 2]
    crack = next(t for t in tracks if len(t.members) == 2)
    label, dist, cons = class_summary(crack)
    assert (
        abs(sum(dist.values()) - 1) < 1e-9 and cons == 0.5 and set(dist) == {"longitudinal_crack", "transverse_crack"}
    )


def test_occlusion_reidentification_and_loss():
    frames = [[det(0, 0, 3.0, 40.0)], [det(1, 1, 3.0, 40.0)], [], [], [det(2, 4, 3.0, 40.0)]] + [[]] * 10
    tr, tracks = run(frames)
    # 2 misses while occluded + misses after re-identification until the object leaves the view
    assert len(tracks) == 1 and tracks[0].reids == 1 and tracks[0].misses >= 2 and tracks[0].end == "exited_view"
    assert any(r["decision"] == "reidentified" for r in tr.log)
    lost = [[det(0, 0, 3.0, 60.0)], [det(1, 1, 3.0, 60.0)]] + [[]] * 8
    _, t2 = run(lost)
    assert t2[0].end == "lost"  # in view but undetected for > max_lost_s


def test_stationary_camera_links_across_detector_gaps():
    box = (600.0, 500.0, 640.0, 520.0)

    def d(i, s):
        return TDet(f"s{i}", "pothole", 0.8, s, s * NS // 2, box)  # no pose: vehicle stopped

    frames = [[d(0, 0)], [], [], [d(1, 3)], [d(2, 4)]]
    _, moving = run(frames)
    _, still = run(frames, stationary=[False, True, True, True, True])
    assert len(moving) == 2 and len(still) == 1


def test_cross_track_certain_merge_vs_pending_candidate():
    # fragment of one object (gap 5 s, beyond max_lost_s) -> certain merge
    frames = [[det(0, 0, 1.0, 60.0)], [det(1, 1, 1.0, 60.0)]] + [[]] * 10 + [[det(2, 12, 1.05, 60.0)]]
    _, tracks = run(frames, TrackParams(max_lost_s=1.0))
    assert len(tracks) == 2
    kept, merges, cands = cross_track(tracks)
    assert len(kept) == 1 and len(merges) == 1 and kept[0].merged_fragments == 1
    # same, but another pothole 1.2 m away -> not isolated -> pending for M10, not merged
    frames2 = (
        [[det(0, 0, 1.0, 60.0), det(9, 0, 2.2, 60.0)], [det(1, 1, 1.0, 60.0)]] + [[]] * 10 + [[det(2, 12, 1.05, 60.0)]]
    )
    _, t2 = run(frames2, TrackParams(max_lost_s=1.0))
    kept2, merges2, cands2 = cross_track(t2)
    assert not merges2 and any(c["kind"] == "possible_fragment" for c in cands2)


def test_confidence_and_best_evidence():
    frames = [[det(0, 0, 1.0, 30.0, score=0.6)], [det(1, 1, 1.0, 30.0, score=0.9)], [det(2, 2, 1.0, 30.0, score=0.7)]]
    _, tracks = run(frames)
    c = confidence(tracks[0])
    assert c["max_score"] == 0.9 and 0 < c["aggregated_score"] <= c["max_score"] and c["frames"] == 3
    best, why = best_evidence(tracks[0])
    assert best in {"d1", "d2"} and "score" in why


def _prov():
    return {
        "data_status": "synthetic",
        "producer_module": "processing.tracking",
        "producer_version": "0",
        "created_utc": "2026-12-19T00:00:00Z",
    }


def test_tracking_contracts():
    from margatlas.contracts.tracking import CrossTrackCandidate, ObjectTrack

    d1, d2 = derived_id("det", RUN, 1), derived_id("det", RUN, 2)
    base = dict(
        object_track_id=derived_id("obs", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        category="defect",
        class_label="pothole",
        class_distribution={"pothole": 1.0},
        class_consistency=1.0,
        class_status="consistent",
        track_state="confirmed",
        lifecycle_end="exited_view",
        detection_ids=[d1, d2],
        frames_observed=2,
        missed_frames=0,
        reidentifications=0,
        longest_gap_s=0.5,
        merged_fragments=0,
        max_score=0.9,
        mean_score=0.8,
        aggregated_score=0.6,
        best_evidence_detection_id=d1,
        best_evidence_reason="x",
        position=None,
        position_unavailable_reason="no pose",
        spatial_verification="not_needed",
        provenance=_prov(),
        quality_flags=["SYNTHETIC_INPUT"],
        evidence=[
            {
                "evidence_id": derived_id("evd", RUN, 1),
                "kind": "record",
                "survey_id": derived_id("svy", RUN, 1),
                "record_id": d1,
            }
        ],
    )
    ObjectTrack(**base)
    for bad in (
        {"duplicate_detection_ids": [d1]},
        {"best_evidence_detection_id": derived_id("det", RUN, 3)},
        {"class_distribution": {"pothole": 0.5}},
        {"spatial_verification": "pending_m10"},
        {"frames_observed": 3},
        {"mean_score": 0.95},
    ):
        with pytest.raises(ValidationError):
            ObjectTrack(**(base | bad))
    cc = dict(
        cross_track_candidate_id=derived_id("xtc", RUN, 1),
        survey_id=derived_id("svy", RUN, 1),
        track_ids=[derived_id("obs", RUN, 1), derived_id("obs", RUN, 2)],
        kind="possible_fragment",
        distance_m=0.8,
        time_gap_s=4.0,
        classes=["pothole", "pothole"],
        reasons=["r"],
        provenance=_prov(),
    )
    CrossTrackCandidate(**cc)
    with pytest.raises(ValidationError):
        CrossTrackCandidate(**(cc | {"track_ids": [derived_id("obs", RUN, 1)] * 2}))
    with pytest.raises(ValidationError):
        CrossTrackCandidate(**(cc | {"distance_m": None}))


def test_simulation_bounds():
    from margatlas.tracking.simulate import TrackSimConfig
    from margatlas.tracking.simulate import run as sim_run

    r = sim_run(TrackSimConfig(seed=0))
    m, g, b = r["m09"], r["prototype_greedy"], r["image_iou_bytetrack_like"]
    assert m["continuity"] >= 0.9 and m["duplicate_rate"] <= 0.1
    assert m["incorrect_merges"] <= 2 and m["incorrect_merges"] <= g["incorrect_merges"]
    assert m["missed_by_tracker_rate"] <= 0.05 and m["false_tracks_confirmed"] == 0
    assert b["continuity"] < 0.5  # image-only association fails at 2 frames/s from a moving vehicle


# ------------------------------------------------------------------ end-to-end on a synthetic package


def test_pipeline_end_to_end(tmp_path):
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required")
    from margatlas.alignment.pipeline import align_survey
    from margatlas.calibration.projection import GroundProjector, MountState
    from margatlas.contracts.calibration import MountCalibration
    from margatlas.contracts.capture import CameraIntrinsics, DeviceCalibration
    from margatlas.contracts.derived import VisualDetection
    from margatlas.contracts.ingest import FrameQuality
    from margatlas.contracts.records import validate_jsonl
    from margatlas.contracts.tracking import ObjectTrack
    from margatlas.fusion.geoloc import PoseTrack
    from margatlas.ingest.pipeline import ProcessParams, process_survey
    from margatlas.package.synthetic import generate
    from margatlas.package.validate import sha256_file
    from margatlas.tracking.pipeline import track_survey

    pkg = generate(
        tmp_path / "pkg", seed=41, duration_s=40, cruise_mps=8, with_video=True, video_size=(640, 360), video_fps=10
    )
    runs = tmp_path / "runs"
    ing = process_survey(pkg, runs, ProcessParams(sample_interval_s=0.5, save_frames=False))
    ali = align_survey(pkg, runs, ingest_run=ing)
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    dc = DeviceCalibration(
        calibration_id=derived_id("cal", RUN, "dev"),
        device_manufacturer="SYNTHETIC",
        device_model="SIM",
        camera_id="back",
        intrinsics=CameraIntrinsics(
            width_px=640, height_px=360, fx_px=500, fy_px=500, cx_px=320, cy_px=180, source="nominal_fov"
        ),
        calibrated_utc=now,
    )
    mc = MountCalibration(
        calibration_id=derived_id("cal", RUN, "mount"),
        device_calibration_id=dc.calibration_id,
        display_rotation_deg=90,
        height_m=1.1,
        sigma_height_m=0.02,
        height_method="measured_tape",
        pitch_deg=-15.0,
        roll_deg=0.0,
        sigma_pitch_deg=0.3,
        sigma_roll_deg=0.3,
        orientation_method="imu_gravity_at_rest",
        scale_verified=False,
        grade="acceptable",
        grade_reasons=["synthetic"],
        calibrated_utc=now,
    )
    (tmp_path / "dev.json").write_text(dc.model_dump_json())
    (tmp_path / "mount.json").write_text(mc.model_dump_json())
    proj = GroundProjector(
        np.array([[500.0, 0, 320], [0, 500.0, 180], [0, 0, 1]]), np.zeros(5), MountState(1.1, -15.0, 0.0)
    )
    poses = PoseTrack.from_alignment_run(ali)
    man = json.loads((pkg / "manifest.json").read_text())
    seg_id = man["video_segments"][0]["segment_id"]
    fq = [
        FrameQuality.model_validate_json(x)
        for x in (ing / "video" / seg_id / "frame_quality.jsonl").read_text().splitlines()
    ]
    mid = next(q for q in fq if q.t_mono_ns and poses.at(q.t_mono_ns) and poses.at(q.t_mono_ns)["speed"] > 5)
    p0 = poses.at(mid.t_mono_ns)
    psi = np.radians(p0["heading_deg"])
    f0, l0 = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
    base = np.array([p0["e"], p0["n"]]) + 14 * f0
    targets = {"A": base + 0.4 * l0, "B": base - 0.6 * l0}  # two potholes 1.0 m apart
    det_run = runs / man["survey_id"] / "run_DET0000000000000000000000000"
    det_run.mkdir(parents=True)
    prov = dict(
        data_status="synthetic",
        producer_module="test",
        producer_version="0",
        algorithm="sim",
        model={"name": "sim", "version": "0", "license": "test"},
        run_id=RUN,
        created_utc=now,
    )
    rows = []
    for q in fq:
        ps = poses.at(q.t_mono_ns) if q.t_mono_ns else None
        if ps is None:
            continue
        h = np.radians(ps["heading_deg"])
        for name, tg in targets.items():
            d = tg - np.array([ps["e"], ps["n"]])
            x, y = float(d @ np.array([np.sin(h), np.cos(h)])), float(d @ np.array([-np.cos(h), np.sin(h)]))
            px = proj.to_pixel(x, y) if 3 < x < 18 else None
            if px is None or not (0 <= px[0] < 640 and 0 <= px[1] < 360):
                continue
            u, v = px
            for dup in (0,) if name == "B" else (0, 1):
                rows.append(
                    VisualDetection(
                        detection_id=derived_id("det", RUN, q.frame_index, name, dup),
                        survey_id=man["survey_id"],
                        segment_id=seg_id,
                        frame_index=q.frame_index,
                        t_mono_ns=q.t_mono_ns,
                        category="defect",
                        class_label="pothole",
                        bbox_px=(u - 6 + dup, v - 4 + dup, u + 6 + dup, v + 4 + dup),
                        score=0.8 - 0.1 * dup,
                        provenance=prov,
                        quality_flags=["SYNTHETIC_INPUT", "MODEL_UNVALIDATED"],
                        evidence=[
                            dict(
                                evidence_id=derived_id("evd", RUN, q.frame_index, name, dup),
                                kind="video_frame",
                                survey_id=man["survey_id"],
                                path="video/seg_000.mp4",
                                frame_index=q.frame_index,
                            )
                        ],
                    )
                )
    assert len(rows) >= 9
    (det_run / "detections.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in rows))
    (det_run / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run_DET0000000000000000000000000",
                "inputs": {"manifest.json": sha256_file(pkg / "manifest.json")},
            }
        )
    )
    before = sha256_file(det_run / "detections.jsonl")
    out = track_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs)
    assert sha256_file(det_run / "detections.jsonl") == before  # originals untouched
    assert validate_jsonl(out / "object_tracks.jsonl").valid
    tracks = [ObjectTrack.model_validate_json(x) for x in (out / "object_tracks.jsonl").read_text().splitlines()]
    conf = [t for t in tracks if t.track_state == "confirmed"]
    assert len(conf) == 2, [(t.track_state, len(t.detection_ids)) for t in tracks]  # neighbours not merged
    a = next(t for t in conf if t.duplicate_detection_ids)
    assert len(a.duplicate_detection_ids) >= 3 and "SCALE_UNVERIFIED" in a.quality_flags
    assert all(t.position is not None and t.best_evidence_detection_id in t.detection_ids for t in conf)
    log = (out / "association_log.csv").read_text().splitlines()
    assert len(log) - 1 >= len(rows)  # every detection has a logged decision
    ids1 = sorted(t.object_track_id for t in tracks)
    out2 = track_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs, force=True)
    ids2 = sorted(
        ObjectTrack.model_validate_json(x).object_track_id
        for x in (out2 / "object_tracks.jsonl").read_text().splitlines()
    )
    assert ids1 == ids2  # survey-level IDs are stable across re-runs
    with pytest.raises(FileExistsError):
        track_survey(pkg, ing, ali, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs)
    with pytest.raises(ValueError):
        track_survey(pkg, ing, ing, tmp_path / "dev.json", tmp_path / "mount.json", [det_run], runs, force=True)
