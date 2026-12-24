"""Keep the summary delta with its assistant message for checkpoint replay."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "ed3c90b1ae32"
down_revision = "c83eca7685c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "classroom_messages", sa.Column("memory_delta", JSONB(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("classroom_messages", "memory_delta")
