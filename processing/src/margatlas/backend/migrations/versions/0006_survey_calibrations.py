"""Calibrations linked to surveys many-to-many. One phone + mount calibration is normally used for many surveys;
before this migration ``device_calibrations.survey_id`` held one survey, so registering a calibration for a second
survey silently moved it away from the first (found by the M27 end-to-end run). Existing links are copied.

Revision ID: 0006_survey_calibrations
Revises: 0005_shared
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_survey_calibrations"
down_revision = "0005_shared"


def upgrade() -> None:
    op.create_table(
        "survey_calibrations",
        sa.Column("survey_id", sa.String(40), sa.ForeignKey("surveys.survey_id"), primary_key=True),
        sa.Column(
            "calibration_id", sa.String(40), sa.ForeignKey("device_calibrations.calibration_id"), primary_key=True
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("registered_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        "INSERT INTO survey_calibrations (survey_id, calibration_id, kind, created_at) "
        "SELECT survey_id, calibration_id, kind, created_at FROM device_calibrations WHERE survey_id IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_table("survey_calibrations")
