# Adds hierarchical access policy, append-only audit, usage and optional graph settings.

import sqlalchemy as sa
from alembic import op

revision = "0009_access_observability"
down_revision = "0008_evaluation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve existing department IDs and grant no new access unless a hierarchy is configured."""
    op.execute("ALTER TABLE departments ADD COLUMN parent_id VARCHAR(36) REFERENCES departments(id)")
    op.add_column("departments", sa.Column("inherits_parent", sa.Boolean(), nullable=False, server_default="1"))
    op.create_index("ix_departments_parent_id", "departments", ["parent_id"])
    op.create_table("permission_epochs", sa.Column("tenant_id", sa.String(64), primary_key=True),
                    sa.Column("revision", sa.Integer(), nullable=False))
    op.create_table(
        "access_tags", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False), sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(36), sa.ForeignKey("departments.id"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.UniqueConstraint("tenant_id", "kb_id", "department_id", "name"),
    )
    op.create_table(
        "document_tags",
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tag_id", sa.String(36), sa.ForeignKey("access_tags.id"), primary_key=True),
    )
    op.create_index("ix_document_tags_tag_id", "document_tags", ["tag_id"])
    op.create_table(
        "tag_policies",
        sa.Column("tag_id", sa.String(36), sa.ForeignKey("access_tags.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("department_id", sa.String(36), sa.ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("effect", sa.String(5), nullable=False), sa.Column("inherit_to_children", sa.Boolean(), nullable=False),
        sa.CheckConstraint("effect IN ('allow', 'deny')"),
    )
    op.create_table(
        "audit_logs", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(36)), sa.Column("kb_id", sa.String(64)), sa.Column("actor_id", sa.String(36)),
        sa.Column("action", sa.String(40), nullable=False), sa.Column("target_type", sa.String(24), nullable=False),
        sa.Column("target_id", sa.String(128)), sa.Column("result", sa.String(64), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False), sa.Column("occurred_at", sa.Integer(), nullable=False),
    )
    op.create_index("ix_audit_scope", "audit_logs", ["tenant_id", "department_id", "occurred_at"])
    op.execute("CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs "
               "BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END")
    op.execute("CREATE TRIGGER audit_logs_no_delete BEFORE DELETE ON audit_logs "
               "BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END")
    op.create_table(
        "run_usage", sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False), sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(36), nullable=False), sa.Column("started_at", sa.Integer(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer()), sa.Column("status", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(64)), sa.Column("token_in", sa.Integer()), sa.Column("token_out", sa.Integer()),
    )
    op.create_index("ix_usage_scope", "run_usage", ["tenant_id", "kb_id", "department_id", "started_at"])
    op.create_table(
        "graph_settings", sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("kb_id", sa.String(64), primary_key=True), sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    """Remove the new subsystem without rewriting existing chat or document records."""
    for table in ("graph_settings", "run_usage", "audit_logs", "tag_policies", "document_tags", "access_tags",
                  "permission_epochs"):
        op.drop_table(table)
    op.drop_index("ix_departments_parent_id", table_name="departments")
    op.drop_column("departments", "inherits_parent")
    op.drop_column("departments", "parent_id")
