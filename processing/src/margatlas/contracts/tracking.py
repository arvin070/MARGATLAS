"""M09 contracts (v0.1.0): multi-frame object tracks (one per physical object hypothesis, survey-level stable ID) and
uncertain cross-track associations left for spatial verification in M10. Original detections are referenced, never
modified; every association decision is logged by the tracking run (association_log.csv)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import (
    Contract,
    Evidence,
    IdOf,
    MonoNs,
    PointGeometry,
    Provenance,
    QualityFlags,
    ReviewStatus,
    SurveyId,
    Uncertainty,
    Unit,
    UtmEpsg,
    require_unit,
)


class ObjectTrack(Contract):
    """One road defect or roadside asset followed across sampled frames. ``object_track_id`` is survey-level and
    stable: derived from the survey, the class group and the track's earliest member detection, so re-running M09
    on the same detections gives the same IDs. ``position`` is preliminary (fused offset projections); cross-track
    and cross-pass verification is M10's job."""

    contract: Literal["margatlas.ObjectTrack"] = "margatlas.ObjectTrack"
    contract_version: Literal["0.1.0"] = "0.1.0"
    object_track_id: IdOf("obs")
    survey_id: SurveyId
    category: Literal["defect", "asset"]
    class_label: str = Field(min_length=1, description="score-weighted majority class")
    class_distribution: dict[str, float] = Field(min_length=1, description="score-weighted share per class")
    class_consistency: float = Field(ge=0, le=1, description="share of the majority class")
    class_status: Literal["consistent", "inconsistent"]
    track_state: Literal["confirmed", "unconfirmed_single_view", "unconfirmed_low_score"]
    lifecycle_end: Literal["exited_view", "lost", "survey_end"]
    detection_ids: list[IdOf("det")] = Field(min_length=1, description="associated original detections")
    duplicate_detection_ids: list[IdOf("det")] = Field(
        default_factory=list, description="same-frame duplicate boxes of member detections (kept, not counted)"
    )
    frames_observed: int = Field(ge=1)
    frames_expected_visible: int | None = Field(default=None, ge=0)
    missed_frames: int = Field(ge=0, description="frames where the object was expected in view but not detected")
    reidentifications: int = Field(ge=0, description="re-associations after >= 1 missed frame")
    longest_gap_s: float = Field(ge=0)
    merged_fragments: int = Field(ge=0, description="fragments merged by the certain cross-track rule")
    first_t_mono_ns: MonoNs | None = None
    last_t_mono_ns: MonoNs | None = None
    max_score: float = Field(ge=0, le=1)
    mean_score: float = Field(ge=0, le=1)
    aggregated_score: float = Field(
        ge=0, le=1, description="top-3 mean score x multi-frame support x hit ratio; a ranking score, not a probability"
    )
    best_evidence_detection_id: IdOf("det")
    best_evidence_reason: str = Field(min_length=1, max_length=500)
    position: PointGeometry | None
    position_uncertainty: Uncertainty | None = None
    position_unavailable_reason: str | None = None
    local_crs_epsg: UtmEpsg | None = None
    chainage_m: float | None = Field(default=None, ge=0)
    lateral_offset_m: float | None = None
    spatial_verification: Literal["not_needed", "pending_m10"]
    cross_track_candidate_ids: list[IdOf("xtc")] = Field(default_factory=list)
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _t(self) -> ObjectTrack:
        if set(self.detection_ids) & set(self.duplicate_detection_ids):
            raise ValueError("a detection cannot be both a member and a duplicate")
        if len(set(self.detection_ids)) != len(self.detection_ids):
            raise ValueError("duplicate detection_ids")
        if self.best_evidence_detection_id not in self.detection_ids:
            raise ValueError("best evidence must be a member detection")
        if self.frames_observed > len(self.detection_ids):
            raise ValueError("frames_observed exceeds member detections")
        if self.class_label not in self.class_distribution:
            raise ValueError("class_label missing from class_distribution")
        if abs(sum(self.class_distribution.values()) - 1) > 1e-3:
            raise ValueError("class_distribution must sum to 1")
        if self.mean_score > self.max_score + 1e-9:
            raise ValueError("mean_score > max_score")
        if self.position is None:
            if not self.position_unavailable_reason or self.position_uncertainty is not None:
                raise ValueError("null position needs a reason and no uncertainty")
        else:
            if self.position_uncertainty is None or self.local_crs_epsg is None:
                raise ValueError("position needs uncertainty and local_crs_epsg")
            require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        if (self.spatial_verification == "pending_m10") != bool(self.cross_track_candidate_ids):
            raise ValueError("pending_m10 iff cross-track candidates exist")
        if self.first_t_mono_ns and self.last_t_mono_ns and self.last_t_mono_ns < self.first_t_mono_ns:
            raise ValueError("last_t_mono_ns precedes first_t_mono_ns")
        return self


class CrossTrackCandidate(Contract):
    """Two tracks that MAY be the same physical object (e.g. a track broken by a long occlusion, or a class switch)
    but did not meet the strict automatic-merge rule. Not merged; left for spatial verification in M10."""

    contract: Literal["margatlas.CrossTrackCandidate"] = "margatlas.CrossTrackCandidate"
    contract_version: Literal["0.1.0"] = "0.1.0"
    cross_track_candidate_id: IdOf("xtc")
    survey_id: SurveyId
    track_ids: list[IdOf("obs")] = Field(min_length=2, max_length=2)
    kind: Literal["possible_fragment", "possible_fragment_class_conflict", "possible_fragment_unlocated"]
    distance_m: float | None = Field(default=None, ge=0)
    mahalanobis_d2: float | None = Field(default=None, ge=0)
    time_gap_s: float = Field(ge=0)
    classes: list[str] = Field(min_length=2, max_length=2)
    reasons: list[str] = Field(min_length=1)
    status: Literal["pending_m10"] = "pending_m10"
    provenance: Provenance

    @model_validator(mode="after")
    def _c(self) -> CrossTrackCandidate:
        if self.track_ids[0] == self.track_ids[1]:
            raise ValueError("a candidate links two different tracks")
        if self.kind != "possible_fragment_unlocated" and self.distance_m is None:
            raise ValueError("located candidates need distance_m")
        return self
