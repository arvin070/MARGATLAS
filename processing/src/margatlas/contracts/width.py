"""M08 contracts (v0.1.0): narrow road sections derived from the width profile, and independent field
reference measurements of carriageway width used to validate M08 (never used to tune it on the same sites)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import (
    Contract,
    DataStatus,
    Evidence,
    IdOf,
    PointGeometry,
    Provenance,
    QualityFlags,
    ReviewStatus,
    SurveyId,
    Uncertainty,
    Unit,
    UtcDatetime,
    require_unit,
)


class NarrowRoadSection(Contract):
    """A contiguous chainage range whose carriageway width is confidently below a threshold
    (``below_threshold``: width + z*sigma < threshold) or confidently narrower than the surrounding road
    (``local_constriction``). A candidate for engineer review, not a decision."""

    contract: Literal["margatlas.NarrowRoadSection"] = "margatlas.NarrowRoadSection"
    contract_version: Literal["0.1.0"] = "0.1.0"
    narrow_section_id: IdOf("nrs")
    survey_id: SurveyId
    road_segment_ids: list[IdOf("rseg")] = Field(min_length=1)
    kind: Literal["below_threshold", "local_constriction"]
    chainage_start_m: float = Field(ge=0)
    chainage_end_m: float = Field(ge=0)
    min_width_m: float = Field(gt=0, le=60)
    min_width_uncertainty: Uncertainty
    reference_width_m: float = Field(gt=0, description="threshold, or surrounding median width for a constriction")
    z_score: float = Field(gt=0, description="one-sided z used for the confidence test (1.645 = 95 %)")
    width_sample_ids: list[IdOf("wid")] = Field(min_length=1, description="supporting profile bins")
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _n(self) -> NarrowRoadSection:
        if self.chainage_end_m < self.chainage_start_m:
            raise ValueError("chainage_end_m must not precede chainage_start_m")
        require_unit(self.min_width_uncertainty, Unit.m, "min_width_uncertainty")
        if self.kind == "below_threshold" and self.min_width_m >= self.reference_width_m:
            raise ValueError("below_threshold section with min width not below the threshold")
        if len(set(self.width_sample_ids)) != len(self.width_sample_ids):
            raise ValueError("duplicate width_sample_ids")
        return self


class WidthReference(Contract):
    """One independently measured carriageway cross-section (field validation). Measured by a person who did
    not see the M08 output for that site, with a tape / wheel / laser / total station, perpendicular to the road
    axis, between the edges named in ``edge_definition``. Personal names are not stored (role or initials only)."""

    contract: Literal["margatlas.WidthReference"] = "margatlas.WidthReference"
    contract_version: Literal["0.1.0"] = "0.1.0"
    width_reference_id: IdOf("wref")
    site_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    cross_section_label: str = Field(min_length=1, max_length=64)
    position: PointGeometry = Field(description="cross-section centre (WGS84 lon, lat)")
    position_uncertainty: Uncertainty
    road_bearing_deg: float | None = Field(default=None, ge=0, lt=360)
    width_m: float = Field(gt=0, le=60)
    width_uncertainty: Uncertainty
    repeats_m: list[float] = Field(min_length=1, description="individual readings; width_m is their mean")
    instrument: Literal["steel_tape", "measuring_wheel", "laser_distance_meter", "total_station", "gnss_rtk"]
    edge_definition: Literal["carriageway_edge_line_outer", "paved_surface_edge"]
    measured_utc: UtcDatetime
    measured_by_role: str = Field(min_length=1, max_length=64, description="role or initials, not a full name")
    independent_of_capture: Literal[True] = Field(description="measurer did not use M08 output for this site")
    notes: str | None = Field(default=None, max_length=2000)
    provenance: Provenance

    @model_validator(mode="after")
    def _r(self) -> WidthReference:
        require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        require_unit(self.width_uncertainty, Unit.m, "width_uncertainty")
        if any(not (0 < r <= 60) for r in self.repeats_m):
            raise ValueError("repeat readings must be in (0, 60] m")
        mean = sum(self.repeats_m) / len(self.repeats_m)
        if abs(mean - self.width_m) > 0.005:
            raise ValueError(f"width_m {self.width_m} is not the mean of repeats_m ({mean:.3f})")
        if max(self.repeats_m) - min(self.repeats_m) > 0.20:
            raise ValueError("repeat readings differ by more than 0.20 m: re-measure the cross-section")
        if self.provenance.data_status not in (DataStatus.recorded, DataStatus.synthetic):
            raise ValueError("field references are recorded data (or synthetic in tests)")
        return self


__all__ = ["NarrowRoadSection", "WidthReference", "SurveyId", "Evidence"]
