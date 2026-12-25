"""每个课堂允许多轮测验，保留所有旧卷。"""

import sqlalchemy as sa

from alembic import op

revision = "f451b34a0d01"
down_revision = "ed3c90b1ae32"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("quizzes", sa.Column("returned_at", sa.DateTime(timezone=True)))
    op.create_index(
        "one_current_quiz",
        "quizzes",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("returned_at IS NULL"),
    )
    op.drop_constraint(op.f("uq_quizzes_session_id"), "quizzes", type_="unique")


def downgrade():
    # 有多轮记录时唯一约束会阻止回退，绝不删卷。
    op.create_unique_constraint(
        op.f("uq_quizzes_session_id"), "quizzes", ["session_id"]
    )
    op.drop_index("one_current_quiz", table_name="quizzes")
    op.drop_column("quizzes", "returned_at")
