"""M11 contract (v0.1.0): motion evidence from the smartphone IMU (+ GNSS speed).

A MotionEvent is CANDIDATE evidence of a road-surface disturbance felt by the vehicle. It is never a confirmed
defect (a vibration peak alone is not a pothole) and its vibration indices are smartphone accelerations of a
specific vehicle + mount - NOT a certified International Roughness Index (IRI) measurement."""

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


class MotionEvent(Contract):
    contract: Literal["margatlas.MotionEvent"] = "margatlas.MotionEvent"
    contract_version: Literal["0.1.0"] = "0.1.0"
    motion_event_id: IdOf("mev")
    survey_id: SurveyId
    candidate_type: Literal[
        "pothole_like_impact", "speed_breaker_like", "rough_surface_segment", "isolated_shock_unclassified"
    ]
    status: Literal["candidate_unverified"] = "candidate_unverified"
    t_start_mono_ns: MonoNs
    t_peak_mono_ns: MonoNs
    t_end_mono_ns: MonoNs
    duration_s: float = Field(gt=0)
    timing_uncertainty_s: float = Field(ge=0, description="IMU-to-GNSS clock alignment + peak localisation")
    speed_mps: float | None = Field(default=None, ge=0)
    speed_uncertainty_mps: float | None = Field(default=None, ge=0)
    vehicle_position: PointGeometry | None = Field(description="vehicle (phone) position at the peak, WGS84")
    vehicle_position_uncertainty: Uncertainty | None = None
    local_crs_epsg: UtmEpsg | None = None
    chainage_m: float | None = Field(default=None, ge=0)
    chainage_uncertainty_m: float | None = Field(default=None, ge=0)
    features: dict[str, float | None] = Field(description="explainable signal features (SI units, see docs/MOTION.md)")
    rule_scores: dict[str, float] = Field(description="per-candidate-type rule score in [0, 1]")
    rule_explanation: list[str] = Field(min_length=1)
    vibration_index_note: Literal["smartphone_vibration_not_iri"] = "smartphone_vibration_not_iri"
    mount_quality: Literal["good", "acceptable", "poor", "unknown"]
    quality_indicators: dict[str, float | str | bool | None]
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _m(self) -> MotionEvent:
        if not (self.t_start_mono_ns <= self.t_peak_mono_ns <= self.t_end_mono_ns):
            raise ValueError("t_start <= t_peak <= t_end required")
        if self.vehicle_position is not None:
            if self.vehicle_position_uncertainty is None or self.local_crs_epsg is None:
                raise ValueError("vehicle position needs uncertainty and CRS")
            require_unit(self.vehicle_position_uncertainty, Unit.m, "vehicle_position_uncertainty")
        if (self.speed_mps is None) != (self.speed_uncertainty_mps is None):
            raise ValueError("speed and its uncertainty go together")
        if any(not 0 <= v <= 1 for v in self.rule_scores.values()):
            raise ValueError("rule scores must be in [0, 1]")
        return self
