"""限定课程版本的教材检索。返回的 chunk_id 是数据库主键。"""

import asyncio
import logging
from dataclasses import dataclass
from functools import lru_cache
from time import perf_counter
from uuid import UUID, uuid5

from app.rag.embeddings import embed, embed_batches

logger = logging.getLogger(__name__)
MAX_DISTANCE = 0.5
# 单次课堂查询含索引加载、向量请求和本地搜索。教材批量入库沿用 SDK 默认值。
RETRIEVAL_TIMEOUT = 10
QUERY_TIMEOUT = 8


def _embed_query(texts):
    return embed(texts, request_timeout=QUERY_TIMEOUT)


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    kp_id: str
    heading_path: str
    content: str
    distance: float


@lru_cache(maxsize=1)
def _collection():
    import chromadb
    from app.config import settings

    client = chromadb.PersistentClient(path=str(settings.data_path / "chroma"))
    return client.get_collection("course_chunks", embedding_function=None)


def _kp_uuid(course: UUID, value: str | UUID) -> str:
    """兼容课堂中的 kp1 等业务编码和数据库 UUID。"""
    try:
        return str(UUID(str(value)))
    except ValueError:
        return str(uuid5(course, "kp/" + str(value)))


def retrieve(
    query, course_id, version_id, kp_ids, top_k=4, *, collection=None, embed_fn=_embed_query
) -> list[Hit]:
    """课程和版本使用数据库 UUID。空范围不调用云端，服务错误向上抛出。"""
    start = perf_counter()
    metrics = {
        "event": "retrieval",
        "tool": "course_chunks",
        "version_id": str(version_id),
        "course_id": str(course_id),
        "top_k": top_k,
        "hit_count": 0,
        "best_distance": None,
        "max_score": None,
    }
    try:
        if not kp_ids or not query.strip() or top_k <= 0:
            return []
        course = UUID(str(course_id))
        version = str(UUID(str(version_id)))
        allowed = sorted({_kp_uuid(course, k) for k in kp_ids})
        metrics["kp_ids"] = allowed
        index = _collection() if collection is None else collection
        response = index.query(
            query_embeddings=embed_batches([query.strip()], embed_fn),
            where={
                "$and": [
                    {"course_id": {"$eq": str(course)}},
                    {"version_id": {"$eq": version}},
                    {"kp_id": {"$in": allowed}},
                ]
            },
            n_results=top_k,
            include=["documents", "metadatas", "distances"],
        )
        hits = []
        for meta, doc, distance in zip(
            response["metadatas"][0],
            response["documents"][0],
            response["distances"][0],
            strict=True,
        ):
            if (
                meta["course_id"] != str(course)
                or meta["version_id"] != version
                or meta["kp_id"] not in allowed
            ):
                raise RuntimeError("向量索引返回了范围外的分块")
            if distance <= MAX_DISTANCE:
                hits.append(
                    Hit(
                        meta["chunk_id"],
                        meta["kp_id"],
                        meta["heading_path"],
                        doc,
                        distance,
                    )
                )
        hits.sort(key=lambda hit: (hit.distance, hit.chunk_id))
        hits = hits[:top_k]
        if hits:
            metrics.update(
                hit_count=len(hits),
                best_distance=hits[0].distance,
                max_score=1 - hits[0].distance,
            )
        return hits
    except Exception as exc:
        metrics["error_code"] = type(exc).__name__
        raise
    finally:
        metrics["duration_ms"] = round((perf_counter() - start) * 1000, 2)
        logger.info("retrieval", extra=metrics)


async def aretrieve(*args, **kwargs) -> list[Hit]:
    """LangGraph 异步节点入口，避免阻塞事件循环。"""
    # 取消等待不能中断已经启动的同步线程，因此向量请求也单独设限。
    async with asyncio.timeout(RETRIEVAL_TIMEOUT):
        return await asyncio.to_thread(retrieve, *args, **kwargs)
