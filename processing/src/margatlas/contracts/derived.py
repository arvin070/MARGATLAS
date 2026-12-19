"""Derived (processing-side) contracts. Every record carries provenance, evidence, quality flags and,
for measured quantities, units and uncertainty. Records are exchanged as JSON Lines, one record per
line, each with ``contract`` and ``contract_version`` keys (see docs/DATA_EXCHANGE.md)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .common import (
    CONTRACT_VERSION,
    AnyId,
    Contract,
    DataStatus,
    Evidence,
    IdOf,
    LineStringGeometry,
    MonoNs,
    PointGeometry,
    Provenance,
    QualityFlag,
    QualityFlags,
    ReviewStatus,
    RunId,
    SurveyId,
    Uncertainty,
    Unit,
    UtcDatetime,
    UtmEpsg,
    require_unit,
)

V = Literal["0.1.0"]


def _no_synthetic_mismatch(prov: Provenance, flags: list[QualityFlag]) -> None:
    if prov.data_status is DataStatus.synthetic and QualityFlag.SYNTHETIC_INPUT not in flags:
        raise ValueError("synthetic records must carry quality flag SYNTHETIC_INPUT")


class PoseEstimate(Contract):
    """Vehicle/camera position at one monotonic instant. Local coordinates are in ``local_crs_epsg``
    (UTM, metres, easting/northing); ``position`` is the same point in WGS84 [lon, lat]."""

    contract: Literal["margatlas.PoseEstimate"] = "margatlas.PoseEstimate"
    contract_version: V = CONTRACT_VERSION
    pose_id: IdOf("pose")
    survey_id: SurveyId
    t_mono_ns: MonoNs
    position: PointGeometry
    local_crs_epsg: UtmEpsg
    easting_m: float
    northing_m: float
    alt_wgs84_m: float | None = None
    heading_deg: float | None = Field(default=None, ge=0, lt=360, description="clockwise from true north")
    speed_mps: float | None = Field(default=None, ge=0)
    horizontal_uncertainty: Uncertainty
    heading_uncertainty: Uncertainty | None = None
    source: Literal["gnss_only", "gnss_imu_fused", "interpolated"]
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _u(self) -> PoseEstimate:
        require_unit(self.horizontal_uncertainty, Unit.m, "horizontal_uncertainty")
        require_unit(self.heading_uncertainty, Unit.deg, "heading_uncertainty")
        if self.heading_deg is None and self.heading_uncertainty is not None:
            raise ValueError("heading_uncertainty given without heading_deg")
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


class RoadSegment(Contract):
    contract: Literal["margatlas.RoadSegment"] = "margatlas.RoadSegment"
    contract_version: V = CONTRACT_VERSION
    road_segment_id: IdOf("rseg")
    survey_id: SurveyId
    geometry_kind: Literal["travelled_path", "reference_centreline"] = Field(
        default="travelled_path",
        description="travelled_path = the vehicle's (smoothed) GNSS trajectory, NOT a surveyed road centreline; "
        "reference_centreline = geometry from an authorised reference map. Absent in 0.1.0 records = travelled_path.",
    )
    geometry: LineStringGeometry
    local_crs_epsg: UtmEpsg
    chainage_start_m: float = Field(ge=0)
    chainage_end_m: float = Field(ge=0)
    length_m: float | None = Field(default=None, gt=0, description="length in local_crs_epsg; null if unavailable")
    length_uncertainty: Uncertainty | None = None
    length_unavailable_reason: str | None = None
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _r(self) -> RoadSegment:
        if self.chainage_end_m <= self.chainage_start_m:
            raise ValueError("chainage_end_m must exceed chainage_start_m")
        _nullable_measure(self.length_m, self.length_uncertainty, self.length_unavailable_reason, Unit.m, "length")
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


def _nullable_measure(value, unc, reason, unit: Unit, name: str) -> None:
    if value is None:
        if not reason:
            raise ValueError(f"{name}_m is null: {name}_unavailable_reason is required")
        if unc is not None:
            raise ValueError(f"{name}_uncertainty must be null when {name}_m is null")
    else:
        if unc is None:
            raise ValueError(f"{name}_m requires {name}_uncertainty")
        if reason:
            raise ValueError(f"{name}_unavailable_reason must be empty when {name}_m is given")
        require_unit(unc, unit, f"{name}_uncertainty")


class WidthSample(Contract):
    """Carriageway width at one chainage, measured perpendicular to the road axis, in metres.

    ``measurement_kind``: ``cross_section`` = one perpendicular cross-section in one frame (M08);
    ``profile_bin`` = robust aggregate of the cross-sections in one chainage bin. Monocular widths take their
    metric scale from the calibrated mount height (``scale_source``); relative/learned monocular depth is never a
    metric source. Fields after ``evidence`` were added in 0.1.0 as optional (absent = unknown)."""

    contract: Literal["margatlas.WidthSample"] = "margatlas.WidthSample"
    contract_version: V = CONTRACT_VERSION
    width_sample_id: IdOf("wid")
    survey_id: SurveyId
    road_segment_id: IdOf("rseg")
    chainage_m: float = Field(ge=0)
    t_mono_ns: MonoNs
    position: PointGeometry | None
    width_m: float | None = Field(default=None, gt=0, le=60)
    width_uncertainty: Uncertainty | None = None
    width_unavailable_reason: str | None = None
    method: Literal["monocular_ground_plane", "manual_measurement", "other"]
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence
    measurement_kind: Literal["cross_section", "profile_bin"] = "cross_section"
    rejection_code: str | None = Field(default=None, pattern=r"^[a-z_]+$", max_length=64)
    segment_id: IdOf("vseg") | None = Field(default=None, description="supporting video segment (cross_section)")
    frame_index: int | None = Field(default=None, ge=0, description="supporting frame (cross_section)")
    frames_used: int | None = Field(default=None, ge=0, description="distinct frames aggregated (profile_bin)")
    measurements_used: int | None = Field(default=None, ge=0, description="cross-sections aggregated (profile_bin)")
    device_calibration_id: IdOf("cal") | None = None
    mount_calibration_id: IdOf("cal") | None = None
    scale_source: Literal["calibrated_mount_height", "physical_measurement", "none"] | None = None
    orientation_source: Literal["mount_static", "mount_plus_imu"] | None = None
    camera_pitch_deg: float | None = Field(default=None, ge=-90, le=90, description="pitch vs road used (frame)")
    camera_roll_deg: float | None = Field(default=None, ge=-90, le=90, description="roll vs road used (frame)")
    station_forward_m: float | None = Field(default=None, gt=0, description="cross-section distance ahead of camera")
    confidence: float | None = Field(
        default=None, ge=0, le=1, description="heuristic ranking score (segmentation x uncertainty), not a probability"
    )
    surface_width_m: float | None = Field(default=None, gt=0, le=60, description="paved surface incl. paved shoulders")
    shoulder_status: Literal["paved_shoulder_detected", "no_paved_shoulder", "not_determined"] | None = None
    shoulder_left_m: float | None = Field(default=None, ge=0, le=10)
    shoulder_right_m: float | None = Field(default=None, ge=0, le=10)
    edge_source_left: Literal["edge_marking", "surface_boundary"] | None = None
    edge_source_right: Literal["edge_marking", "surface_boundary"] | None = None
    sigma_components_m: dict[str, float] | None = Field(
        default=None, description="1-sigma width components, e.g. edge_px, segmentation, mount_static, attitude_dynamic"
    )

    @model_validator(mode="after")
    def _w(self) -> WidthSample:
        _nullable_measure(self.width_m, self.width_uncertainty, self.width_unavailable_reason, Unit.m, "width")
        if (
            self.method == "monocular_ground_plane"
            and self.width_m is not None
            and QualityFlag.MOUNT_UNCALIBRATED in self.quality_flags
        ):
            raise ValueError("monocular width needs a calibrated mount; report null with a reason instead")
        if self.method == "monocular_ground_plane" and self.width_m is not None and self.scale_source is not None:
            if self.scale_source != "calibrated_mount_height":
                raise ValueError("monocular width must take its scale from the calibrated mount height")
        if self.width_m is not None and self.rejection_code is not None:
            raise ValueError("rejection_code given for a valid width")
        if self.measurement_kind == "cross_section" and (self.frames_used is not None):
            raise ValueError("frames_used is for profile_bin records")
        if self.measurement_kind == "profile_bin" and self.frame_index is not None:
            raise ValueError("profile_bin records have no single supporting frame")
        if self.surface_width_m is not None and self.width_m is not None and self.surface_width_m < self.width_m - 1e-6:
            raise ValueError("surface width (incl. paved shoulders) cannot be smaller than carriageway width")
        if self.shoulder_status != "paved_shoulder_detected" and (self.shoulder_left_m or self.shoulder_right_m):
            raise ValueError("shoulder widths given without a detected paved shoulder")
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


class DetectionCategory(StrEnum):
    defect = "defect"
    asset = "asset"
    other = "other"


class VisualDetection(Contract):
    """One detector output on one decoded frame. ``score`` is the raw model score, not a calibrated
    probability unless provenance points to a calibration report."""

    contract: Literal["margatlas.VisualDetection"] = "margatlas.VisualDetection"
    contract_version: V = CONTRACT_VERSION
    detection_id: IdOf("det")
    survey_id: SurveyId
    segment_id: IdOf("vseg")
    frame_index: int = Field(ge=0)
    t_mono_ns: MonoNs | None
    category: DetectionCategory
    class_label: str = Field(min_length=1)
    bbox_px: tuple[float, float, float, float]
    score: float = Field(ge=0, le=1)
    track_id: IdOf("trk") | None = None
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _d(self) -> VisualDetection:
        x0, y0, x1, y1 = self.bbox_px
        if min(self.bbox_px) < 0 or x1 <= x0 or y1 <= y0:
            raise ValueError("bbox_px must be [x_min, y_min, x_max, y_max] with positive area")
        if self.provenance.data_status is DataStatus.inferred and self.provenance.model is None:
            raise ValueError("an inferred detection must name its model (provenance.model)")
        if (
            self.provenance.model is not None
            and self.provenance.model.validated_metrics_ref is None
            and QualityFlag.MODEL_UNVALIDATED not in self.quality_flags
        ):
            raise ValueError("model has no validated metrics: add quality flag MODEL_UNVALIDATED")
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


class AssetClass(StrEnum):
    streetlight = "streetlight"
    bus_stop = "bus_stop"
    culvert = "culvert"
    drain = "drain"  # drainage channel / roadside drain
    signboard = "signboard"
    milestone = "milestone"
    guardrail = "guardrail"
    pedestrian_crossing = "pedestrian_crossing"
    footpath = "footpath"
    road_shoulder = "road_shoulder"
    other = "other"


class AssetObservation(Contract):
    """A road asset fused from one or more detections. Location may be null when it cannot be
    geolocated with stated uncertainty."""

    contract: Literal["margatlas.AssetObservation"] = "margatlas.AssetObservation"
    contract_version: V = CONTRACT_VERSION
    asset_observation_id: IdOf("ast")
    survey_id: SurveyId
    asset_class: AssetClass
    position: PointGeometry | None
    position_uncertainty: Uncertainty | None = None
    position_unavailable_reason: str | None = None
    geolocation_method: Literal["offset_triangulation", "camera_position_fallback", "manual", "none"]
    side_of_road: Literal["left", "right", "overhead", "unknown"] = "unknown"
    detection_ids: list[IdOf("det")] = Field(min_length=1)
    review_status: ReviewStatus = ReviewStatus.unreviewed
    classification_status: Literal["confirmed", "uncertain", "unsupported"] = Field(
        default="uncertain",
        description="confirmed = engineer-verified; uncertain = automatic, category has a validated detector but this "
        "observation is unreviewed; unsupported = no validated detector for this category (cannot be trusted as classified)",
    )
    confidence: float | None = Field(default=None, ge=0, le=1, description="raw detector score (uncalibrated)")
    segment_id: IdOf("vseg") | None = None
    frame_index: int | None = Field(default=None, ge=0)
    t_mono_ns: MonoNs | None = None
    bbox_px: tuple[float, float, float, float] | None = None
    mask_polygon_px: list[tuple[float, float]] | None = Field(default=None, min_length=3)
    operational_status: Literal["not_assessed"] | None = Field(
        default=None,
        description="streetlights: always 'not_assessed' - operation cannot be inferred from daytime imagery",
    )
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence

    @model_validator(mode="after")
    def _a(self) -> AssetObservation:
        reviewed = self.review_status in (ReviewStatus.confirmed, ReviewStatus.corrected)
        if (self.classification_status == "confirmed") != reviewed:
            raise ValueError("classification_status 'confirmed' iff review_status is confirmed/corrected")
        if self.asset_class is AssetClass.streetlight and self.operational_status != "not_assessed":
            raise ValueError("streetlight observations must set operational_status 'not_assessed'")
        if self.asset_class is not AssetClass.streetlight and self.operational_status is not None:
            raise ValueError("operational_status applies to streetlights only")
        if self.bbox_px is not None:
            x0, y0, x1, y1 = self.bbox_px
            if min(self.bbox_px) < 0 or x1 <= x0 or y1 <= y0:
                raise ValueError("bbox_px must be [x_min, y_min, x_max, y_max] with positive area")
        if self.mask_polygon_px is not None and min(min(pt) for pt in self.mask_polygon_px) < 0:
            raise ValueError("mask polygon coordinates must be non-negative pixels")
        if self.frame_index is not None and self.segment_id is None:
            raise ValueError("frame_index requires segment_id")
        if self.position is None:
            if not self.position_unavailable_reason or self.geolocation_method != "none":
                raise ValueError("null position needs position_unavailable_reason and geolocation_method 'none'")
        else:
            if self.position_uncertainty is None:
                raise ValueError("position requires position_uncertainty")
            require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        if len(set(self.detection_ids)) != len(self.detection_ids):
            raise ValueError("duplicate detection_ids")
        _review_consistency(self.review_status, self.provenance)
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


def _review_consistency(status: ReviewStatus, prov: Provenance) -> None:
    if status in (ReviewStatus.confirmed, ReviewStatus.corrected) and not prov.review_event_ids:
        raise ValueError(f"review_status '{status.value}' requires provenance.review_event_ids")


class PriorityFactor(Contract):
    """One additive term of an explainable review-priority score."""

    factor: str
    value: float | str | None
    unit: str | None = None
    weight: float
    contribution: float
    rationale: str


class HazardRecord(Contract):
    """A location flagged for engineer review. ``review_priority`` orders the review queue; it is not
    an engineering risk rating or a decision - engineers make final decisions via ReviewEvents."""

    contract: Literal["margatlas.HazardRecord"] = "margatlas.HazardRecord"
    contract_version: V = CONTRACT_VERSION
    hazard_id: IdOf("hzd")
    survey_id: SurveyId
    hazard_type: str = Field(min_length=1, description="e.g. 'pothole', 'missing_signboard', 'width_restriction'")
    position: PointGeometry | None
    position_uncertainty: Uncertainty | None = None
    chainage_m: float | None = Field(default=None, ge=0)
    review_priority_score: float = Field(ge=0, le=100)
    review_priority_level: Literal["P1", "P2", "P3", "P4"]
    priority_factors: list[PriorityFactor] = Field(min_length=1)
    source_record_ids: list[AnyId] = Field(min_length=1)
    review_status: ReviewStatus = ReviewStatus.unreviewed
    provenance: Provenance
    quality_flags: QualityFlags
    evidence: Evidence
    # ---- M12 additions (optional in 0.1.0; absent = not produced by the multimodal fusion)
    detection_confidence: float | None = Field(
        default=None, ge=0, le=1, description="belief that the hazard exists (evidence fusion); NOT position accuracy"
    )
    confidence_components: dict[str, float] | None = Field(
        default=None, description="log-odds contributions per evidence source (prior + weighted log LRs)"
    )
    evidence_status: (
        Literal["multimodal_agreement", "camera_only", "imu_only", "geometry_only", "conflicting"] | None
    ) = None
    modalities_available: list[Literal["camera", "imu", "geometry"]] | None = None
    modalities_used: list[Literal["camera", "imu", "geometry"]] | None = None
    position_status: Literal["object_position", "vehicle_position", "unresolved"] | None = None
    expected_traversal_probability: float | None = Field(
        default=None, ge=0, le=1, description="probability that a wheel passed over the object (lateral offset)"
    )
    passage_delay_s: float | None = Field(default=None, description="vehicle passage time minus first camera view")
    conflicts: list[str] | None = None
    fusion_explanation: list[str] | None = None
    road_width_m: float | None = Field(default=None, gt=0, description="M08 carriageway width at the chainage")

    @model_validator(mode="after")
    def _h(self) -> HazardRecord:
        total = sum(f.contribution for f in self.priority_factors)
        if abs(total - self.review_priority_score) > 0.01:
            raise ValueError(f"priority factor contributions sum to {total:.2f}, score is {self.review_priority_score}")
        if self.position is not None:
            if self.position_uncertainty is None:
                raise ValueError("position requires position_uncertainty")
            require_unit(self.position_uncertainty, Unit.m, "position_uncertainty")
        if (
            self.modalities_used
            and self.modalities_available
            and not set(self.modalities_used) <= set(self.modalities_available)
        ):
            raise ValueError("modalities_used must be a subset of modalities_available")
        if self.position_status == "unresolved" and self.position is not None:
            raise ValueError("position_status unresolved but a position is given")
        if self.evidence_status == "conflicting" and not self.conflicts:
            raise ValueError("conflicting evidence must list the conflicts")
        _review_consistency(self.review_status, self.provenance)
        _no_synthetic_mismatch(self.provenance, self.quality_flags)
        return self


class ReviewEvent(Contract):
    """Append-only engineer action on a record. Records are never edited in place: the review log is
    replayed on top of the immutable inferred records."""

    contract: Literal["margatlas.ReviewEvent"] = "margatlas.ReviewEvent"
    contract_version: V = CONTRACT_VERSION
    review_event_id: IdOf("rev")
    target_id: AnyId
    target_contract: Literal[
        "margatlas.HazardRecord",
        "margatlas.AssetObservation",
        "margatlas.VisualDetection",
        "margatlas.WidthSample",
        "margatlas.RoadSegment",
        "margatlas.NarrowRoadSection",
        "margatlas.DefectObservation",
        "margatlas.ObjectTrack",
        "margatlas.ObjectLocation",
        "margatlas.HazardAssessment",
        "margatlas.InterventionRecommendation",
    ]
    reviewer_id: str = Field(min_length=1, max_length=64, description="pseudonymous reviewer code")
    reviewer_role: Literal["engineer", "analyst"]
    action: Literal["confirm", "reject", "correct", "request_evidence", "comment"]
    previous_status: ReviewStatus
    new_status: ReviewStatus
    corrections: dict[str, object] | None = None
    comment: str | None = Field(default=None, max_length=4000)
    reviewed_utc: UtcDatetime
    supersedes_review_event_id: IdOf("rev") | None = None

    @model_validator(mode="after")
    def _r(self) -> ReviewEvent:
        expected = {
            "confirm": ReviewStatus.confirmed,
            "reject": ReviewStatus.rejected,
            "correct": ReviewStatus.corrected,
            "request_evidence": ReviewStatus.needs_more_evidence,
        }
        if self.action in expected and self.new_status is not expected[self.action]:
            raise ValueError(f"action '{self.action}' must set new_status '{expected[self.action].value}'")
        if self.action == "comment" and self.new_status is not self.previous_status:
            raise ValueError("a comment must not change status")
        if self.action == "correct" and not self.corrections:
            raise ValueError("action 'correct' requires corrections")
        if self.action in ("confirm", "reject", "correct") and self.reviewer_role != "engineer":
            raise ValueError("only an engineer may confirm, reject or correct")
        return self


class RunRecord(Contract):
    """Written as run.json by every processing run so it can be reproduced."""

    contract: Literal["margatlas.RunRecord"] = "margatlas.RunRecord"
    contract_version: V = CONTRACT_VERSION
    run_id: RunId
    module: str
    module_version: str
    code_revision: str | None = Field(description="git commit (+ '-dirty'); null outside a repository")
    parameters: dict[str, object]
    parameters_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    inputs: dict[str, str] = Field(description="input path -> SHA-256")
    outputs: dict[str, str] = Field(default_factory=dict)
    environment: dict[str, str]
    random_seed: int | None = None
    started_utc: UtcDatetime
    ended_utc: UtcDatetime | None = None
    status: Literal["running", "succeeded", "failed"]
