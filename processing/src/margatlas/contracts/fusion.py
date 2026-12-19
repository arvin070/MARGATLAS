"""Fusion prototype contract: fused, geolocated road-defect observation (v0.1.0). Assets use AssetObservation."""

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


class DefectObservation(Contract):
    """One physical road defect inferred from one or more frame detections (same class, consistent ground position).
    Position is the inverse-variance fusion of offset-aware ground projections; null when no member detection could
    be projected (then the observation groups temporally adjacent detections only)."""

    contract: Literal["margatlas.DefectObservation"] = "margatlas.DefectObservation"
    contract_version: Literal["0.1.0"] = "0.1.0"
    defect_observation_id: IdOf("dfo")
    survey_id: SurveyId
    defect_class: Literal["pothole", "longitudinal_crack", "transverse_crack", "alligator_crack"]
    position: PointGeometry | None
    position_uncertainty: Uncertainty | None = None
    position_unavailable_reason: str | None = None
    geolocation_method: Literal["offset_projection_fused", "none"]
    local_crs_epsg: UtmEpsg | None = None
    chainage_m: float | None = Field(
        default=None, ge=0, description="chainage along the M04 travelled path (lower bound after gaps)"
    )
    lateral_offset_m: float | None = Field(default=None, description="signed offset from the travelled path, + = left")
    track_id: IdOf("trk")
    detection_ids: list[IdOf("det")] = Field(min_length=1)
    frames_observed: int = Field(ge=1)
    first_t_mono_ns: MonoNs | None = None
    last_t_mono_ns: MonoNs | None = None
    max_score: float = Field(ge=0, le=1)
    mean_score: float = Field(ge=0, le=1)
    review_status: ReviewStatus = ReviewStatus.unreviewed
    classification_status: Literal["confirmed", "uncertain", "unsupported"] = "uncertain"
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _d(self) -> DefectObservation:
        if self.position is None:
            if not self.position_unavailable_reason or self.geolocation_method != "none":
                raise ValueError("null position needs position_unavailable_reason and geolocation_method 'none'")
        else:
            if self.position_uncertainty is None or self.local_crs_epsg is None:
                raise ValueError("position requires position_uncertainty and local_crs_epsg")
            require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        if len(set(self.detection_ids)) != len(self.detection_ids):
            raise ValueError("duplicate detection_ids")
        if self.frames_observed > len(self.detection_ids):
            raise ValueError("frames_observed cannot exceed the number of detections")
        reviewed = self.review_status in (ReviewStatus.confirmed, ReviewStatus.corrected)
        if (self.classification_status == "confirmed") != reviewed:
            raise ValueError("classification_status 'confirmed' iff review_status is confirmed/corrected")
        if reviewed and not self.provenance.review_event_ids:
            raise ValueError("reviewed observation needs provenance.review_event_ids")
        if self.max_score < self.mean_score:
            raise ValueError("max_score must be >= mean_score")
        return self
