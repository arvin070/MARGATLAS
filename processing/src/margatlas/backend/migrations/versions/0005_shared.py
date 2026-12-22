"""M23 shared intelligence: the persistent inter-agent message log, delivery state (for replay after an interrupted
job) and the versioned shared survey records. Messages and records are append-only (database trigger); only the
delivery state changes.

Revision ID: 0005_shared
Revises: 0004_orchestration
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_shared"
down_revision = "0004_orchestration"


def upgrade() -> None:
    op.create_table(
        "agent_messages",
        sa.Column("message_id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), nullable=False, index=True),
        sa.Column("run_id", sa.String(40), nullable=False),
        sa.Column("task_id", sa.String(40), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("source", sa.String(80), nullable=False),
        sa.Column("destination", sa.String(80), nullable=False),
        sa.Column("correlation_id", sa.String(160), nullable=False),
        sa.Column("causation_id", sa.String(40)),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reject_reason", sa.String(400)),
        sa.Column("envelope", sa.JSON(), nullable=False),
        sa.Column("received_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("arrival", sa.Integer(), nullable=False),
    )
    op.create_table(
        "agent_deliveries",
        sa.Column("message_id", sa.String(40), primary_key=True),
        sa.Column("subscriber", sa.String(80), primary_key=True),
        sa.Column("survey_id", sa.String(40), nullable=False, index=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("waiting_for", sa.JSON()),
        sa.Column("detail", sa.String(2000)),
        sa.Column("updated_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "shared_records",
        sa.Column("survey_id", sa.String(40), primary_key=True),
        sa.Column("namespace", sa.String(32), primary_key=True),
        sa.Column("record_id", sa.String(120), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("record_type", sa.String(64), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("data_status", sa.String(16), nullable=False),
        sa.Column("producer", sa.String(80), nullable=False),
        sa.Column("source_message_id", sa.String(40)),
        sa.Column("lineage", sa.JSON(), nullable=False),
        sa.Column("created_utc", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("survey_id", "namespace", "record_id", "version", name="uq_shared_record_version"),
    )
    for t in ("agent_messages", "shared_records"):
        op.execute(
            f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION margatlas_append_only()"
        )


def downgrade() -> None:
    op.drop_table("shared_records")
    op.drop_table("agent_deliveries")
    op.drop_table("agent_messages")
