"""SYNTHETIC evaluation of M09 tracking with known ground truth (simulation only - not field accuracy).

A vehicle drives a 600 m straight + 90 deg arc at constant speed (optionally stopping, when the pose has no heading
and detections cannot be located); sampled frames every frame_dt. Static objects: roadside assets (upright),
potholes (including close NEIGHBOUR PAIRS 0.6-1.5 m apart) and cracks (class confusion among crack types).
Boxes come from the TRUE pose and object geometry; the detector misses objects, occlusion events hide objects for
2-6 frames, adds same-frame duplicate boxes, false positives and low-score detections. The tracker only sees the
NOISY pose (correlated GNSS error, heading error), like the pipeline.

Methods: M09 (relative gating), M09 with absolute gating, an image-IoU tracker in the style of ByteTrack without
camera-motion compensation, and the earlier greedy fusion prototype. Metrics: continuity (objects whose
detections form exactly one track), duplicate rate (extra tracks per object), incorrect merges (tracks mixing two
true objects; neighbour pairs merged), missed objects (detected but never in a track of >= 2 frames), duplicate
boxes flagged, pending cross-track candidates and their precision.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ..calibration.frames import r_vehicle_from_camera
from ..calibration.projection import GroundProjector, MountState, ProjectionLimits
from ..fusion.fuse import Det, associate
from ..fusion.geoloc import ground_pixel, locate
from ..fusion.simulate import _path
from .crosstrack import CrossParams, cross_track
from .tracker import TDet, Tracker, TrackParams, View

NS = 1_000_000_000
K = np.array([[1000.0, 0, 640], [0, 1000.0, 360], [0, 0, 1]])
W, H = 1280, 720


@dataclass(frozen=True)
class TrackSimConfig:
    speed_mps: float = 10.0
    frame_dt_s: float = 0.5
    gnss_sigma_m: float = 1.0
    heading_sigma_deg: float = 1.0
    pixel_sigma: float = 2.0
    p_detect: float = 0.8
    p_duplicate: float = 0.1
    p_class_confusion: float = 0.15
    low_score_fraction: float = 0.2
    fp_per_frame: float = 0.15
    n_assets: int = 30
    n_potholes: int = 30
    n_cracks: int = 20
    neighbour_pairs: int = 12
    occlusion_events: int = 25
    stop: tuple[float, float] | None = (25.0, 8.0)  # (start s, duration s) stationary
    mount: tuple = (1.2, -12.0, 0.0)
    seed: int = 0


class _SimView(View):
    def __init__(self, poses, proj):
        self.poses, self.proj, self.size = poses, proj, (W, H)

    def project(self, e, n, seq):
        p = self.poses[seq]
        if p is None:
            return None
        psi = np.radians(p["heading_deg"])
        d = np.array([e - p["e"], n - p["n"]])
        x = float(d @ np.array([np.sin(psi), np.cos(psi)]))
        y = float(d @ np.array([-np.cos(psi), np.sin(psi)]))
        if x <= 0.5:
            return (0.0, H + 1.0, x)
        px = self.proj.to_pixel(x, y)
        return None if px is None else (px[0], px[1], x)


def _objects(rng, cfg, path, state):
    L = path.length
    objs = []  # (label, xy, kind, size)
    for k in range(cfg.n_assets):
        s = rng.uniform(30, L - 30)
        p, psi = state(s)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        objs.append(
            (
                "signboard" if k % 2 else "streetlight",
                p + rng.choice([-1, 1]) * rng.uniform(3.5, 7.0) * lft,
                "upright",
                0.3,
            )
        )
    for _ in range(cfg.n_potholes):
        s = rng.uniform(30, L - 30)
        p, psi = state(s)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        objs.append(("pothole", p + rng.uniform(-1.8, 1.8) * lft, "flat", rng.uniform(0.3, 0.7)))
    pairs = []
    for _ in range(cfg.neighbour_pairs):
        s = rng.uniform(30, L - 30)
        p, psi = state(s)
        f, lft = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
        c = p + rng.uniform(-1.5, 1.5) * lft
        sep = rng.uniform(0.6, 1.5)
        ang = rng.uniform(0, np.pi)
        dv = sep / 2 * (np.cos(ang) * f + np.sin(ang) * lft)
        pairs.append((len(objs), len(objs) + 1))
        objs.append(("pothole", c - dv, "flat", 0.3))
        objs.append(("pothole", c + dv, "flat", 0.3))
    cracks = ["longitudinal_crack", "transverse_crack", "alligator_crack"]
    for k in range(cfg.n_cracks):
        s = rng.uniform(30, L - 30)
        p, psi = state(s)
        lft = np.array([-np.cos(psi), np.sin(psi)])
        objs.append((cracks[k % 3], p + rng.uniform(-1.8, 1.8) * lft, "flat", 0.8))
    return objs, pairs


def simulate_detections(cfg: TrackSimConfig):
    rng = np.random.default_rng(cfg.seed)
    path = _path()
    L = path.length
    h, pitch, roll = cfg.mount
    proj = GroundProjector(K, np.zeros(5), MountState(h, pitch, roll, sigma_pitch_deg=0.3, sigma_roll_deg=0.3))
    R = r_vehicle_from_camera(pitch, roll)
    coarse_proj = GroundProjector(
        K,
        np.zeros(5),
        MountState(h, pitch, roll, sigma_pitch_deg=0.3, sigma_roll_deg=0.3),
        ProjectionLimits(min_depression_deg=0.5, max_range_m=80.0, max_rel_uncertainty=1.0),
    )

    def px3(x, y, z):
        Xc = R.T @ (np.array([x, y, z]) - np.array([0.0, 0.0, h]))
        if Xc[2] <= 0.1:
            return None
        q = K @ Xc
        return q[0] / q[2], q[1] / q[2]

    def state(s):
        p = np.array(path.interpolate(s).coords[0])
        q = np.array(path.interpolate(min(L, s + 1)).coords[0]) - np.array(path.interpolate(max(0, s - 1)).coords[0])
        return p, np.arctan2(q[0], q[1])

    objs, pairs = _objects(rng, cfg, path, state)
    # time -> arc length with an optional stop
    total = L / cfg.speed_mps + (cfg.stop[1] if cfg.stop else 0.0)
    times = np.arange(0, total, cfg.frame_dt_s)

    def s_of(t):
        if cfg.stop and t > cfg.stop[0]:
            t = max(cfg.stop[0], t - cfg.stop[1])
        return min(L, t * cfg.speed_mps)

    stopped = [bool(cfg.stop and cfg.stop[0] < t <= cfg.stop[0] + cfg.stop[1]) for t in times]
    occl = {}
    for _ in range(cfg.occlusion_events):
        oi = int(rng.integers(len(objs)))
        f0 = int(rng.integers(len(times)))
        for f in range(f0, f0 + int(rng.integers(2, 7))):
            occl.setdefault(f, set()).add(oi)
    phi = np.exp(-cfg.frame_dt_s / 30.0)
    gm = rng.normal(0, cfg.gnss_sigma_m, 2)
    hb = rng.normal(0, cfg.heading_sigma_deg)
    poses, frames = [], []
    truth: dict[str, tuple[int, bool]] = {}
    in_view_objs: set[int] = set()
    seq_dets: list[list[TDet]] = []
    for fi, t in enumerate(times):
        p, psi = state(s_of(t))
        gm = phi * gm + rng.normal(0, cfg.gnss_sigma_m * np.sqrt(1 - phi**2), 2)
        hb = phi * hb + rng.normal(0, cfg.heading_sigma_deg * np.sqrt(1 - phi**2))
        f, lft = np.array([np.sin(psi), np.cos(psi)]), np.array([-np.cos(psi), np.sin(psi)])
        pose = None
        if not stopped[fi]:
            pose = {
                "e": p[0] + gm[0],
                "n": p[1] + gm[1],
                "heading_deg": float((np.degrees(psi) + hb) % 360),
                "sigma_heading_deg": cfg.heading_sigma_deg,
                "sigma_pos": cfg.gnss_sigma_m,
                "speed": cfg.speed_mps,
            }
        poses.append(pose)
        cand = []
        for oi, (lab, q, kind, size) in enumerate(objs):
            d = q - p
            x, y = float(d @ f), float(d @ lft)
            if x < 3 or np.hypot(x, y) > 25:
                continue
            if kind == "upright":
                b0, b1 = px3(x, y - size / 2, 0.0), px3(x, y + size / 2, 2.2)
                if b0 is None or b1 is None:
                    continue
                us, vs = [b0[0], b1[0]], [b0[1], b1[1]]
            else:
                ext = {"longitudinal_crack": (0.8, 0.08), "transverse_crack": (0.08, 0.8)}.get(
                    lab, (size / 2, size / 2)
                )
                pts = [px3(x + sx * ext[0], y + sy * ext[1], 0.0) for sx in (-1, 1) for sy in (-1, 1)]
                if any(pt is None for pt in pts):
                    continue
                us, vs = [pt[0] for pt in pts], [pt[1] for pt in pts]
            box = (min(us), min(vs), max(us), max(vs))
            if box[2] < 0 or box[0] >= W or box[3] < 0 or box[1] >= H:
                continue
            box = (max(0.0, box[0]), max(0.0, box[1]), min(W - 1.0, box[2]), min(H - 1.0, box[3]))
            if box[2] - box[0] < 4 or box[3] - box[1] < 3:
                continue
            in_view_objs.add(oi)
            if oi in occl.get(fi, set()) or rng.random() > cfg.p_detect:
                continue
            jit = rng.normal(0, cfg.pixel_sigma, 4)
            box = tuple(float(v) for v in np.array(box) + jit)
            label = lab
            if lab.endswith("crack") and rng.random() < cfg.p_class_confusion:
                label = rng.choice(
                    [c for c in ("longitudinal_crack", "transverse_crack", "alligator_crack") if c != lab]
                )
            score = float(rng.uniform(0.2, 0.5) if rng.random() < cfg.low_score_fraction else rng.uniform(0.5, 0.95))
            cand.append((label, box, score, oi, False))
            if rng.random() < cfg.p_duplicate:
                db = tuple(float(v) for v in np.array(box) + rng.normal(0, 2.0, 4))
                cand.append((label, db, score * 0.8, oi, True))
        for _ in range(rng.poisson(cfg.fp_per_frame)):
            u, v = rng.uniform(0, W - 40), rng.uniform(H * 0.55, H - 30)
            cand.append(
                (
                    str(rng.choice(["pothole", "signboard", "alligator_crack"])),
                    (u, v, u + 30, v + 25),
                    float(rng.uniform(0.2, 0.7)),
                    -1,
                    False,
                )
            )
        dets = []
        for k, (lab, box, score, oi, dup) in enumerate(cand):
            did = f"d{fi:05d}_{k}"
            gp = proj.project(*ground_pixel(lab, box))
            wp = locate(pose, gp, 0)
            cw = locate(pose, coarse_proj.project(*ground_pixel(lab, box)), 0) if wp.e is None else None
            dets.append(
                TDet(
                    did,
                    lab,
                    score,
                    fi,
                    int(t * NS),
                    box,
                    wp.e,
                    wp.n,
                    wp.cov,
                    cfg.gnss_sigma_m**2 if wp.e is not None else None,
                    gp.x_m if wp.e is not None else None,
                    wp.reason,
                    1.0,
                    (W, H),
                    cw.e if cw is not None else None,
                    cw.n if cw is not None else None,
                    cw.cov if cw is not None else None,
                )
            )
            if wp.e is None and cw is not None and cw.e is not None:
                dets[-1].pose_var = cfg.gnss_sigma_m**2
            truth[did] = (oi, dup)
        seq_dets.append(dets)
        frames.append(int(t * NS))
    return {
        "objs": objs,
        "pairs": pairs,
        "poses": poses,
        "frames": frames,
        "dets": seq_dets,
        "truth": truth,
        "in_view": in_view_objs,
        "view": _SimView(poses, proj),
        "stationary": stopped,
    }


def _score(groups: list[list[str]], frames_of: dict[str, int], sim, dup_flagged: set[str] | None, cands=None) -> dict:
    truth = sim["truth"]
    owners, mixed, neighbour_merges = [], 0, 0
    pairset = {tuple(sorted(p)) for p in sim["pairs"]}
    obj_tracks: dict[int, list[int]] = {}
    confirmed_owner: set[int] = set()
    false_tracks = 0
    for gi, g in enumerate(groups):
        true = [truth[d][0] for d in g if not truth[d][1]]
        objs = [o for o in true if o >= 0]
        if not objs:
            owners.append(-1)
            false_tracks += len({frames_of[d] for d in g}) >= 2
            continue
        vals, cnts = np.unique(objs, return_counts=True)
        owner = int(vals[np.argmax(cnts)])
        owners.append(owner)
        distinct = set(objs)
        if len(distinct) > 1:
            mixed += 1
            neighbour_merges += sum(1 for a in distinct for b in distinct if a < b and (a, b) in pairset)
        for o in distinct:
            obj_tracks.setdefault(o, []).append(gi)
        if len({frames_of[d] for d in g}) >= 2:
            confirmed_owner.add(owner)
    detected = {truth[d][0] for d in truth if truth[d][0] >= 0 and not truth[d][1]}
    det_frames: dict[int, set[int]] = {}
    for d, (o, dp) in truth.items():
        if o >= 0 and not dp:
            det_frames.setdefault(o, set()).add(frames_of[d])
    multi = {o for o, fs in det_frames.items() if len(fs) >= 2}
    n_true_tracks = sum(1 for o in owners if o >= 0)
    frag = [len(obj_tracks.get(o, [])) for o in detected]
    extra = sum(max(0, sum(1 for ow in owners if ow == o) - 1) for o in detected)
    dup_true = {d for d, (o, dp) in truth.items() if dp}
    out = {
        "objects_in_view": len(sim["in_view"]),
        "objects_detected": len(detected),
        "detector_missed_objects": len(sim["in_view"] - detected),
        "tracks": len(groups),
        "continuity": round(float(np.mean([f == 1 for f in frag])), 4),
        "mean_tracks_per_object": round(float(np.mean(frag)), 4),
        "duplicate_rate": round(extra / max(1, len(detected)), 4),
        "incorrect_merge_rate": round(mixed / max(1, n_true_tracks), 4),
        "incorrect_merges": mixed,
        "neighbour_pairs": len(pairset),
        "neighbour_pairs_merged": neighbour_merges,
        "single_view_objects": len(detected - multi),
        "missed_by_tracker": len(multi - confirmed_owner),
        "missed_by_tracker_rate": round(len(multi - confirmed_owner) / max(1, len(multi)), 4),
        "false_tracks_confirmed": int(false_tracks),
    }
    if dup_flagged is not None:
        out["duplicate_boxes_flagged"] = round(len(dup_flagged & dup_true) / max(1, len(dup_true)), 4)
        out["non_duplicates_flagged_as_duplicate"] = len(dup_flagged - dup_true)
    if cands is not None:
        tr_owner = cands["owner"]
        same = [tr_owner[a] == tr_owner[b] and tr_owner[a] >= 0 for a, b in cands["pairs"]]
        out["pending_candidates"] = len(same)
        out["pending_candidate_precision"] = round(float(np.mean(same)), 4) if same else None
    return out


def run_method(sim, method: str) -> dict:
    frames_of = {d.det_id: d.seq for ds in sim["dets"] for d in ds}
    if method == "single_frame":  # ablation baseline: no tracking, every detection is its own object
        return _score([[d.det_id] for ds in sim["dets"] for d in ds], frames_of, sim, None)
    if method == "prototype_greedy":
        dets = [
            Det(d.det_id, d.label, d.t_ns, d.score, d.e, d.n, d.cov, d.pose_var, ("s", d.seq))
            for ds in sim["dets"]
            for d in ds
        ]
        groups = [[m.det_id for m in c.members] for c in associate(dets)]
        return _score(groups, frames_of, sim, None)
    tp = {
        "m09": TrackParams(),
        "m09_absolute_gating": TrackParams(relative_gating=False),
        "image_iou_bytetrack_like": TrackParams(use_spatial=False, use_pose_prediction=False),
    }[method]
    view = None if method == "image_iou_bytetrack_like" else sim["view"]
    tr = Tracker(tp, view)
    for seq, ds in enumerate(sim["dets"]):
        st = sim["stationary"][seq] if method != "image_iou_bytetrack_like" else False
        tr.step(seq, sim["frames"][seq], [replace(d) for d in ds], stationary=st)
    tracks = tr.finish()
    cands = None
    if method != "image_iou_bytetrack_like":
        tracks, merges, cl = cross_track(tracks, tp, CrossParams())
        truth = sim["truth"]
        owner = {}
        for t in tracks:
            objs = [truth[m.det_id][0] for m in t.members if truth[m.det_id][0] >= 0]
            owner[t.tid] = int(np.bincount(objs).argmax()) if objs else -1
        cands = {"owner": owner, "pairs": [(c["a"], c["b"]) for c in cl]}
    groups = [[m.det_id for m in t.members] for t in tracks]
    flagged = {d.det_id for t in tracks for d in t.dups}
    return _score(groups, frames_of, sim, flagged, cands)


METHODS = ("m09", "m09_absolute_gating", "image_iou_bytetrack_like", "prototype_greedy", "single_frame")


def run(cfg: TrackSimConfig) -> dict:
    sim = simulate_detections(cfg)
    return {m: run_method(sim, m) for m in METHODS}
