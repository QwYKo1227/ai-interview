"""Preserve user references after account deletion."""

from alembic import op
import sqlalchemy as sa


revision = "usr20261214a1"
down_revision = "rq20261104a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("deleted_email", sa.String(), nullable=True))
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "deleted_email")
    op.drop_column("users", "deleted_at")
