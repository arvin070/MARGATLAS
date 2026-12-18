"""M04 output contracts: per-fix alignment table and survey-level travelled-path summary (v0.1.0)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .common import Contract, QualityFlag, RunId, SurveyId, UtmEpsg

V = Literal["0.1.0"]


class AlignedGnssSample(Contract):
    """One raw GNSS fix with its validation status and smoothed estimate (CSV row, column order = field order).
    Raw lat/lon are copied unchanged; smoothed values are inferred."""

    fix_index: int = Field(ge=0)
    t_mono_ns: int = Field(ge=0)
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)
    h_acc_m: float | None = None
    speed_mps: float | None = None
    easting_m: float
    northing_m: float
    status: str = Field(
        description="ok | rejected:<mock|no_accuracy|low_accuracy|duplicate_time|outside_recording|spike|gate>"
    )
    stationary: bool
    smoothed_lat_deg: float | None = None
    smoothed_lon_deg: float | None = None
    position_sigma_m: float | None = Field(default=None, ge=0, description="per-axis 1-sigma of the smoothed position")
    heading_deg: float | None = Field(
        default=None, ge=0, lt=360, description="true azimuth of travel; null below min speed"
    )
    heading_sigma_deg: float | None = Field(default=None, ge=0)
    smoothed_speed_mps: float | None = Field(default=None, ge=0)
    path_vertex: bool
    chainage_m: float | None = Field(default=None, ge=0)
    chainage_sigma_m: float | None = Field(default=None, ge=0)


class AlignmentSummary(Contract):
    contract: Literal["margatlas.AlignmentSummary"] = "margatlas.AlignmentSummary"
    contract_version: V = "0.1.0"
    survey_id: SurveyId
    run_id: RunId
    ingest_run_id: RunId | None
    data_status: Literal["recorded", "synthetic"]
    geometry_kind: Literal["travelled_path"] = "travelled_path"
    local_crs_epsg: UtmEpsg
    lengths_m: dict[str, float]
    length_note: str
    counts: dict[str, int]
    stops: list[dict]
    gaps: list[dict]
    segment_length_m: float
    segments: int
    grade: Literal["usable", "limited", "unusable"]
    grade_reasons: list[str]
    quality_flags: list[QualityFlag]
    metrics: dict[str, object]
    reference_match: dict | None = None
    disclaimer: str = (
        "Travelled path of the survey vehicle derived from smartphone GNSS; it is not a surveyed road centreline. "
        "Lengths and chainage carry the stated uncertainties and have not been validated against field reference "
        "measurements for this survey."
    )
