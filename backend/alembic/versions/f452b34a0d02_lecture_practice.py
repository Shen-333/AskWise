"""随堂思考记录仅附属于讲义，不改变课堂阶段。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "f452b34a0d02"
down_revision = "f451b34a0d01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("classroom_messages", sa.Column("practice", JSONB(), nullable=True))


def downgrade():
    op.drop_column("classroom_messages", "practice")
