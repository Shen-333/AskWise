"""给 Edge 联调准备独立的 PostgreSQL schema。只使用已有本机索引，不调用模型。"""

from pathlib import Path
import sys
from uuid import uuid4

from dotenv import dotenv_values
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db.models import Base
from app.rag.ingest import _save_course, load_course
from seed_users import seed_users


def prepare():
    cfg = dotenv_values(ROOT / "data/day4.env")
    url = cfg["DATABASE_URL"]
    engine = create_engine(url, hide_parameters=True)
    if engine.url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("验收仅支持本机演示库")
    data = load_course(ROOT / "courses/python-list-dict-v2")
    schema = "aw_day52_" + uuid4().hex[:12]
    with engine.begin() as conn:
        conn.execute(CreateSchema(schema))
        conn.execute(text("SET LOCAL search_path TO " + schema))
        if conn.scalar(text("select current_schema()")) != schema:
            raise RuntimeError("无法隔离验收数据")
        Base.metadata.create_all(conn)
        with Session(conn) as db, db.begin():
            _save_course(db, data)
            passwords = iter([cfg["STUDENT1_PASSWORD"], cfg["STUDENT2_PASSWORD"]])
            seed_users(db, lambda _: next(passwords))
    dsn = make_conninfo(url.replace("postgresql+psycopg://", "postgresql://", 1),
                        options="-csearch_path=" + schema)
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
    print(schema)


if __name__ == "__main__":
    prepare()
