"""M13 contracts (v0.1.0): explainable hazard assessments, road-segment condition indicators and intervention
recommendations. Defect SEVERITY (how bad the observed condition is), MEASUREMENT confidence (how reliable the
severity measurement is) and DETECTION confidence (does the hazard exist, from M12) are separate fields.
Nothing here is a crash probability, a certified safety score or an official speed limit; every recommendation is
pending engineer review and is never approved automatically."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import AnyId, Contract, Evidence, IdOf, PointGeometry, Provenance, QualityFlags, ReviewStatus, SurveyId

Level = Literal["low", "moderate", "high", "not_assessable"]
Category = Literal[
    "surface_defect",
    "surface_roughness",
    "traffic_calming_feature",
    "geometric_constraint",
    "road_edge_failure",
    "shoulder_deficiency",
    "drainage_waterlogging",
    "pedestrian_infrastructure",
    "signage_visibility",
    "unclassified",
]
Intervention = Literal[
    "surface_repair_inspection",
    "road_edge_restoration",
    "shoulder_improvement",
    "drainage_inspection",
    "signboard_inspection",
    "pedestrian_infrastructure_review",
    "visibility_improvement_assessment",
    "professional_speed_management_review",
]


class Indicator(Contract):
    name: str
    value: float | str | bool | None
    unit: str | None = None
    level: Level
    rule_id: str = Field(pattern=r"^[A-Z]+-[A-Z0-9-]+$")
    rationale: str


class HazardAssessment(Contract):
    contract: Literal["margatlas.HazardAssessment"] = "margatlas.HazardAssessment"
    contract_version: Literal["0.1.0"] = "0.1.0"
    hazard_assessment_id: IdOf("hza")
    survey_id: SurveyId
    subject_id: AnyId = Field(description="HazardRecord id, or a width/road-segment record for geometry-derived items")
    subject_kind: Literal["hazard_record", "edge_failure_candidate", "pedestrian_context", "segment_context"]
    hazard_type: str
    category: Category
    position: PointGeometry | None
    chainage_m: float | None = Field(default=None, ge=0)
    road_segment_id: IdOf("rseg") | None = None
    severity_level: Level
    severity_indicators: list[Indicator]
    measurement_confidence: float = Field(ge=0, le=1, description="reliability of the severity measurement")
    measurement_confidence_rationale: str
    detection_confidence: float | None = Field(default=None, ge=0, le=1, description="from M12: does it exist?")
    verification_status: Literal["engineer_confirmed", "pending_verification"]
    vulnerable_road_users: dict[str, str] = Field(description="relevance per user group with the reason")
    inspection_priority_score: float = Field(ge=0, le=100)
    inspection_priority_level: Literal["P1", "P2", "P3", "P4"]
    inspection_priority_factors: list[dict] = Field(min_length=1)
    recommendation_ids: list[IdOf("irec")] = Field(default_factory=list)
    rules_applied: list[str] = Field(min_length=1)
    disclaimer: Literal["screening_indicator_not_crash_probability_or_certified_score"] = (
        "screening_indicator_not_crash_probability_or_certified_score"
    )
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _a(self) -> HazardAssessment:
        tot = sum(float(f["contribution"]) for f in self.inspection_priority_factors)
        if abs(tot - self.inspection_priority_score) > 0.01:
            raise ValueError("priority factor contributions must sum to the score")
        lv = [i.level for i in self.severity_indicators if i.level != "not_assessable"]
        order = ["low", "moderate", "high"]
        exp = max(lv, key=order.index) if lv else "not_assessable"
        if self.severity_level != exp:
            raise ValueError(f"severity_level must be the worst assessable indicator level ({exp})")
        if self.subject_kind == "hazard_record" and not self.subject_id.startswith("hzd_"):
            raise ValueError("hazard_record subjects must be HazardRecord ids")
        return self


class SegmentCondition(Contract):
    contract: Literal["margatlas.SegmentCondition"] = "margatlas.SegmentCondition"
    contract_version: Literal["0.1.0"] = "0.1.0"
    segment_condition_id: IdOf("sgc")
    survey_id: SurveyId
    road_segment_id: IdOf("rseg")
    chainage_start_m: float = Field(ge=0)
    chainage_end_m: float = Field(ge=0)
    condition_band: Literal["good", "fair", "poor", "not_assessable"]
    indicators: list[Indicator]
    data_coverage: dict[str, float]
    note: Literal["screening_indicator_not_certified_pavement_condition_index"] = (
        "screening_indicator_not_certified_pavement_condition_index"
    )
    provenance: Provenance
    quality_flags: QualityFlags

    @model_validator(mode="after")
    def _s(self) -> SegmentCondition:
        if self.chainage_end_m <= self.chainage_start_m:
            raise ValueError("chainage_end_m must exceed chainage_start_m")
        return self


class InterventionRecommendation(Contract):
    contract: Literal["margatlas.InterventionRecommendation"] = "margatlas.InterventionRecommendation"
    contract_version: Literal["0.1.0"] = "0.1.0"
    recommendation_id: IdOf("irec")
    survey_id: SurveyId
    intervention: Intervention
    rule_id: str = Field(pattern=r"^R-[A-Z0-9-]+$")
    rationale: str = Field(min_length=10)
    target_ids: list[AnyId] = Field(min_length=1, description="assessments / segments this applies to")
    evidence_record_ids: list[AnyId] = Field(min_length=1)
    chainage_start_m: float | None = Field(default=None, ge=0)
    chainage_end_m: float | None = Field(default=None, ge=0)
    inspection_priority_level: Literal["P1", "P2", "P3", "P4"]
    approval_status: Literal["pending_engineer_review"] = "pending_engineer_review"
    constraints: list[str] = Field(
        default_factory=lambda: [
            "not an approved repair or intervention: a qualified engineer decides",
            "no crash probability, certified safety score or official speed limit is implied",
        ]
    )
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
