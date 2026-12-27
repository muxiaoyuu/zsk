# Adds an explicit administrator role with least-privilege defaults for existing accounts.

import sqlalchemy as sa
from alembic import op

revision = "0003_user_admin"
down_revision = "0002_chunk_locator"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Give existing and newly inserted accounts the ordinary role by default."""
    op.add_column("users", sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    """Remove the role flag without changing account and session identifiers."""
    op.drop_column("users", "is_admin")
