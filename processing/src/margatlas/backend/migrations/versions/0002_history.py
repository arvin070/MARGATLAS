"""M17 historical survey intelligence: engineer decisions on cross-survey matches / repairs and recorded maintenance
interventions. Both tables are append-only (a later row supersedes an earlier one; nothing is edited or deleted).

Revision ID: 0002_history
Revises: 0001_initial
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_history"
down_revision = "0001_initial"


def upgrade() -> None:
    op.create_table(
        "history_decisions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column(
            "kind", sa.String(32), nullable=False
        ),  # match_confirm | match_reject | repair_confirmed | repair_not_confirmed
        sa.Column("layer", sa.String(16), nullable=False),  # defects | assets | hazards
        sa.Column("reference_survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("reference_record_id", sa.String(40), nullable=False),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("record_id", sa.String(40)),
        sa.Column("comment", sa.Text()),
        sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("decided_role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_history_decisions_ref", "history_decisions", ["reference_record_id", "created_at"])
    op.create_table(
        "maintenance_interventions",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), nullable=False),
        sa.Column("chainage_start_m", sa.Float(), nullable=False),
        sa.Column("chainage_end_m", sa.Float(), nullable=False),
        sa.Column("intervention", sa.String(48), nullable=False),
        sa.Column("performed_on", sa.Date(), nullable=False),
        sa.Column("recommendation_id", sa.String(40)),
        sa.Column("record_ids", postgresql.JSONB(), nullable=False),
        sa.Column("notes", sa.Text()),
        sa.Column("recorded_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_maintenance_survey", "maintenance_interventions", ["survey_id", "performed_on"])
    for t in ("history_decisions", "maintenance_interventions"):
        op.execute(
            f"CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION margatlas_append_only()"
        )


def downgrade() -> None:
    op.drop_table("maintenance_interventions")
    op.drop_table("history_decisions")
