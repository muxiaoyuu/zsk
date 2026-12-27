# Adds knowledge-base chunk profiles, encrypted model connections and configuration audit events.

import sqlalchemy as sa
from alembic import op

revision = "0004_admin_config"
down_revision = "0003_user_admin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create settings tables while keeping environment defaults for new and existing libraries."""
    op.create_table(
        "chunk_profiles",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("kb_id", sa.String(64), primary_key=True),
        sa.Column("size_tokens", sa.Integer(), nullable=False),
        sa.Column("overlap_tokens", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "size_tokens BETWEEN 64 AND 2048 AND overlap_tokens >= 0 AND overlap_tokens < size_tokens",
            name="ck_chunk_profile_limits",
        ),
    )
    op.create_table(
        "model_connections",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("kb_id", sa.String(64), primary_key=True),
        sa.Column("purpose", sa.String(12), primary_key=True),
        sa.Column("base_url", sa.String(2048), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("key_ciphertext", sa.Text()),
        sa.Column("key_version", sa.String(64)),
        sa.Column("key_updated_at", sa.Integer()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("purpose IN ('chat', 'embed', 'rerank')", name="ck_model_connection_purpose"),
    )
    op.create_table(
        "config_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("target", sa.String(24), nullable=False),
        sa.Column("outcome", sa.String(64), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    """Remove configuration tables and their entries."""
    op.drop_table("config_audit")
    op.drop_table("model_connections")
    op.drop_table("chunk_profiles")
