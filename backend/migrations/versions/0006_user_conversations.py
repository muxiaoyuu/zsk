# Adds conversation titles, regeneration lineage, feedback and audited export tickets.

import sqlalchemy as sa
from alembic import op

revision = "0006_user_conversations"
down_revision = "0005_run_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add user-facing metadata without rewriting existing questions or answers."""
    op.add_column("sessions", sa.Column("title", sa.String(120)))
    op.create_index("ix_sessions_owner_scope", "sessions", ["tenant_id", "kb_id", "owner_id", "department_id"])
    op.add_column("messages", sa.Column("regenerated_from", sa.String(36)))
    op.create_table(
        "feedback",
        sa.Column("message_id", sa.String(36), sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("vote", sa.String(8), nullable=False),
        sa.Column("reason_code", sa.String(32)),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("vote IN ('up', 'down')", name="ck_feedback_vote"),
    )
    op.create_table(
        "conversation_exports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("format", sa.String(12), nullable=False),
        sa.Column("through_us", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.create_table(
        "conversation_export_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("export_id", sa.String(36), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    """Remove the new metadata while preserving conversations and messages."""
    op.drop_table("conversation_export_audit")
    op.drop_table("conversation_exports")
    op.drop_table("feedback")
    op.drop_column("messages", "regenerated_from")
    op.drop_index("ix_sessions_owner_scope", table_name="sessions")
    op.drop_column("sessions", "title")
