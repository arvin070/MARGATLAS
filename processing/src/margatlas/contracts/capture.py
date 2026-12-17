"""Capture-side contracts: what the Android app writes into a survey package.

Package layout (v0.1)::

    <survey_id>/
      manifest.json                 SurveyManifest
      calibration.json              DeviceCalibration (optional)
      events.csv                    SessionEvent rows
      gnss.csv                      GNSSSample rows
      imu.csv                       IMUSample rows
      video/seg_000.mp4             encoded video (optional)
      video/seg_000_camera_ts.csv   CameraFrameTimestamp rows (timing anchors from the camera HAL)

``FramePTS`` rows (frame index -> container PTS -> monotonic time) are derived on the laptop
during ingest (ffprobe + mapping) and are *inferred*, never written by the phone.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .common import (
    CONTRACT_VERSION,
    Contract,
    IdOf,
    Lat,
    Lon,
    MonoNsLax,
    RelPath,
    SurveyId,
    UtcDatetime,
)

SHA256 = Field(pattern=r"^[0-9a-f]{64}$")


class FileRole(StrEnum):
    events = "events"
    gnss = "gnss"
    imu = "imu"
    video = "video"
    camera_timestamps = "camera_timestamps"
    calibration = "calibration"


SINGLETON_ROLES = frozenset({FileRole.events, FileRole.gnss, FileRole.imu, FileRole.calibration})
REQUIRED_ROLES = frozenset({FileRole.events, FileRole.gnss, FileRole.imu})


class FileEntry(Contract):
    role: FileRole
    path: RelPath
    sha256: str = SHA256
    size_bytes: int = Field(ge=0)


# --------------------------------------------------------------------------- calibration


class CameraIntrinsics(Contract):
    width_px: int = Field(gt=0, description="image size these intrinsics apply to")
    height_px: int = Field(gt=0)
    fx_px: float = Field(gt=0)
    fy_px: float = Field(gt=0)
    cx_px: float = Field(ge=0)
    cy_px: float = Field(ge=0)
    distortion_model: Literal["none", "brown_conrady_k1k2p1p2k3"] = "none"
    distortion: list[float] | None = Field(default=None, min_length=5, max_length=5)
    source: Literal["checkerboard_calibration", "camera2_lens_intrinsic_calibration", "nominal_fov"]
    reprojection_rms_px: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _c(self) -> CameraIntrinsics:
        if not (0 <= self.cx_px <= self.width_px and 0 <= self.cy_px <= self.height_px):
            raise ValueError("principal point must lie inside the image")
        if (self.distortion_model == "none") != (self.distortion is None):
            raise ValueError("distortion coefficients required iff distortion_model is not 'none'")
        if self.source == "checkerboard_calibration" and self.reprojection_rms_px is None:
            raise ValueError("checkerboard calibration must report reprojection_rms_px")
        return self


class DeviceCalibration(Contract):
    """Per device + camera + resolution calibration, referenced by ``calibration_id``.

    Camera frame: OpenCV convention (x right, y down, z forward along the optical axis).
    Device/IMU frame: Android sensor frame (x right, y up, z out of screen, natural orientation).
    ``R_device_from_camera`` rotates camera-frame vectors into the device frame (row-major 3x3).
    """

    contract: Literal["margatlas.DeviceCalibration"] = "margatlas.DeviceCalibration"
    contract_version: Literal["0.1.0"] = CONTRACT_VERSION
    calibration_id: IdOf("cal")
    device_manufacturer: str
    device_model: str
    camera_id: str
    intrinsics: CameraIntrinsics
    R_device_from_camera: tuple[float, float, float, float, float, float, float, float, float] | None = None
    imu_camera_time_offset_ns: int | None = Field(
        default=None, description="t_camera = t_imu + offset; null when not estimated"
    )
    calibrated_utc: UtcDatetime
    method_notes: str | None = None


# --------------------------------------------------------------------------- manifest


class DeviceInfo(Contract):
    manufacturer: str
    model: str
    android_sdk_int: int | None = Field(default=None, ge=24)
    capture_app_version: str
    camera_timestamp_source: Literal["realtime", "unknown"] = Field(
        description="Camera2 SENSOR_INFO_TIMESTAMP_SOURCE. 'realtime' = same clock as elapsedRealtimeNanos"
    )
    measured_rates_hz: dict[str, float | None] = Field(
        default_factory=dict, description="rates measured on device during this session, e.g. {'gyroscope': 98.7}"
    )


class Mount(Contract):
    """Camera mount relative to the vehicle. Vehicle frame: x forward, y left, z up; origin on the
    ground below the camera. Angles describe the camera optical axis in that frame."""

    vehicle_class: Literal["two_wheeler", "car", "other"]
    mount_type: str
    secured_hands_free: bool
    camera_height_m: float | None = Field(default=None, ge=0.3, le=3.5)
    camera_height_method: Literal["measured_tape", "estimated", "unknown"]
    camera_lateral_offset_m: float | None = Field(default=None, ge=-2, le=2, description="+ = left of centreline")
    device_orientation: Literal["landscape", "portrait"]
    camera_pitch_deg: float | None = Field(default=None, ge=-45, le=45)
    camera_roll_deg: float | None = Field(default=None, ge=-45, le=45)
    orientation_method: Literal["imu_gravity_at_rest", "measured", "unknown"]

    @model_validator(mode="after")
    def _m(self) -> Mount:
        if (self.camera_height_method == "unknown") != (self.camera_height_m is None):
            raise ValueError("camera_height_m must be null iff camera_height_method is 'unknown'")
        if self.orientation_method == "unknown" and (
            self.camera_pitch_deg is not None or self.camera_roll_deg is not None
        ):
            raise ValueError("camera angles must be null when orientation_method is 'unknown'")
        return self


class Privacy(Contract):
    contains_unredacted_imagery: bool
    redaction_status: Literal["none", "partial", "complete"]
    sharing_scope: Literal["local_only", "project_team"] = "local_only"


class SyntheticInfo(Contract):
    generator: str
    generator_version: str
    seed: int
    disclaimer: Literal["SYNTHETIC DATA - generated by software for testing; not a field measurement."] = (
        "SYNTHETIC DATA - generated by software for testing; not a field measurement."
    )


class PtsMapping(Contract):
    """How encoded-video presentation timestamps map to the monotonic sensor clock.

    CameraX ``Recorder`` does not expose a per-encoded-frame sensor timestamp, so the phone records
    camera HAL ``SENSOR_TIMESTAMP`` values (CaptureResult) as anchors and the ingest step estimates
    ``t_mono_ns = t_mono_at_pts0_ns + pts_ns``. The uncertainty must be stated, not assumed zero.
    """

    method: Literal["per_frame_sensor_timestamp", "anchor_offset_estimate", "recording_event_only", "unknown"]
    t_mono_at_pts0_ns: int | None = Field(default=None, ge=0)
    uncertainty_ns: int | None = Field(default=None, ge=0)
    notes: str | None = None

    @model_validator(mode="after")
    def _u(self) -> PtsMapping:
        if self.method != "unknown" and self.t_mono_at_pts0_ns is not None and self.uncertainty_ns is None:
            raise ValueError("an estimated PTS mapping must state uncertainty_ns")
        if self.method == "per_frame_sensor_timestamp" and self.uncertainty_ns is None:
            raise ValueError("per-frame mapping must still state uncertainty_ns (e.g. exposure/readout)")
        return self


class VideoSegment(Contract):
    segment_id: IdOf("vseg")
    video_path: RelPath
    camera_timestamps_path: RelPath | None = None
    codec: str
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    nominal_fps: float = Field(gt=0, le=240)
    rotation_deg: Literal[0, 90, 180, 270] = 0
    t_mono_start_ns: int = Field(ge=0, description="recording start event time (VideoRecordEvent.Start)")
    t_mono_end_ns: int = Field(ge=0)
    pts_mapping: PtsMapping
    calibration_id: IdOf("cal") | None = None

    @model_validator(mode="after")
    def _v(self) -> VideoSegment:
        if self.t_mono_end_ns <= self.t_mono_start_ns:
            raise ValueError("t_mono_end_ns must be after t_mono_start_ns")
        return self


class Capture(Contract):
    started_utc: UtcDatetime
    ended_utc: UtcDatetime
    session_state: Literal["complete", "partial_interrupted", "partial_low_storage", "partial_error"]
    operator_id: str | None = Field(default=None, max_length=64, description="pseudonymous code only")
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _o(self) -> Capture:
        if self.ended_utc <= self.started_utc:
            raise ValueError("ended_utc must be after started_utc")
        return self


class SurveyManifest(Contract):
    contract: Literal["margatlas.SurveyManifest"] = "margatlas.SurveyManifest"
    contract_version: str = Field(pattern=r"^0\.1\.\d+$", description="this reader accepts 0.1.x")
    survey_id: SurveyId
    data_status: Literal["recorded", "synthetic"]
    synthetic: SyntheticInfo | None = None
    created_utc: UtcDatetime
    time_base: Literal["android_elapsed_realtime_ns"] = "android_elapsed_realtime_ns"
    device: DeviceInfo
    calibration_id: IdOf("cal") | None = None
    mount: Mount
    privacy: Privacy
    capture: Capture
    video_segments: list[VideoSegment] = Field(default_factory=list)
    files: list[FileEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistency(self) -> SurveyManifest:
        if (self.data_status == "synthetic") != (self.synthetic is not None):
            raise ValueError("'synthetic' block is required for synthetic packages and forbidden for recorded ones")
        paths = [f.path for f in self.files]
        dup_paths = sorted({p for p in paths if paths.count(p) > 1})
        if dup_paths:
            raise ValueError(f"duplicate file paths: {dup_paths}")
        roles = [f.role for f in self.files]
        dup_roles = sorted({r.value for r in roles if r in SINGLETON_ROLES and roles.count(r) > 1})
        if dup_roles:
            raise ValueError(f"duplicate singleton file roles: {dup_roles}")
        missing = REQUIRED_ROLES - set(roles)
        if missing:
            raise ValueError(f"missing required file roles: {sorted(r.value for r in missing)}")
        seg_ids = [s.segment_id for s in self.video_segments]
        dup_ids = sorted({s for s in seg_ids if seg_ids.count(s) > 1})
        if dup_ids:
            raise ValueError(f"duplicate video segment ids: {dup_ids}")
        by_path = {f.path: f.role for f in self.files}
        for s in self.video_segments:
            if by_path.get(s.video_path) is not FileRole.video:
                raise ValueError(f"segment {s.segment_id}: video_path not listed as a 'video' file")
            if s.camera_timestamps_path and by_path.get(s.camera_timestamps_path) is not FileRole.camera_timestamps:
                raise ValueError(f"segment {s.segment_id}: camera_timestamps_path not listed as 'camera_timestamps'")
        listed_videos = {f.path for f in self.files if f.role is FileRole.video}
        if listed_videos - {s.video_path for s in self.video_segments}:
            raise ValueError("every video file must be described by a video segment")
        if self.calibration_id is not None and FileRole.calibration not in roles:
            raise ValueError("calibration_id given but no calibration.json file listed")
        return self

    def file(self, role: FileRole) -> FileEntry | None:
        return next((f for f in self.files if f.role is role), None)


# --------------------------------------------------------------------------- stream rows (CSV)


class GNSSSample(Contract):
    """One android.location.Location fix. CSV row in gnss.csv (column order = field order)."""

    t_mono_ns: MonoNsLax = Field(description="Location.getElapsedRealtimeNanos()")
    utc_time_ms: int = Field(
        ge=946684800000, description="Location.getTime(), ms since Unix epoch (UTC); >= 2000-01-01"
    )
    lat_deg: Lat
    lon_deg: Lon
    alt_wgs84_m: float | None = Field(default=None, ge=-500, le=9000)
    h_acc_m: float | None = Field(default=None, gt=0, le=10000, description="68% horizontal radius")
    v_acc_m: float | None = Field(default=None, gt=0, le=10000)
    speed_mps: float | None = Field(default=None, ge=0, le=90)
    speed_acc_mps: float | None = Field(default=None, gt=0, le=90)
    bearing_deg: float | None = Field(default=None, ge=0, lt=360, description="clockwise from true north")
    bearing_acc_deg: float | None = Field(default=None, gt=0, le=180)
    provider: Literal["gps", "fused", "network", "unknown"]
    is_mock: bool = Field(description="Location.isMock(); mock/emulator fixes are never field data")


IMU_UNITS = {"accelerometer": "m/s^2", "gyroscope": "rad/s"}


class IMUSample(Contract):
    """One SensorEvent in the Android device frame. accelerometer in m/s^2, gyroscope in rad/s."""

    t_mono_ns: MonoNsLax = Field(description="SensorEvent.timestamp (elapsedRealtimeNanos base)")
    sensor: Literal["accelerometer", "gyroscope"]
    x: float
    y: float
    z: float
    accuracy: int | None = Field(default=None, ge=0, le=3)

    @model_validator(mode="after")
    def _plausible(self) -> IMUSample:
        # Physical plausibility catches unit mistakes (e.g. deg/s gyro, g-units accel, mg).
        mag = (self.x**2 + self.y**2 + self.z**2) ** 0.5
        if self.sensor == "accelerometer" and mag > 160:  # ~16 g phone full-scale
            raise ValueError(f"accelerometer magnitude {mag:.1f} exceeds 160 m/s^2 - wrong unit (mg?)")
        if self.sensor == "gyroscope" and mag > 35:  # ~2000 deg/s full-scale
            raise ValueError(f"gyroscope magnitude {mag:.1f} exceeds 35 rad/s - degrees/s instead of rad/s?")
        return self


class SessionEvent(Contract):
    t_mono_ns: MonoNsLax
    event: Literal[
        "preflight_passed",
        "recording_start",
        "recording_stop",
        "video_segment_start",
        "video_segment_end",
        "gnss_lost",
        "gnss_restored",
        "sensor_unavailable",
        "thermal_warning",
        "storage_low",
        "interrupted",
        "camera_error",
        "resumed",
    ]
    detail: str | None = Field(default=None, max_length=500)


class CameraFrameTimestamp(Contract):
    """Camera HAL timing anchor (Camera2 CaptureResult via CameraX interop), not an encoded-frame PTS."""

    frame_number: int = Field(ge=0, description="CaptureResult.getFrameNumber()")
    t_sensor_ns: MonoNsLax = Field(description="CaptureResult.SENSOR_TIMESTAMP (start of exposure)")
    exposure_ns: int | None = Field(default=None, ge=0)
    rolling_shutter_skew_ns: int | None = Field(default=None, ge=0)


class FramePTS(Contract):
    """Ingest-derived mapping for one encoded frame (inferred; see PtsMapping)."""

    segment_id: IdOf("vseg")
    frame_index: int = Field(ge=0)
    pts_ns: int = Field(ge=0, description="container presentation time from segment start")
    t_mono_ns: int | None = Field(default=None, ge=0)
    t_mono_uncertainty_ns: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _f(self) -> FramePTS:
        if self.t_mono_ns is not None and self.t_mono_uncertainty_ns is None:
            raise ValueError("t_mono_ns needs t_mono_uncertainty_ns (the mapping is an estimate)")
        return self


CSV_STREAMS: dict[FileRole, type[Contract]] = {
    FileRole.gnss: GNSSSample,
    FileRole.imu: IMUSample,
    FileRole.events: SessionEvent,
    FileRole.camera_timestamps: CameraFrameTimestamp,
}


def csv_header(model: type[Contract]) -> list[str]:
    return list(model.model_fields)
