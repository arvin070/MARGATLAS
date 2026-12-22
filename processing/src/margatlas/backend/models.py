"""M14 database models (SQLAlchemy 2). The schema is created by the Alembic migrations in
``backend/migrations`` (the ORM never creates tables itself).

Spatial data: every located row has ``lon`` / ``lat`` (WGS84, indexed) and - when PostGIS is installed - a
``geom geometry(Point, 4326)`` column (GIST index) kept in sync by a trigger; road geometry is kept as GeoJSON
(+ bbox columns). Queries use PostGIS when available and an indexed bbox + great-circle SQL fallback otherwise.
Large files (packages, evidence) live in the storage root, never in the database. ``audit_log`` and
``review_decisions`` are append-only (database triggers reject UPDATE / DELETE).
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16))  # admin | engineer | analyst | surveyor | viewer
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Survey(Base):
    __tablename__ = "surveys"
    survey_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    package_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    storage_key: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16))  # validated | processing | processed | failed
    data_status: Mapped[str] = mapped_column(String(16))
    manifest: Mapped[dict] = mapped_column(JSON)
    validation: Mapped[dict] = mapped_column(JSON)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    min_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_lat: Mapped[float | None] = mapped_column(Float, nullable=True)


class DeviceCalibrationRow(Base):
    __tablename__ = "device_calibrations"
    calibration_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # device | mount
    survey_id: Mapped[str | None] = mapped_column(ForeignKey("surveys.survey_id"), nullable=True)
    record: Mapped[dict] = mapped_column(JSON)
    record_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SurveyCalibration(Base):
    """M27: which calibrations apply to which survey (many-to-many; one calibration serves many surveys)."""

    __tablename__ = "survey_calibrations"
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"), primary_key=True)
    calibration_id: Mapped[str] = mapped_column(ForeignKey("device_calibrations.calibration_id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    registered_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    params: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16))  # queued | running | succeeded | failed | cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    stages: Mapped[list | None] = mapped_column(JSON, nullable=True)
    execution: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # M22 plan, progress, result
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProcessingRun(Base):
    __tablename__ = "processing_runs"
    run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    job_id: Mapped[str | None] = mapped_column(ForeignKey("processing_jobs.id"), nullable=True)
    module: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16))
    run_record: Mapped[dict] = mapped_column(JSON)
    run_dir: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RoadAlignment(Base):
    __tablename__ = "road_alignments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    length_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    epsg: Mapped[int] = mapped_column(Integer)
    geojson: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[dict] = mapped_column(JSON)


class RoadSegmentRow(Base):
    __tablename__ = "road_segments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    chainage_start_m: Mapped[float] = mapped_column(Float)
    chainage_end_m: Mapped[float] = mapped_column(Float)
    geojson: Mapped[dict] = mapped_column(JSON)
    min_lon: Mapped[float] = mapped_column(Float)
    min_lat: Mapped[float] = mapped_column(Float)
    max_lon: Mapped[float] = mapped_column(Float)
    max_lat: Mapped[float] = mapped_column(Float)


class _Located:
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    position_sigma_m: Mapped[float | None] = mapped_column(Float, nullable=True)


class WidthMeasurement(_Located, Base):
    __tablename__ = "width_measurements"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    kind: Mapped[str] = mapped_column(String(16))
    chainage_m: Mapped[float] = mapped_column(Float)
    width_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_sigma_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    rejection_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_status: Mapped[str] = mapped_column(String(24), default="unreviewed")
    record: Mapped[dict] = mapped_column(JSON)


class RoadDefect(_Located, Base):
    __tablename__ = "road_defects"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    defect_class: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))  # resolved | unresolved
    detection_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_status: Mapped[str] = mapped_column(String(24), default="unreviewed")
    record: Mapped[dict] = mapped_column(JSON)


class RoadsideAsset(_Located, Base):
    __tablename__ = "roadside_assets"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    asset_class: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16))
    review_status: Mapped[str] = mapped_column(String(24), default="unreviewed")
    record: Mapped[dict] = mapped_column(JSON)


class MotionObservation(_Located, Base):
    __tablename__ = "motion_observations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    candidate_type: Mapped[str] = mapped_column(String(40))
    t_peak_mono_ns: Mapped[int] = mapped_column(BigInteger)
    speed_mps: Mapped[float | None] = mapped_column(Float, nullable=True)
    chainage_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    record: Mapped[dict] = mapped_column(JSON)


class HazardRow(_Located, Base):
    __tablename__ = "hazard_records"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    hazard_type: Mapped[str] = mapped_column(String(48))
    chainage_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    detection_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_priority_level: Mapped[str] = mapped_column(String(4))
    review_status: Mapped[str] = mapped_column(String(24), default="unreviewed")
    record: Mapped[dict] = mapped_column(JSON)


class AssessmentRow(Base):
    __tablename__ = "hazard_assessments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    subject_id: Mapped[str] = mapped_column(String(40))
    severity_level: Mapped[str] = mapped_column(String(16))
    inspection_priority_level: Mapped[str] = mapped_column(String(4))
    record: Mapped[dict] = mapped_column(JSON)


class RecommendationRow(Base):
    __tablename__ = "recommendations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.run_id"))
    intervention: Mapped[str] = mapped_column(String(48))
    approval_status: Mapped[str] = mapped_column(String(32))
    record: Mapped[dict] = mapped_column(JSON)


class QualityMeasure(Base):
    """Confidence and uncertainty per record (detection confidence, position sigma / 95 % radius, measurement
    confidence) - kept as separate quantities."""

    __tablename__ = "quality_measures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_table: Mapped[str] = mapped_column(String(32))
    record_id: Mapped[str] = mapped_column(String(40))
    quantity: Mapped[str] = mapped_column(String(40))  # detection_confidence | position_sigma_m | ...
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    method: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (UniqueConstraint("record_table", "record_id", "quantity"),)


class EvidenceFile(Base):
    __tablename__ = "evidence_files"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # evd_... (contract EvidenceReference id)
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    kind: Mapped[str] = mapped_column(String(16))
    package_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    frame_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    t_start_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    t_end_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    record_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reference: Mapped[dict] = mapped_column(JSON)


class ReviewDecision(Base):
    __tablename__ = "review_decisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # rev_...
    target_table: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(40))
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reviewer_role: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(24))
    previous_status: Mapped[str] = mapped_column(String(24))
    new_status: Mapped[str] = mapped_column(String(24))
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrections: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(48))
    object_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    object_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON)
    client: Mapped[str | None] = mapped_column(String(64), nullable=True)


class HistoryDecision(Base):
    """M17: an engineer's decision on a cross-survey match or on whether a defect was repaired (append-only)."""

    __tablename__ = "history_decisions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # hdc_...
    kind: Mapped[str] = mapped_column(String(32))
    layer: Mapped[str] = mapped_column(String(16))
    reference_survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    reference_record_id: Mapped[str] = mapped_column(String(40))
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    record_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MaintenanceIntervention(Base):
    """M17: a maintenance intervention recorded by an engineer, located by chainage on one survey (append-only)."""

    __tablename__ = "maintenance_interventions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # mnt_...
    survey_id: Mapped[str] = mapped_column(ForeignKey("surveys.survey_id"))
    chainage_start_m: Mapped[float] = mapped_column(Float)
    chainage_end_m: Mapped[float] = mapped_column(Float)
    intervention: Mapped[str] = mapped_column(String(48))
    performed_on: Mapped[date] = mapped_column(Date)
    recommendation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    record_ids: Mapped[list] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ContextFeature(Base):
    """M20: an imported point of interest (school, bus stop, ...) with its source and licence (append-only)."""

    __tablename__ = "context_features"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # ctx_...
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    lon: Mapped[float] = mapped_column(Float)
    lat: Mapped[float] = mapped_column(Float)
    position_sigma_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(200))
    licence: Mapped[str] = mapped_column(String(100))
    data_status: Mapped[str] = mapped_column(String(16))
    properties: Mapped[dict] = mapped_column(JSON)
    imported_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


LOCATED_TABLES = {
    "hazard_records": HazardRow,
    "road_defects": RoadDefect,
    "roadside_assets": RoadsideAsset,
    "width_measurements": WidthMeasurement,
    "motion_observations": MotionObservation,
}
REVIEWABLE = {
    "hazard_records": HazardRow,
    "road_defects": RoadDefect,
    "roadside_assets": RoadsideAsset,
    "width_measurements": WidthMeasurement,
}
