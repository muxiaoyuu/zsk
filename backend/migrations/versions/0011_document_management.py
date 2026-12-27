# Supports renaming documents and revoking their visibility while retaining historical references.

import sqlalchemy as sa
from alembic import op

revision = "0011_document_management"
down_revision = "0010_model_connection_protocol"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep the original upload name available for existing idempotency keys."""
    op.add_column("documents", sa.Column("upload_filename", sa.String(255)))
    op.add_column("documents", sa.Column("deleted_at", sa.Integer()))
    op.execute("UPDATE documents SET upload_filename = filename WHERE idempotency_key IS NOT NULL")


def downgrade() -> None:
    """Avoid reopening access to any retired source during rollback."""
    if not op.get_context().as_sql and op.get_bind().scalar(sa.text(
        "SELECT 1 FROM documents WHERE deleted_at IS NOT NULL LIMIT 1"
    )):
        raise RuntimeError("Restore a pre-deletion backup before downgrading document management.")
    op.drop_column("documents", "deleted_at")
    op.drop_column("documents", "upload_filename")
