# Adds library scopes, versioned chunk rules and durable shadow-index jobs.

import sqlalchemy as sa
from alembic import op

revision = "0007_library_generations"
down_revision = "0006_user_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep active source rows intact while installing the generation ledger."""
    op.add_column("documents", sa.Column("profile_revision", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("chunks", sa.Column("generation", sa.Integer()))
    op.execute(sa.text("UPDATE chunks SET generation = (SELECT generation FROM documents WHERE id = chunks.document_id)"))
    op.add_column("chunk_profiles", sa.Column("rule", sa.String(24), nullable=False, server_default="recursive"))
    op.create_table(
        "knowledge_bases",
        sa.Column("tenant_id", sa.String(64), primary_key=True), sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("department_id", sa.String(36), sa.ForeignKey("departments.id")),
        sa.Column("active_generation", sa.Integer(), nullable=False), sa.Column("next_generation", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.Integer()),
    )
    op.create_table(
        "chunk_profile_revisions",
        sa.Column("tenant_id", sa.String(64), primary_key=True), sa.Column("kb_id", sa.String(64), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True), sa.Column("size_tokens", sa.Integer(), nullable=False),
        sa.Column("overlap_tokens", sa.Integer(), nullable=False), sa.Column("rule", sa.String(24), nullable=False),
        sa.Column("restored_from", sa.Integer()), sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.execute(sa.text(
        "INSERT INTO chunk_profile_revisions (tenant_id,kb_id,revision,size_tokens,overlap_tokens,rule,created_at) "
        "SELECT tenant_id,kb_id,revision,size_tokens,overlap_tokens,rule,0 FROM chunk_profiles"
    ))
    op.create_table(
        "index_rebuilds",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("kb_id", sa.String(64), nullable=False), sa.Column("source_generation", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False), sa.Column("profile_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False), sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False), sa.Column("cursor", sa.String(36)),
        sa.Column("fence", sa.String(36)), sa.Column("lease_until", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(64)), sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.create_index("ix_index_rebuilds_scope", "index_rebuilds", ["tenant_id", "kb_id", "status"])


def downgrade() -> None:
    """Refuse to discard library or index state once the new feature has been used."""
    connection = op.get_bind()
    has_new_libraries = connection.scalar(sa.text("SELECT 1 FROM knowledge_bases WHERE department_id IS NOT NULL LIMIT 1"))
    has_rebuilds = connection.scalar(sa.text("SELECT 1 FROM index_rebuilds LIMIT 1"))
    has_rules = connection.scalar(sa.text("SELECT 1 FROM chunk_profiles WHERE rule <> 'recursive' LIMIT 1"))
    if has_new_libraries or has_rebuilds or has_rules:
        raise RuntimeError("restore a pre-0007 backup before downgrading an active multi-library database")
    op.drop_table("index_rebuilds")
    op.drop_table("chunk_profile_revisions")
    op.drop_table("knowledge_bases")
    op.drop_column("chunk_profiles", "rule")
    op.drop_column("chunks", "generation")
    op.drop_column("documents", "profile_revision")
