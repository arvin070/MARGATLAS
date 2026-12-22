"""M24 verification records: an explainable verdict per hazard, built from classified evidence.

Two states are kept apart and never merged:
* ``prediction_status`` / ``decision`` - what the evidence produced by models and sensors supports;
* ``engineer_status`` - what an engineer decided (ReviewEvents); only this can confirm a finding.

Four quantities are kept apart: detection confidence (belief that something is there), measurement uncertainty
(dimensions), location uncertainty (where it is) and engineering severity (M13 screening rules).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import Contract, DataStatus, UtcDatetime

V = "0.1.0"
EvidenceClass = Literal["supporting", "conflicting", "missing", "insufficient", "invalid"]
FACTORS = (
    "detection_confidence",
    "multi_frame_consistency",
    "repeated_detections",
    "location",
    "calibration",
    "motion_correspondence",
    "road_geometry",
    "history",
    "human_review",
    "evidence_integrity",
)


class EvidenceAssessment(Contract):
    factor: Literal[FACTORS]
    classification: EvidenceClass
    explanation: str = Field(min_length=1)
    source_ids: list[str] = Field(default_factory=list)
    values: dict = Field(default_factory=dict)
    counts_as_independent: bool = Field(description="adds an independent observation (correlated evidence does not)")


class VerificationRecord(Contract):
    contract: Literal["margatlas.VerificationRecord"] = "margatlas.VerificationRecord"
    contract_version: Literal["0.1.0"] = V
    verification_id: str = Field(pattern=r"^hvr_[0-9A-HJKMNP-TV-Z]{26}$")
    survey_id: str
    hazard_id: str = Field(pattern=r"^hzd_[0-9A-HJKMNP-TV-Z]{26}$")
    hazard_type: str
    evidence: list[EvidenceAssessment] = Field(min_length=1)
    prediction_status: Literal["supported", "conflicting", "insufficient", "invalid", "vibration_only_unconfirmed"]
    decision: Literal["accepted_as_candidate", "escalated_for_review", "rejected_invalid_evidence"]
    engineer_status: Literal["unreviewed", "confirmed", "rejected", "corrected", "needs_more_evidence"]
    engineer_review_ids: list[str] = Field(default_factory=list)
    independent_observations: dict[str, int] = Field(description="per modality, after removing correlated repeats")
    detection_confidence: dict = Field(description="model score summary and M12 fused belief; not an accuracy")
    location_uncertainty: dict | None = None
    location_unavailable_reason: str | None = None
    measurement_uncertainty: dict | None = None
    measurement_unavailable_reason: str | None = None
    engineering_severity: dict | None = Field(default=None, description="M13 rule-based screening, not verified")
    duplicate_of: str | None = Field(default=None, description="hazard id this record duplicates (merged)")
    possible_duplicates: list[str] = Field(default_factory=list, description="near hazards not merged (ambiguous)")
    rationale: list[str] = Field(min_length=1)
    data_status: DataStatus
    created_utc: UtcDatetime

    @model_validator(mode="after")
    def _v(self) -> VerificationRecord:
        cls = {e.factor: e.classification for e in self.evidence}
        if self.decision == "accepted_as_candidate" and self.prediction_status != "supported":
            raise ValueError("only supported predictions can be accepted as candidates")
        if self.prediction_status == "vibration_only_unconfirmed" and self.decision == "accepted_as_candidate":
            raise ValueError("vibration alone never confirms a defect")
        if any(c == "invalid" for c in cls.values()) and self.decision != "rejected_invalid_evidence":
            raise ValueError("invalid evidence must reject the prediction")
        if self.location_uncertainty is None and not self.location_unavailable_reason:
            raise ValueError("location uncertainty or the reason it is unavailable")
        if self.measurement_uncertainty is None and not self.measurement_unavailable_reason:
            raise ValueError("measurement uncertainty or the reason it is unavailable")
        if self.engineer_status != "unreviewed" and not self.engineer_review_ids:
            raise ValueError("an engineer status needs the review events behind it")
        return self
