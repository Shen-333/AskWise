"""在项目根目录执行 uv run python scripts/seed_users.py。"""

import sys
from getpass import getpass
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.core.security import hash_password
from app.db.models import User

STUDENTS = ("student1", "student2")


def seed_users(db: Session, read_password=getpass) -> int:
    existing = set(db.scalars(select(User.username).where(User.username.in_(STUDENTS))))
    created = 0
    for name in STUDENTS:
        if name in existing:
            continue
        password = read_password(f"请输入 {name} 的密码（1 至 1024 个字符） ")
        if not 1 <= len(password) <= 1024:
            raise ValueError("密码长度无效")
        stmt = insert(User).values(
            username=name, password_hash=hash_password(password), role="student"
        )
        if db.scalar(
            stmt.on_conflict_do_nothing(index_elements=[User.username]).returning(
                User.id
            )
        ):
            created += 1
    return created


if __name__ == "__main__":
    from app.config import settings

    with (
        Session(create_engine(settings.database_url, hide_parameters=True)) as db,
        db.begin(),
    ):
        count = seed_users(db)
    print(f"新增 {count} 个学生账号，已有账号保持不变。")
