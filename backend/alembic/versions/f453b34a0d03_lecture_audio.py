"""讲师消息的可选朗读状态。"""

from alembic import op
import sqlalchemy as sa

revision = "f453b34a0d03"
down_revision = "f452b34a0d02"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("classroom_messages", sa.Column(
        "audio_status", sa.String(), nullable=False, server_default="none"
    ))
    op.create_check_constraint("audio_status", "classroom_messages",
                               "audio_status IN ('none','pending','ready','failed')")


def downgrade():
    op.drop_constraint(op.f("ck_classroom_messages_audio_status"), "classroom_messages", type_="check")
    op.drop_column("classroom_messages", "audio_status")
