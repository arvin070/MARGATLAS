"""Initial MARGATLAS backend schema (M14).

Revision ID: 0001_initial
Revises: -

Creates all tables, lon/lat indexes, append-only triggers on audit_log and review_decisions, and - only when the
PostGIS extension can be created - geometry(Point, 4326) columns with GIST indexes kept in sync from lon/lat.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None

LOCATED = ["hazard_records", "road_defects", "roadside_assets", "width_measurements", "motion_observations"]


def upgrade() -> None:
    op.create_table(
        "quality_measures",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("record_table", sa.String(32), nullable=False),
        sa.Column("record_id", sa.String(40), nullable=False),
        sa.Column("quantity", sa.String(40), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(16)),
        sa.Column("method", sa.Text()),
        sa.UniqueConstraint("record_table", "record_id", "quantity"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("username"),
        sa.UniqueConstraint("username"),
    )
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("token_sha256"),
        sa.UniqueConstraint("token_sha256"),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("object_type", sa.String(32)),
        sa.Column("object_id", sa.String(64)),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column("client", sa.String(64)),
    )
    op.create_table(
        "review_decisions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("target_table", sa.String(32), nullable=False),
        sa.Column("target_id", sa.String(40), nullable=False),
        sa.Column("reviewer_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reviewer_role", sa.String(16), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("previous_status", sa.String(24), nullable=False),
        sa.Column("new_status", sa.String(24), nullable=False),
        sa.Column("comment", sa.Text()),
        sa.Column("corrections", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "surveys",
        sa.Column("survey_id", sa.String(40), primary_key=True),
        sa.Column("package_sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("data_status", sa.String(16), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("validation", postgresql.JSONB(), nullable=False),
        sa.Column("uploaded_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("min_lon", sa.Float()),
        sa.Column("min_lat", sa.Float()),
        sa.Column("max_lon", sa.Float()),
        sa.Column("max_lat", sa.Float()),
        sa.UniqueConstraint("package_sha256"),
        sa.UniqueConstraint("package_sha256"),
    )
    op.create_table(
        "device_calibrations",
        sa.Column("calibration_id", sa.String(40), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id")),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("record_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "evidence_files",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("package_path", sa.String(255)),
        sa.Column("storage_key", sa.String(255)),
        sa.Column("sha256", sa.String(64)),
        sa.Column("frame_index", sa.Integer()),
        sa.Column("t_start_ns", sa.BigInteger()),
        sa.Column("t_end_ns", sa.BigInteger()),
        sa.Column("record_id", sa.String(40)),
        sa.Column("reference", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("worker", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("stages", postgresql.JSONB()),
        sa.Column("requested_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("idempotency_key"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_table(
        "processing_runs",
        sa.Column("run_id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("processing_jobs.id")),
        sa.Column("module", sa.String(48), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("run_record", postgresql.JSONB(), nullable=False),
        sa.Column("run_dir", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "hazard_assessments",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("subject_id", sa.String(40), nullable=False),
        sa.Column("severity_level", sa.String(16), nullable=False),
        sa.Column("inspection_priority_level", sa.String(4), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "hazard_records",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("hazard_type", sa.String(48), nullable=False),
        sa.Column("chainage_m", sa.Float()),
        sa.Column("detection_confidence", sa.Float()),
        sa.Column("evidence_status", sa.String(32)),
        sa.Column("review_priority_level", sa.String(4), nullable=False),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("lon", sa.Float()),
        sa.Column("lat", sa.Float()),
        sa.Column("position_sigma_m", sa.Float()),
    )
    op.create_table(
        "motion_observations",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("candidate_type", sa.String(40), nullable=False),
        sa.Column("t_peak_mono_ns", sa.BigInteger(), nullable=False),
        sa.Column("speed_mps", sa.Float()),
        sa.Column("chainage_m", sa.Float()),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("lon", sa.Float()),
        sa.Column("lat", sa.Float()),
        sa.Column("position_sigma_m", sa.Float()),
    )
    op.create_table(
        "recommendations",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("intervention", sa.String(48), nullable=False),
        sa.Column("approval_status", sa.String(32), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "road_alignments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("length_m", sa.Float()),
        sa.Column("epsg", sa.Integer(), nullable=False),
        sa.Column("geojson", postgresql.JSONB(), nullable=False),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "road_defects",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("defect_class", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detection_score", sa.Float()),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("lon", sa.Float()),
        sa.Column("lat", sa.Float()),
        sa.Column("position_sigma_m", sa.Float()),
    )
    op.create_table(
        "road_segments",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("chainage_start_m", sa.Float(), nullable=False),
        sa.Column("chainage_end_m", sa.Float(), nullable=False),
        sa.Column("geojson", postgresql.JSONB(), nullable=False),
        sa.Column("min_lon", sa.Float(), nullable=False),
        sa.Column("min_lat", sa.Float(), nullable=False),
        sa.Column("max_lon", sa.Float(), nullable=False),
        sa.Column("max_lat", sa.Float(), nullable=False),
    )
    op.create_table(
        "roadside_assets",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("asset_class", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("lon", sa.Float()),
        sa.Column("lat", sa.Float()),
        sa.Column("position_sigma_m", sa.Float()),
    )
    op.create_table(
        "width_measurements",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("run_id", sa.String(40), sa.ForeignKey("processing_runs.run_id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("chainage_m", sa.Float(), nullable=False),
        sa.Column("width_m", sa.Float()),
        sa.Column("width_sigma_m", sa.Float()),
        sa.Column("rejection_code", sa.String(64)),
        sa.Column("review_status", sa.String(24), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("lon", sa.Float()),
        sa.Column("lat", sa.Float()),
        sa.Column("position_sigma_m", sa.Float()),
    )

    for t in LOCATED:
        op.create_index(f"ix_{t}_lonlat", t, ["lon", "lat"])
        op.create_index(f"ix_{t}_survey", t, ["survey_id"])
    op.create_index("ix_road_segments_bbox", "road_segments", ["min_lon", "min_lat", "max_lon", "max_lat"])
    op.create_index("ix_jobs_status", "processing_jobs", ["status", "lease_until"])
    op.create_index("ix_reviews_target", "review_decisions", ["target_table", "target_id", "created_at"])
    op.create_index("ix_audit_at", "audit_log", ["at"])
    op.execute(
        """
        CREATE FUNCTION margatlas_append_only() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql;
        """
    )
    for t in ("audit_log", "review_decisions"):
        op.execute(
            f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION margatlas_append_only()"
        )
    bind = op.get_bind()
    has_postgis = bind.execute(sa.text("SELECT count(*) FROM pg_available_extensions WHERE name = 'postgis'")).scalar()
    if has_postgis:
        op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
        op.execute(
            """
            CREATE FUNCTION margatlas_sync_geom() RETURNS trigger AS $$
            BEGIN
              IF NEW.lon IS NULL OR NEW.lat IS NULL THEN NEW.geom := NULL;
              ELSE NEW.geom := ST_SetSRID(ST_MakePoint(NEW.lon, NEW.lat), 4326); END IF;
              RETURN NEW;
            END; $$ LANGUAGE plpgsql;
            """
        )
        for t in LOCATED:
            op.execute(f"ALTER TABLE {t} ADD COLUMN geom geometry(Point, 4326)")
            op.execute(f"CREATE INDEX ix_{t}_geom ON {t} USING GIST (geom)")
            op.execute(
                f"CREATE TRIGGER {t}_geom BEFORE INSERT OR UPDATE ON {t} FOR EACH ROW EXECUTE FUNCTION margatlas_sync_geom()"
            )


def downgrade() -> None:
    bind = op.get_bind()
    for t in [
        "width_measurements",
        "roadside_assets",
        "road_segments",
        "road_defects",
        "road_alignments",
        "recommendations",
        "motion_observations",
        "hazard_records",
        "hazard_assessments",
        "processing_runs",
        "processing_jobs",
        "evidence_files",
        "device_calibrations",
        "surveys",
        "review_decisions",
        "audit_log",
        "api_tokens",
        "users",
        "quality_measures",
    ]:
        op.drop_table(t)
    op.execute("DROP FUNCTION IF EXISTS margatlas_append_only() CASCADE")
    op.execute("DROP FUNCTION IF EXISTS margatlas_sync_geom() CASCADE")
    del bind
