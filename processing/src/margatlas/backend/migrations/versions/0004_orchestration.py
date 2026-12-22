"""M22 orchestration: the execution plan, live task progress and consolidated result of a processing job, and a
cooperative cancellation flag.

Revision ID: 0004_orchestration
Revises: 0003_context
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_orchestration"
down_revision = "0003_context"


def upgrade() -> None:
    op.add_column("processing_jobs", sa.Column("execution", postgresql.JSONB(), nullable=True))
    op.add_column(
        "processing_jobs",
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("processing_jobs", "cancel_requested")
    op.drop_column("processing_jobs", "execution")
