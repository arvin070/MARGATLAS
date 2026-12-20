"""M20 context layer: points of interest imported with their source and licence (schools, bus stops, ...), used by
the CoWorker's proximity questions only where such data exists. Append-only like other provenance-bearing tables.

Revision ID: 0003_context
Revises: 0002_history
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_context"
down_revision = "0002_history"


def upgrade() -> None:
    op.create_table(
        "context_features",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),  # school | bus_stop | hospital | ...
        sa.Column("name", sa.String(200)),
        sa.Column("lon", sa.Float(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("position_sigma_m", sa.Float()),
        sa.Column("source", sa.String(200), nullable=False),
        sa.Column("licence", sa.String(100), nullable=False),
        sa.Column("data_status", sa.String(16), nullable=False),  # recorded | synthetic
        sa.Column("properties", postgresql.JSONB(), nullable=False),
        sa.Column("imported_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_context_kind_lonlat", "context_features", ["kind", "lon", "lat"])
    op.execute(
        "CREATE TRIGGER context_features_append_only BEFORE UPDATE OR DELETE ON context_features "
        "FOR EACH ROW EXECUTE FUNCTION margatlas_append_only()"
    )


def downgrade() -> None:
    op.drop_table("context_features")
