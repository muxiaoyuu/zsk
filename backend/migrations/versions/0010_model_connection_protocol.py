# Adds the chat protocol while retaining existing configured endpoints, keys and revisions.

import sqlalchemy as sa
from alembic import op

revision = "0010_model_connection_protocol"
down_revision = "0009_access_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep legacy model connections on Ollama."""
    op.add_column(
        "model_connections",
        sa.Column("protocol", sa.String(16), sa.CheckConstraint("protocol IN ('ollama', 'openai')"),
                  nullable=False, server_default="ollama"),
    )


def downgrade() -> None:
    """Keep saved fields and require switching external connections back before downgrading."""
    if not op.get_context().as_sql and op.get_bind().scalar(sa.text(
        "SELECT 1 FROM model_connections WHERE protocol = 'openai' LIMIT 1"
    )):
        raise RuntimeError("Switch OpenAI chat connections to Ollama before downgrading to 0009.")
    op.drop_column("model_connections", "protocol")
