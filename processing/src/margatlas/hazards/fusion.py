"""M12 multimodal evidence fusion core (I/O-free).

Evidence:
* camera objects (M09 tracks located by M10): class, detection score (multi-frame aggregated score), frames,
  chainage + sigma along the travelled path, signed lateral offset + sigma, first/last time seen;
* IMU events (M11): candidate type, rule score, peak time, chainage + sigma, speed, mount quality;
* geometry (M08): narrow sections and the carriageway width along chainage (context).

Association (1-D chainage + time):
* passage time t_pass: when the vehicle's chainage reaches the object's chainage (the front wheel), from the
  M04 chainage(t) profile; passage delay = t_pass - first camera view; sigma_t = sigma_chainage / speed;
* an IMU event is compatible if |Delta chainage| <= 3 sqrt(s_cam^2 + s_imu^2) and |t_peak - t_pass| <=
  max(1 s, 3 sigma_t + wheelbase / speed);
* expected traversal probability P_hit: a wheel (track +-0.75 m, contact 0.2 m) crosses the object (half-width
  0.3 m) given the lateral offset ~ N(offset, sigma). The vehicle may AVOID a defect: then no vibration is expected.

Confidence = sigmoid(prior log-odds + sum of quality-weighted log likelihood ratios), reported per component:
* camera LR = 1 + 8 x aggregated score (>= 2 frames) or 1 + 3 x score (single view); weight 1.0 for a confirmed
  track, 0.8 if the model is unvalidated / frames degraded (multiplicative);
* IMU matched LR: pothole-like / speed-breaker-like 1 + 4 x score, rough segment 1 + 3 x score, unclassified shock 2; weight from mount quality
  (good 1, acceptable 0.7, poor 0.3, unknown 0.5);
* IMU NOT matched: LR = 1 - 0.5 x P_hit x w_mount (floor 0.5; a poor mount's silence says little), applied ONLY if the motion data cover the passage,
  the vehicle was moving >= 3 m/s and P_hit >= 0.5; otherwise LR = 1 (uninformative). Absence of vibration can
  lower confidence mildly but never removes a visual hazard;
* conflicts (camera pothole/crack vs IMU speed-breaker-like at the same place) are kept as conflicting evidence:
  both hypotheses are reported, the IMU LR is not applied to the camera class.
Unmatched IMU events become IMU-only hazards (vehicle position: lateral position unknown).
Detection confidence and positional uncertainty are separate outputs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.stats import norm

DEFECT_CLASSES = {"pothole", "longitudinal_crack", "transverse_crack", "alligator_crack"}
MOUNT_W = {"good": 1.0, "acceptable": 0.7, "poor": 0.3, "unknown": 0.5}


@dataclass(frozen=True)
class FusionParams:
    prior: float = 0.3
    half_track_m: float = 0.75
    wheel_contact_m: float = 0.2
    object_half_width_m: float = 0.3
    wheelbase_m: float = 2.5
    min_speed_absence_mps: float = 3.0
    min_phit_absence: float = 0.5
    absence_strength: float = 0.5
    absence_floor: float = 0.5
    report_threshold: float = 0.5
    use_camera: bool = True
    use_imu: bool = True
    adaptive_weights: bool = True
    traversal_model: bool = True
    absence_lr_override: float | None = None  # ablation: fixed LR for absence (e.g. 0.1 = "absence invalidates")


@dataclass
class CamObj:
    id: str
    cls: str
    score: float
    frames: int
    chainage: float | None
    chainage_sigma: float
    lateral: float | None
    lateral_sigma: float
    t_first: int | None
    quality: float = 1.0  # multiplicative camera weight factor (validated model, frame quality)
    pos_sigma: float | None = None
    radius_95: float | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class ImuEvt:
    id: str
    type: str
    score: float
    t_peak: int
    chainage: float | None
    chainage_sigma: float
    speed: float | None
    mount: str
    extra: dict = field(default_factory=dict)


@dataclass
class Passage:
    """Vehicle chainage(t) (monotone pieces) from M04; motion coverage [t0, t1]."""

    t: np.ndarray  # ns
    ch: np.ndarray  # m
    speed: np.ndarray  # m/s
    motion_cover: tuple[int, int] | None = None
    motion_mount: str = "unknown"  # M11 mount quality of the survey (weights the absence of vibration)

    def time_at(self, chainage: float, after_ns: int | None = None) -> tuple[int | None, float | None]:
        ok = ~np.isnan(self.ch)
        t, c, v = self.t[ok], self.ch[ok], self.speed[ok]
        if after_ns is not None:
            m = t >= after_ns
            t, c, v = t[m], c[m], v[m]
        idx = np.where((c[:-1] <= chainage) & (c[1:] > chainage))[0]
        if not len(idx):
            return None, None
        i = idx[0]
        w = (chainage - c[i]) / max(c[i + 1] - c[i], 1e-9)
        return int(t[i] + w * (t[i + 1] - t[i])), float(v[i] + w * (v[i + 1] - v[i]))


def p_hit(lateral: float | None, sigma: float, p: FusionParams) -> float | None:
    """Probability that a wheel crosses the object (signed lateral offset of the object from the vehicle path)."""
    if lateral is None:
        return None
    half = p.wheel_contact_m / 2 + p.object_half_width_m
    s = max(sigma, 0.05)
    tot = 0.0
    for wheel in (-p.half_track_m, p.half_track_m):
        tot += norm.cdf((wheel + half - lateral) / s) - norm.cdf((wheel - half - lateral) / s)
    return float(min(1.0, tot))


def _logit(x):
    x = min(max(x, 1e-6), 1 - 1e-6)
    return math.log(x / (1 - x))


def _sig(x):
    return 1 / (1 + math.exp(-x))


def cam_lr(c: CamObj) -> float:
    return 1 + (8 if c.frames >= 2 else 3) * c.score


def imu_lr(e: ImuEvt) -> float:
    return {
        "pothole_like_impact": 1 + 4 * e.score,
        "isolated_shock_unclassified": 2.0,
        "rough_surface_segment": 1 + 3 * e.score,
        "speed_breaker_like": 1 + 4 * e.score,
    }[e.type]


def fuse(
    cams: list[CamObj], imus: list[ImuEvt], passage: Passage | None, p: FusionParams = FusionParams()
) -> list[dict]:
    hazards = []
    used_imu: set[str] = set()
    conflict_of: dict[str, str] = {}
    L0 = _logit(p.prior)
    imus = imus if p.use_imu else []
    cams = cams if p.use_camera else []
    for c in cams:
        comps = {"prior": round(L0, 4)}
        expl = [f"prior {p.prior} (log-odds {L0:.2f})"]
        wc = c.quality if p.adaptive_weights else 1.0
        lc = math.log(cam_lr(c)) * wc
        comps["camera"] = round(lc, 4)
        expl.append(
            f"camera {c.cls}: aggregated score {c.score:.2f} over {c.frames} frame(s), LR {cam_lr(c):.2f}, weight {wc:.2f}"
        )
        t_pass = v_pass = delay = None
        ph = p_hit(c.lateral, c.lateral_sigma, p) if p.traversal_model else 1.0
        if passage is not None and c.chainage is not None:
            t_pass, v_pass = passage.time_at(c.chainage, after_ns=c.t_first)
            if t_pass is not None and c.t_first is not None:
                delay = (t_pass - c.t_first) / 1e9
        match = None
        if imus and c.chainage is not None:
            best = None
            for e in imus:
                if e.chainage is None or e.id in used_imu:
                    continue
                s = math.sqrt(c.chainage_sigma**2 + e.chainage_sigma**2)
                dz = abs(e.chainage - c.chainage) / max(s, 1e-3)
                if e.type == "rough_surface_segment":
                    lo, hi = e.extra.get("chainage_start", e.chainage), e.extra.get("chainage_end", e.chainage)
                    inside = lo - 3 * s <= c.chainage <= hi + 3 * s
                    if not inside:
                        continue
                    dz = 0.5
                elif dz > 3:
                    continue
                if t_pass is not None and v_pass and e.type != "rough_surface_segment":
                    st = c.chainage_sigma / max(v_pass, 0.5)
                    if abs(e.t_peak - t_pass) / 1e9 > max(1.0, 3 * st + p.wheelbase_m / max(v_pass, 0.5)):
                        continue
                if best is None or dz < best[0]:
                    best = (dz, e)
            if best:
                match = best[1]
        modal_used = ["camera"]
        status = "camera_only"
        conflicts = []
        if match is not None:
            wi = MOUNT_W.get(match.mount, 0.5) if p.adaptive_weights else 1.0
            if match.type == "speed_breaker_like" and c.cls in DEFECT_CLASSES:
                conflicts.append(f"camera {c.cls} vs IMU speed-breaker-like event {match.id} at the same chainage")
                status = "conflicting"
                comps["imu"] = 0.0
                conflict_of[match.id] = c.id
                expl.append(
                    "IMU response looks like a speed breaker: conflicting with the camera class; IMU not counted for the defect; the speed-breaker hypothesis is reported separately"
                )
            else:
                if match.type != "rough_surface_segment":  # a rough stretch supports the object AND stays a hazard
                    used_imu.add(match.id)
                li = math.log(imu_lr(match)) * wi
                comps["imu"] = round(li, 4)
                status = "multimodal_agreement"
                expl.append(
                    f"IMU {match.type} (score {match.score:.2f}, mount {match.mount}, weight {wi:.2f}) at chainage {match.chainage:.1f} m, LR {imu_lr(match):.2f}"
                )
            modal_used.append("imu")
        elif p.use_imu and (imus or (passage is not None and passage.motion_cover is not None)):
            covered = (
                passage is not None
                and passage.motion_cover is not None
                and t_pass is not None
                and passage.motion_cover[0] <= t_pass <= passage.motion_cover[1]
            )
            if p.absence_lr_override is not None and covered:
                comps["imu_absence"] = round(math.log(p.absence_lr_override), 4)
                expl.append(f"no IMU event at the passage: fixed absence LR {p.absence_lr_override} (ablation)")
            elif (
                covered
                and v_pass is not None
                and v_pass >= p.min_speed_absence_mps
                and ph is not None
                and ph >= p.min_phit_absence
            ):
                wi = MOUNT_W.get(passage.motion_mount, 0.5) if p.adaptive_weights else 1.0
                lr = max(p.absence_floor, 1 - p.absence_strength * ph * wi)
                comps["imu_absence"] = round(math.log(lr), 4)
                expl.append(
                    f"no IMU event although a wheel likely crossed (P_hit {ph:.2f}, {v_pass:.1f} m/s, mount {passage.motion_mount}): mild LR {lr:.2f}; absence never removes visual evidence"
                )
            else:
                why = (
                    "wheels likely missed it"
                    if ph is not None and ph < p.min_phit_absence
                    else (
                        "slow or not covered by motion data" if covered or t_pass is None else "outside motion coverage"
                    )
                )
                expl.append(f"no IMU event: uninformative ({why}; P_hit {ph if ph is None else round(ph, 2)})")
        if match is None and p.use_imu and not imus and (passage is None or passage.motion_cover is None):
            expl.append("no motion data for this survey: IMU evidence missing (uninformative, not negative)")
        conf = _sig(sum(comps.values()))
        hazards.append(
            {
                "kind": "camera",
                "hazard_type": c.cls,
                "camera": c,
                "imu": match,
                "confidence": round(conf, 4),
                "components": comps,
                "status": status,
                "modalities_used": modal_used,
                "p_hit": None if ph is None else round(ph, 3),
                "t_pass": t_pass,
                "passage_delay_s": None if delay is None else round(delay, 2),
                "conflicts": conflicts,
                "explanation": expl,
                "chainage": c.chainage,
            }
        )
    for e in imus:
        if e.id in used_imu:
            continue
        wi = MOUNT_W.get(e.mount, 0.5) if p.adaptive_weights else 1.0
        li = math.log(imu_lr(e)) * wi
        comps = {"prior": round(L0, 4), "imu": round(li, 4)}
        typ = {
            "pothole_like_impact": "pothole_candidate_imu",
            "speed_breaker_like": "speed_breaker_candidate",
            "rough_surface_segment": "rough_surface",
            "isolated_shock_unclassified": "surface_shock_unclassified",
        }[e.type]
        expl = [
            f"prior {p.prior}",
            f"IMU-only {e.type} (score {e.score:.2f}, mount {e.mount}, weight {wi:.2f}), LR {imu_lr(e):.2f}",
        ]
        conflicts = []
        if e.id in conflict_of:
            conflicts.append(f"camera object {conflict_of[e.id]} at the same chainage was classified as a defect")
            expl.append(f"conflicts with camera object {conflict_of[e.id]}: both hypotheses kept for review")
        elif cams:
            expl.append("no camera object at this chainage (missed, out of view, or not a visible defect)")
        hazards.append(
            {
                "kind": "imu",
                "hazard_type": typ,
                "camera": None,
                "imu": e,
                "confidence": round(_sig(sum(comps.values())), 4),
                "components": comps,
                "status": "conflicting" if conflicts else "imu_only",
                "modalities_used": ["imu"],
                "p_hit": None,
                "t_pass": e.t_peak,
                "passage_delay_s": None,
                "conflicts": conflicts,
                "explanation": expl,
                "chainage": e.chainage,
            }
        )
    return hazards
