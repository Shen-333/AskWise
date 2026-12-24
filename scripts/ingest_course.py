"""从仓库根目录执行 uv run python scripts/ingest_course.py courses/python-list-dict。"""

import argparse
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import create_engine
from app.core.logging import configure_logging
from app.rag.embeddings import embed
from app.rag.ingest import ingest, load_course


def main():
    parser = argparse.ArgumentParser(description="校验课程，生成向量并同步两端存储")
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--check", action="store_true", help="仅验证本地资料，不访问数据库和云端"
    )
    args = parser.parse_args()
    data = load_course(args.folder)
    print(
        data.course.name,
        data.course.version,
        dict(Counter(c.heading for c in data.chunks)),
    )
    print(f"course_id={data.course_id} version_id={data.version_id}")
    if args.check:
        return

    print("日志", configure_logging())
    import chromadb
    from app.config import settings

    client = chromadb.PersistentClient(path=str(settings.data_path / "chroma"))
    collection = client.get_or_create_collection(
        "course_chunks", metadata={"hnsw:space": "cosine"}, embedding_function=None
    )
    engine = create_engine(settings.database_url, hide_parameters=True)
    try:
        ids = ingest(data, engine, collection, embed)
        print(f"已核对 PostgreSQL 和 Chroma 的 {len(ids)} 个分块、正文和元数据")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
