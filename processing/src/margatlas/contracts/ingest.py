"""M03 output contracts: timing synchronisation, frame/sensor association, frame quality, survey quality.

All are *inferred* products of a processing run (``run_id``) on one survey. New contracts introduced in
M03 start at version 0.1.0; existing contracts are unchanged (additive change, see docs/CONTRACTS.md §1).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import Contract, IdOf, QualityFlag, RunId, SurveyId

V = Literal["0.1.0"]

SyncStatus = Literal[
    "anchor_verified",  # camera anchors uniquely determine the PTS offset (irregular gaps matched)
    "anchor_ambiguous",  # anchors fit, but several whole-frame offsets fit equally well; uncertainty covers them
    "event_only",  # no usable anchors: offset from the recording-start event / manifest only
    "unknown",  # nothing usable; per-frame monotonic times are not provided
]


class SyncEstimate(Contract):
    """Estimated mapping ``t_mono_ns = t0_ns + (1 + drift_ppm*1e-6) * pts_ns`` for one video segment."""

    contract: Literal["margatlas.SyncEstimate"] = "margatlas.SyncEstimate"
    contract_version: V = "0.1.0"
    survey_id: SurveyId
    segment_id: IdOf("vseg")
    run_id: RunId
    status: SyncStatus
    t0_ns: int | None = Field(ge=0)
    drift_ppm: float | None = None
    drift_ppm_uncertainty: float | None = Field(default=None, ge=0)
    uncertainty_ns: int | None = Field(ge=0, description="bound on |t_mono error| of a frame time (all sources)")
    residual_p95_ns: int | None = Field(default=None, ge=0)
    matched_frames: int = Field(ge=0)
    encoded_frames: int = Field(ge=0)
    camera_anchors: int = Field(ge=0)
    indistinguishable_offsets: int = Field(ge=0, description="whole-frame offsets fitting as well as the chosen one")
    manifest_t0_ns: int | None = None
    manifest_uncertainty_ns: int | None = None
    manifest_disagreement_ns: int | None = Field(
        default=None, description="t0_ns - manifest t0; flagged if larger than the manifest's stated uncertainty"
    )
    camera_timestamp_source: Literal["realtime", "unknown"]
    method: str
    quality_flags: list[QualityFlag] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _s(self) -> SyncEstimate:
        if self.status == "unknown" and (self.t0_ns is not None or self.uncertainty_ns is not None):
            raise ValueError("status 'unknown' must not carry t0_ns/uncertainty_ns")
        if self.status != "unknown" and (self.t0_ns is None or self.uncertainty_ns is None):
            raise ValueError("a sync estimate needs t0_ns and uncertainty_ns")
        if QualityFlag.FRAME_TIME_ESTIMATED not in self.quality_flags and self.status != "unknown":
            raise ValueError("frame times from a sync estimate must carry FRAME_TIME_ESTIMATED")
        return self


class ClockModel(Contract):
    """GNSS UTC vs device monotonic clock: ``utc_ns = offset_ns + (1 + drift_ppm*1e-6) * (t_mono_ns - ref_mono_ns)``."""

    contract: Literal["margatlas.ClockModel"] = "margatlas.ClockModel"
    contract_version: V = "0.1.0"
    survey_id: SurveyId
    run_id: RunId
    ref_mono_ns: int | None
    offset_ns: int | None
    drift_ppm: float | None
    drift_ppm_uncertainty: float | None = Field(default=None, ge=0)
    residual_p95_ns: int | None = Field(default=None, ge=0)
    fixes_used: int = Field(ge=0)
    status: Literal["estimated", "insufficient_data"]
    notes: list[str] = Field(default_factory=list)


class FrameAssociation(Contract):
    """One encoded frame associated with GNSS/IMU observations on the monotonic clock (JSONL row)."""

    segment_id: IdOf("vseg")
    frame_index: int = Field(ge=0, description="presentation-order index (sorted PTS)")
    pts_ns: int = Field(ge=0)
    t_mono_ns: int | None = Field(ge=0)
    t_mono_uncertainty_ns: int | None = Field(ge=0)
    gnss_status: Literal["interpolated", "nearest", "unavailable"]
    lat_deg: float | None = Field(default=None, ge=-90, le=90)
    lon_deg: float | None = Field(default=None, ge=-180, le=180)
    position_uncertainty_m: float | None = Field(default=None, ge=0)
    gnss_bracket_gap_s: float | None = Field(default=None, ge=0)
    speed_mps: float | None = Field(default=None, ge=0)
    gnss_unavailable_reason: str | None = None
    imu_status: Literal["ok", "sparse", "unavailable"]
    imu_window_ns: int | None = Field(default=None, ge=0)
    accel_samples: int = Field(ge=0)
    gyro_samples: int = Field(ge=0)
    accel_mag_mean_mps2: float | None = None
    accel_mag_std_mps2: float | None = Field(default=None, ge=0)
    gyro_mag_mean_rad_s: float | None = Field(default=None, ge=0)
    quality_flags: list[QualityFlag] = Field(default_factory=list)

    @model_validator(mode="after")
    def _a(self) -> FrameAssociation:
        has_pos = self.lat_deg is not None and self.lon_deg is not None
        if self.gnss_status == "unavailable":
            if has_pos or not self.gnss_unavailable_reason:
                raise ValueError("unavailable GNSS: no coordinates, reason required")
        elif not has_pos or self.position_uncertainty_m is None:
            raise ValueError("associated GNSS position needs lat, lon and position_uncertainty_m")
        if self.t_mono_ns is None and self.gnss_status != "unavailable":
            raise ValueError("no frame time: GNSS association impossible")
        return self


class FrameQuality(Contract):
    """Image-quality metrics for one extracted frame (JSONL row). Thresholds are provisional, not validated."""

    segment_id: IdOf("vseg")
    frame_index: int = Field(ge=0)
    t_mono_ns: int | None = Field(ge=0)
    image_path: str | None = Field(description="run-relative path of the extracted JPEG, null if not saved")
    image_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    laplacian_var: float = Field(ge=0, description="variance of Laplacian on a 640-px-wide grey image")
    sharpness_ratio: float = Field(ge=0, description="laplacian_var / intensity variance (contrast-normalised)")
    grey_std: float = Field(ge=0, description="intensity standard deviation; blur is not judged below min contrast")
    mean_luma: float = Field(ge=0, le=255)
    dark_fraction: float = Field(ge=0, le=1, description="fraction of pixels with luma < dark_luma_threshold")
    bright_fraction: float = Field(ge=0, le=1)
    quality_flags: list[QualityFlag] = Field(default_factory=list)


class SurveyQualityReport(Contract):
    contract: Literal["margatlas.SurveyQualityReport"] = "margatlas.SurveyQualityReport"
    contract_version: V = "0.1.0"
    survey_id: SurveyId
    run_id: RunId
    data_status: Literal["recorded", "synthetic"]
    grade: Literal["usable", "limited", "unusable"]
    grade_reasons: list[str]
    metrics: dict[str, object]
    validator_warnings: list[str]
    quality_flags: list[QualityFlag]
    thresholds: dict[str, float]
    disclaimer: str = (
        "Automated data-quality screening of the recording; not an engineering assessment of the road. "
        "Thresholds are provisional and not validated against field ground truth."
    )
