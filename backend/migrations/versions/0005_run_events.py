# Adds durable chat execution status and per-run SSE event cursors.

import sqlalchemy as sa
from alembic import op

revision = "0005_run_events"
down_revision = "0004_admin_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the replay ledger while preserving existing conversations and answers."""
    op.create_table(
        "runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("last_seq", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.Integer()),
    )
    op.create_index("ix_runs_finished_at", "runs", ["finished_at"])
    op.create_table(
        "run_events",
        sa.Column("run_id", sa.String(36), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    """Remove replay records while retaining the conversation tables."""
    op.drop_table("run_events")
    op.drop_table("runs")
