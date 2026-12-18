"""M05 calibration contracts (v0.1.0). Intrinsics use the existing DeviceCalibration contract."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .common import Contract, IdOf, UtcDatetime

V = Literal["0.1.0"]


class IntrinsicsReport(Contract):
    contract: Literal["margatlas.IntrinsicsReport"] = "margatlas.IntrinsicsReport"
    contract_version: V = "0.1.0"
    calibration_id: IdOf("cal")
    source: Literal["images", "video"]
    board: dict[str, float]
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    rms_px: float = Field(ge=0)
    per_view_rms_px: dict[str, float]
    views_used: int = Field(ge=0)
    views_rejected: list[str]
    coverage_fraction: float = Field(ge=0, le=1)
    std_intrinsics: dict[str, float]
    grade: Literal["good", "acceptable", "poor"]
    grade_reasons: list[str]
    input_sha256: dict[str, str]


class ScaleCheckResult(Contract):
    square_m: float = Field(gt=0)
    measured_mean_m: float = Field(gt=0)
    error_mean_pct: float
    error_max_pct: float = Field(ge=0)
    pairs: int = Field(ge=1)
    passed: bool
    method: str = "adjacent checkerboard corners on the road projected with this mount calibration"


class MountCalibration(Contract):
    """Camera mount relative to the vehicle/road plane. Vehicle frame: x forward, y left, z up, origin on the
    road below the camera. Angles: see docs/CALIBRATION.md (pitch + nose up; roll + world-up to image-right)."""

    contract: Literal["margatlas.MountCalibration"] = "margatlas.MountCalibration"
    contract_version: V = "0.1.0"
    calibration_id: IdOf("cal")
    device_calibration_id: IdOf("cal") | None
    display_rotation_deg: Literal[0, 90, 180, 270]
    height_m: float | None = Field(ge=0.2, le=4.0)
    sigma_height_m: float | None = Field(default=None, ge=0)
    height_method: Literal["measured_tape", "ground_board_pnp", "tape_checked_by_pnp", "unknown"]
    pitch_deg: float | None = Field(ge=-45, le=45)
    roll_deg: float | None = Field(ge=-45, le=45)
    yaw_deg: float | None = Field(default=None, ge=-45, le=45)
    sigma_pitch_deg: float | None = Field(default=None, ge=0)
    sigma_roll_deg: float | None = Field(default=None, ge=0)
    orientation_method: Literal["ground_board_pnp", "imu_gravity_at_rest", "unknown"]
    lateral_offset_m: float = Field(default=0.0, ge=-2, le=2)
    R_vehicle_from_camera: list[float] | None = Field(default=None, min_length=9, max_length=9)
    reference_gravity_pitch_deg: float | None = Field(
        default=None, description="IMU camera pitch vs gravity at calibration"
    )
    reference_gravity_roll_deg: float | None = None
    ground_pnp_rms_px: float | None = Field(default=None, ge=0)
    tape_minus_pnp_height_m: float | None = None
    imu_minus_pnp_pitch_deg: float | None = None
    scale_check: ScaleCheckResult | None = None
    scale_verified: bool
    grade: Literal["good", "acceptable", "poor"]
    grade_reasons: list[str]
    calibrated_utc: UtcDatetime
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _m(self) -> MountCalibration:
        if (self.height_method == "unknown") != (self.height_m is None):
            raise ValueError("height_m must be null iff height_method is 'unknown'")
        if (self.orientation_method == "unknown") != (self.pitch_deg is None or self.roll_deg is None):
            raise ValueError("pitch/roll must be null iff orientation_method is 'unknown'")
        if self.scale_verified and (self.scale_check is None or not self.scale_check.passed):
            raise ValueError("scale_verified requires a passed scale_check")
        return self
