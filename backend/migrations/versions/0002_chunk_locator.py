# Adds optional physical PDF and structural Word source coordinates to stored chunks.

import sqlalchemy as sa
from alembic import op

revision = "0002_chunk_locator"
down_revision = "0001_m1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep all existing line-based anchors valid when adding binary document support."""
    op.add_column("chunks", sa.Column("locator", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    """Drop only the additional source coordinates, preserving chunks and citations."""
    op.drop_column("chunks", "locator")
