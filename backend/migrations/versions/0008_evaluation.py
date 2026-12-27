# Adds administrator retrieval history and immutable evaluation run snapshots and results.

import sqlalchemy as sa
from alembic import op

revision = "0008_evaluation"
down_revision = "0007_library_generations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add independently scoped evaluation storage without modifying chat or document data."""
    op.create_table(
        "retrieval_history", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False), sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(36), nullable=False), sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False), sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
    )
    op.create_index("ix_retrieval_history_scope", "retrieval_history", ["tenant_id", "kb_id", "department_id", "created_at"])
    op.create_table(
        "eval_sets", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False), sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(36), nullable=False), sa.Column("name", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False), sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.Integer()),
    )
    op.create_index("ix_eval_sets_scope", "eval_sets", ["tenant_id", "kb_id", "department_id", "created_at"])
    op.create_table(
        "eval_cases", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("set_id", sa.String(36), sa.ForeignKey("eval_sets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("source_debug_id", sa.String(36), sa.ForeignKey("retrieval_history.id")),
        sa.Column("created_at", sa.Integer(), nullable=False),
    )
    op.create_index("ix_eval_cases_set", "eval_cases", ["set_id", "created_at"])
    op.create_table(
        "eval_runs", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("set_id", sa.String(36), sa.ForeignKey("eval_sets.id"), nullable=False),
        sa.Column("actor_id", sa.String(36), nullable=False), sa.Column("idempotency_key", sa.String(128)),
        sa.Column("request_hash", sa.String(64)), sa.Column("status", sa.String(20), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False), sa.Column("metrics", sa.JSON()),
        sa.Column("created_at", sa.Integer(), nullable=False), sa.Column("finished_at", sa.Integer()),
        sa.Column("error_code", sa.String(64)),
        sa.UniqueConstraint("set_id", "actor_id", "idempotency_key"),
    )
    op.create_index("ix_eval_runs_set", "eval_runs", ["set_id", "created_at"])
    op.create_table(
        "eval_results", sa.Column("run_id", sa.String(36), sa.ForeignKey("eval_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True), sa.Column("result", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    """Drop evaluation storage in dependency order."""
    for table in ("eval_results", "eval_runs", "eval_cases", "eval_sets", "retrieval_history"):
        op.drop_table(table)
