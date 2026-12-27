# Versions the tokenizer and semantic threshold while keeping existing byte profiles.

import sqlalchemy as sa
from alembic import op

revision = "0012_token_chunk_profiles"
down_revision = "0011_document_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep earlier profiles reproducible and add the semantic fallback marker."""
    for table in ("chunk_profiles", "chunk_profile_revisions"):
        op.add_column(table, sa.Column("tokenizer", sa.String(24), nullable=False, server_default="legacy_bytes"))
        op.add_column(table, sa.Column("semantic_threshold", sa.Float(), nullable=False, server_default="0.25"))
    op.add_column("documents", sa.Column("chunk_warning", sa.String(48)))


def downgrade() -> None:
    """Prevent reinterpreting a deployed token profile as an older byte profile."""
    if not op.get_context().as_sql:
        for table in ("chunk_profiles", "chunk_profile_revisions"):
            if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {table} WHERE tokenizer != 'legacy_bytes' LIMIT 1")):
                raise RuntimeError("Restore a pre-token-profile backup before downgrade.")
    op.drop_column("documents", "chunk_warning")
    for table in ("chunk_profiles", "chunk_profile_revisions"):
        op.drop_column(table, "semantic_threshold")
        op.drop_column(table, "tokenizer")
