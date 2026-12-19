"""M10 contracts (v0.1.0): offset-corrected object locations, spatial duplicate decisions and independent field
reference positions. Positions are never the smartphone's own GNSS position: they are ray/ground intersections
from the camera pose; objects whose range cannot be estimated reliably are ``unresolved`` with a reason. The
basic phone-position tag is stored separately, labelled as a baseline, only for comparison."""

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
    UtmEpsg,
    require_unit,
)


class ObjectLocation(Contract):
    """Geographic location of one physical object (an M09 track, or several M09 tracks merged as spatial
    duplicates). ``position`` = generalised-least-squares fusion of per-frame offset-corrected geolocations
    (camera pose from GNSS + IMU, ray to the object's ground-contact point), with correlated GNSS error modelled.
    ``covariance_en_m2`` = [var_e, cov_en, var_n] in ``local_crs_epsg``."""

    contract: Literal["margatlas.ObjectLocation"] = "margatlas.ObjectLocation"
    contract_version: Literal["0.1.0"] = "0.1.0"
    object_location_id: IdOf("loc")
    survey_id: SurveyId
    object_track_id: IdOf("obs") = Field(description="surviving (earliest) M09 track")
    merged_track_ids: list[IdOf("obs")] = Field(default_factory=list, description="other tracks merged into this")
    category: Literal["defect", "asset"]
    class_label: str = Field(min_length=1)
    status: Literal["resolved", "unresolved"]
    position: PointGeometry | None
    position_uncertainty: Uncertainty | None = None
    covariance_en_m2: list[float] | None = Field(default=None, min_length=3, max_length=3)
    ellipse_semi_major_m: float | None = Field(default=None, ge=0)
    ellipse_semi_minor_m: float | None = Field(default=None, ge=0)
    ellipse_orientation_deg: float | None = Field(default=None, ge=0, lt=180, description="major axis, from north")
    radius_95_m: float | None = Field(default=None, ge=0, description="radius containing 95 % (2-D, from covariance)")
    unresolved_reason: str | None = None
    local_crs_epsg: UtmEpsg | None = None
    easting_m: float | None = None
    northing_m: float | None = None
    chainage_m: float | None = Field(default=None, ge=0)
    lateral_offset_m: float | None = None
    method: Literal["offset_ray_ground_gls"] = "offset_ray_ground_gls"
    observations_used: int = Field(ge=0)
    observations_rejected: int = Field(ge=0)
    median_range_m: float | None = Field(default=None, ge=0, description="camera-to-object ground distance")
    phone_tag_position: PointGeometry | None = Field(
        default=None, description="BASELINE ONLY: phone GNSS position at the best-evidence frame; not the object"
    )
    phone_tag_offset_m: float | None = Field(default=None, ge=0, description="distance baseline -> position")
    duplicate_status: Literal["unique", "merged_duplicates", "possible_duplicate_unresolved"]
    duplicate_resolution_ids: list[IdOf("dup")] = Field(default_factory=list)
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _l(self) -> ObjectLocation:
        geo = (self.position, self.position_uncertainty, self.covariance_en_m2, self.radius_95_m, self.local_crs_epsg)
        if self.status == "resolved":
            if any(g is None for g in geo) or self.unresolved_reason:
                raise ValueError("resolved locations need position, uncertainty, covariance, radius_95 and CRS")
            require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
            ve, cen, vn = self.covariance_en_m2
            if ve <= 0 or vn <= 0 or ve * vn - cen * cen <= 0:
                raise ValueError("covariance_en_m2 must be positive definite")
            if self.observations_used < 1:
                raise ValueError("a resolved location needs >= 1 observation")
        else:
            if any(g is not None for g in geo) or not self.unresolved_reason:
                raise ValueError("unresolved locations have no position and must state a reason")
        if self.object_track_id in self.merged_track_ids:
            raise ValueError("surviving track listed as merged")
        if (self.duplicate_status == "merged_duplicates") != bool(self.merged_track_ids):
            raise ValueError("merged_duplicates iff merged_track_ids")
        return self


class DuplicateResolution(Contract):
    """M10 decision on two M09 tracks that may be the same object (an M09 cross-track candidate or a pair found by
    the spatial scan, e.g. a second pass over the same road)."""

    contract: Literal["margatlas.DuplicateResolution"] = "margatlas.DuplicateResolution"
    contract_version: Literal["0.1.0"] = "0.1.0"
    duplicate_resolution_id: IdOf("dup")
    survey_id: SurveyId
    track_ids: list[IdOf("obs")] = Field(min_length=2, max_length=2)
    source: Literal["m09_candidate", "m10_spatial_scan"]
    decision: Literal["merged", "kept_separate", "undecided"]
    distance_m: float | None = Field(default=None, ge=0)
    mahalanobis_d2: float | None = Field(default=None, ge=0)
    time_gap_s: float | None = Field(default=None, ge=0)
    co_observed: bool = Field(description="both tracks detected in one frame (then always kept separate)")
    reasons: list[str] = Field(min_length=1)
    provenance: Provenance

    @model_validator(mode="after")
    def _d(self) -> DuplicateResolution:
        if self.track_ids[0] == self.track_ids[1]:
            raise ValueError("two different tracks required")
        if self.co_observed and self.decision == "merged":
            raise ValueError("co-observed tracks are distinct objects and cannot be merged")
        return self


class ObjectReference(Contract):
    """Independently surveyed position of one road defect or roadside asset (field validation of M10). Surveyed
    with RTK / survey-grade GNSS or a total station by someone who did not use M10 output for that site."""

    contract: Literal["margatlas.ObjectReference"] = "margatlas.ObjectReference"
    contract_version: Literal["0.1.0"] = "0.1.0"
    object_reference_id: IdOf("oref")
    site_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    object_label: str = Field(min_length=1, max_length=64)
    class_label: str = Field(min_length=1, max_length=64)
    position: PointGeometry = Field(description="ground-contact point (base of an asset, centre of a defect)")
    position_uncertainty: Uncertainty
    instrument: Literal["rtk_gnss", "survey_gnss_post_processed", "total_station", "dgps"]
    measured_utc: UtcDatetime
    measured_by_role: str = Field(min_length=1, max_length=64)
    independent_of_capture: Literal[True]
    notes: str | None = Field(default=None, max_length=2000)
    provenance: Provenance

    @model_validator(mode="after")
    def _r(self) -> ObjectReference:
        require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        if self.position_uncertainty.value > 0.5:
            raise ValueError("reference position sigma > 0.5 m is not an independent reference for phone geolocation")
        if self.provenance.data_status not in (DataStatus.recorded, DataStatus.synthetic):
            raise ValueError("field references are recorded data (or synthetic in tests)")
        return self
