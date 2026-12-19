"""Shared contract primitives: IDs, time, coordinates, units, uncertainty, lineage, quality flags.

Rules (see docs/CONTRACTS.md for the full specification)
-------------------------------------------------------
* IDs: ``<prefix>_<26 Crockford-base32 chars>``. Session-level IDs are ULIDs (time ordered, random);
  derived-record IDs are deterministic: Crockford base32 of SHA-256 over (run_id, local key), so
  re-running the same run configuration reproduces the same IDs.
* Time: monotonic time is ``t_mono_ns`` (int, nanoseconds, Android ``elapsedRealtimeNanos`` clock of
  the capturing device, meaningful only within one survey). Wall-clock is timezone-aware UTC
  ``datetime`` (ISO-8601 with ``Z``) and used only for session metadata and anchors.
* Coordinates: WGS84 (EPSG:4326). Point/line coordinates are GeoJSON order **[lon, lat]**.
  Named scalar fields use ``lat_deg`` / ``lon_deg``. Metric work uses a projected local CRS
  (UTM, EPSG 326xx/327xx) recorded with every metric geometry.
* Units: SI, encoded in field names (``_m``, ``_s``, ``_ns``, ``_mps``, ``_deg``, ``_rad_s``, ``_px``).
* Nullability: unknown/unavailable is ``null`` - never 0, never an invented value - and quantities
  that can be unavailable carry an ``*_unavailable_reason`` when null.
"""

from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

CONTRACT_VERSION = "0.1.0"

# --------------------------------------------------------------------------- base


class Contract(BaseModel):
    """Base for every exchanged record: strict keys, immutable, no NaN/inf."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, use_enum_values=False)


# --------------------------------------------------------------------------- IDs

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_PREFIXES = {
    "svy": "survey session",
    "cal": "device calibration",
    "vseg": "video segment",
    "pose": "pose estimate",
    "rseg": "road segment",
    "wid": "width sample",
    "det": "visual detection",
    "ast": "asset observation",
    "hzd": "hazard record",
    "evd": "evidence reference",
    "rev": "review event",
    "run": "processing run",
    "trk": "track",
    "dfo": "defect observation (fused)",
    "nrs": "narrow road section",
    "wref": "width reference measurement (field)",
    "obs": "object track (survey-level observation, M09)",
    "xtc": "cross-track association candidate (M09 -> M10)",
    "loc": "object location (M10)",
    "dup": "spatial duplicate resolution (M10)",
    "oref": "object reference position (field)",
    "mev": "motion evidence event (M11)",
    "hza": "hazard assessment (M13)",
    "sgc": "segment condition indicators (M13)",
    "irec": "intervention recommendation (M13)",
}
ID_PATTERN = r"^(" + "|".join(sorted(ID_PREFIXES)) + r")_[0-9A-HJKMNP-TV-Z]{26}$"


def _b32(data: bytes, n: int = 26) -> str:
    num = int.from_bytes(data, "big")
    out = []
    for _ in range(n):
        out.append(CROCKFORD[num & 31])
        num >>= 5
    return "".join(reversed(out))


def new_id(prefix: str, *, t_ms: int | None = None) -> str:
    """ULID-style ID: 48-bit ms timestamp + 80 random bits."""
    if prefix not in ID_PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    t = int(time.time() * 1000) if t_ms is None else t_ms
    raw = t.to_bytes(6, "big") + os.urandom(10)
    return f"{prefix}_{_b32(raw)}"


def derived_id(prefix: str, run_id: str, *key: object) -> str:
    """Deterministic ID for a record produced by a run (reproducible re-runs)."""
    if prefix not in ID_PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    h = hashlib.sha256("\x1f".join([prefix, run_id, *map(str, key)]).encode()).digest()
    return f"{prefix}_{_b32(h[:17])}"


def IdOf(prefix: str):  # noqa: N802 - type factory
    """ID constrained to one prefix; the pattern is exported to JSON Schema (portable)."""
    if prefix not in ID_PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    return Annotated[
        str,
        Field(
            pattern=rf"^{prefix}_[0-9A-HJKMNP-TV-Z]{{26}}$",
            description=f"{ID_PREFIXES[prefix]} id: '{prefix}_' + 26 Crockford base32 chars",
        ),
    ]


# Package-relative POSIX path: segments of safe characters, none starting with '.', no leading '/'.
# Expressed as a regex so the rule is portable (JSON Schema) and blocks '..' / absolute paths.
REL_PATH_PATTERN = r"^[A-Za-z0-9_\-][A-Za-z0-9_.\-]*(/[A-Za-z0-9_\-][A-Za-z0-9_.\-]*)*$"
RelPath = Annotated[
    str,
    Field(pattern=REL_PATH_PATTERN, max_length=255, description="package-relative POSIX path; no '..', no leading '/'"),
]


AnyId = Annotated[str, Field(pattern=ID_PATTERN)]
SurveyId = IdOf("svy")
RunId = IdOf("run")

# --------------------------------------------------------------------------- time


def _aware_utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware UTC (e.g. '2026-12-18T04:30:00Z')")
    if v.utcoffset().total_seconds() != 0:
        raise ValueError("timestamp must be in UTC (offset +00:00 / 'Z')")
    return v


UtcDatetime = Annotated[datetime, AfterValidator(_aware_utc)]
MonoNs = Annotated[int, Field(ge=0, strict=True, description="Monotonic ns on the survey device clock")]
MonoNsLax = Annotated[int, Field(ge=0, description="Monotonic ns (lax: accepts numeric strings from CSV)")]

# --------------------------------------------------------------------------- coordinates

Lat = Annotated[float, Field(ge=-90, le=90)]
Lon = Annotated[float, Field(ge=-180, le=180)]


LonLat = Annotated[
    tuple[
        Annotated[float, Field(ge=-180, le=180, description="longitude, degrees (position 0)")],
        Annotated[float, Field(ge=-90, le=90, description="latitude, degrees (position 1)")],
    ],
    Field(description="GeoJSON position [lon, lat] in WGS84 (EPSG:4326)"),
]


class PointGeometry(Contract):
    type: Literal["Point"] = "Point"
    coordinates: LonLat


class LineStringGeometry(Contract):
    type: Literal["LineString"] = "LineString"
    coordinates: list[LonLat] = Field(min_length=2)


def _utm(v: int) -> int:
    if not (32601 <= v <= 32660 or 32701 <= v <= 32760):
        raise ValueError("local metric CRS must be a WGS84/UTM zone (EPSG 32601-32660 or 32701-32760)")
    return v


UtmEpsg = Annotated[int, AfterValidator(_utm)]

# --------------------------------------------------------------------------- units & uncertainty


class Unit(StrEnum):
    m = "m"
    s = "s"
    ns = "ns"
    mps = "m/s"
    mps2 = "m/s^2"
    rad_s = "rad/s"
    deg = "deg"
    px = "px"
    ratio = "1"


class Uncertainty(Contract):
    """Uncertainty of one scalar. ``unit`` must equal the unit of the quantity it qualifies."""

    value: float = Field(ge=0)
    unit: Unit
    kind: Literal["std_dev", "half_width_ci", "accuracy_radius"]
    confidence_level: float = Field(gt=0, lt=1, description="e.g. 0.68 for 1-sigma, 0.95")
    method: str = Field(min_length=1, description="how it was obtained, e.g. 'android_h_acc', 'bootstrap'")


def require_unit(u: Uncertainty | None, unit: Unit, field: str) -> None:
    if u is not None and u.unit is not unit:
        raise ValueError(f"{field}: uncertainty unit '{u.unit.value}' does not match quantity unit '{unit.value}'")


# --------------------------------------------------------------------------- status enums


class DataStatus(StrEnum):
    recorded = "recorded"  # direct sensor measurement from a real device
    inferred = "inferred"  # computed by an algorithm/model from other data
    synthetic = "synthetic"  # generated by software; never a field result
    human_verified = "human_verified"  # confirmed/corrected by an engineer via a ReviewEvent


class ReviewStatus(StrEnum):
    unreviewed = "unreviewed"
    confirmed = "confirmed"
    rejected = "rejected"
    corrected = "corrected"
    needs_more_evidence = "needs_more_evidence"


class QualityFlag(StrEnum):
    GNSS_LOW_ACCURACY = "GNSS_LOW_ACCURACY"
    GNSS_GAP = "GNSS_GAP"
    GNSS_UNAVAILABLE = "GNSS_UNAVAILABLE"
    FRAME_TIME_ESTIMATED = "FRAME_TIME_ESTIMATED"
    FRAME_CLOCK_UNVERIFIED = "FRAME_CLOCK_UNVERIFIED"
    FRAMES_DROPPED = "FRAMES_DROPPED"
    IMU_RATE_LOW = "IMU_RATE_LOW"
    IMU_UNAVAILABLE = "IMU_UNAVAILABLE"
    MOUNT_UNCALIBRATED = "MOUNT_UNCALIBRATED"
    SCALE_UNVERIFIED = "SCALE_UNVERIFIED"  # mount has a height but no passed physical scale check
    INTRINSICS_NOMINAL = "INTRINSICS_NOMINAL"
    INTRINSICS_UNKNOWN = "INTRINSICS_UNKNOWN"
    MOTION_BLUR = "MOTION_BLUR"
    LOW_LIGHT = "LOW_LIGHT"
    OCCLUDED = "OCCLUDED"
    SINGLE_VIEW = "SINGLE_VIEW"
    EXTRAPOLATED = "EXTRAPOLATED"
    MODEL_UNVALIDATED = "MODEL_UNVALIDATED"
    SYNTHETIC_INPUT = "SYNTHETIC_INPUT"
    PRIVACY_UNREDACTED = "PRIVACY_UNREDACTED"
    SAFETY_PROTOCOL_DEVIATION = "SAFETY_PROTOCOL_DEVIATION"


# --------------------------------------------------------------------------- evidence & lineage


class EvidenceKind(StrEnum):
    video_frame = "video_frame"
    video_clip = "video_clip"
    image_crop = "image_crop"
    gnss_window = "gnss_window"
    imu_window = "imu_window"
    record = "record"  # another contract record (by id)
    review_note = "review_note"


class EvidenceReference(Contract):
    """Pointer to the raw or derived material supporting a record. Raw files are never copied or
    modified; references carry the file's SHA-256 so evidence can be re-verified later."""

    evidence_id: IdOf("evd")
    kind: EvidenceKind
    survey_id: SurveyId
    path: RelPath | None = None
    file_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    t_mono_start_ns: MonoNs | None = None
    t_mono_end_ns: MonoNs | None = None
    frame_index: int | None = Field(default=None, ge=0)
    bbox_px: tuple[float, float, float, float] | None = Field(
        default=None, description="[x_min, y_min, x_max, y_max] in pixels of the decoded frame"
    )
    record_id: AnyId | None = None
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _check(self) -> EvidenceReference:
        k = self.kind
        if k is EvidenceKind.record and self.record_id is None:
            raise ValueError("evidence of kind 'record' needs record_id")
        if k in (EvidenceKind.video_frame, EvidenceKind.image_crop) and (self.path is None or self.frame_index is None):
            raise ValueError(f"evidence of kind '{k.value}' needs path and frame_index")
        if k in (EvidenceKind.video_clip, EvidenceKind.gnss_window, EvidenceKind.imu_window):
            if self.path is None or self.t_mono_start_ns is None or self.t_mono_end_ns is None:
                raise ValueError(f"evidence of kind '{k.value}' needs path, t_mono_start_ns and t_mono_end_ns")
        if (
            self.t_mono_start_ns is not None
            and self.t_mono_end_ns is not None
            and self.t_mono_end_ns < self.t_mono_start_ns
        ):
            raise ValueError("t_mono_end_ns is before t_mono_start_ns")
        if self.bbox_px is not None:
            x0, y0, x1, y1 = self.bbox_px
            if min(self.bbox_px) < 0 or x1 <= x0 or y1 <= y0:
                raise ValueError("bbox_px must be [x_min, y_min, x_max, y_max] with positive area")
        return self


class ModelRef(Contract):
    """An ML model used by a producer. License must be verified from the official source."""

    name: str
    version: str
    weights_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    license: str = Field(description="SPDX id or license name as verified at the official source")
    license_url: str | None = None
    training_data: str | None = None
    validated_metrics_ref: str | None = Field(
        default=None, description="path/ID of a measured evaluation report; null = not validated"
    )


class Provenance(Contract):
    data_status: DataStatus
    producer_module: str = Field(description="e.g. 'mobile.capture', 'processing.width'")
    producer_version: str
    algorithm: str | None = None
    algorithm_version: str | None = None
    model: ModelRef | None = None
    run_id: RunId | None = None
    input_ids: list[AnyId] = Field(default_factory=list)
    review_event_ids: list[IdOf("rev")] = Field(default_factory=list)
    created_utc: UtcDatetime

    @model_validator(mode="after")
    def _status_rules(self) -> Provenance:
        s = self.data_status
        if s is DataStatus.inferred and (self.algorithm is None or self.run_id is None):
            raise ValueError("inferred data needs algorithm and run_id")
        if s is DataStatus.recorded and self.model is not None:
            raise ValueError("recorded data cannot have been produced by a model")
        if s is DataStatus.human_verified and not self.review_event_ids:
            raise ValueError("human_verified data must reference at least one ReviewEvent")
        return self


QualityFlags = Annotated[list[QualityFlag], Field(default_factory=list)]
Evidence = Annotated[list[EvidenceReference], Field(min_length=1, description="at least one evidence reference")]
