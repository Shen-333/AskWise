"""检索测试使用固定向量和临时集合，无需云端密钥。"""

import logging
import threading
from unittest.mock import Mock
from uuid import uuid4, uuid5

import pytest

from app.rag.retriever import aretrieve, retrieve

COURSE = uuid4()
VERSION = uuid4()
KP = uuid5(COURSE, "kp/kp1")
VECTOR = [1.0] + [0.0] * 1023


def meta(chunk, **override):
    return dict(
        dict(
            course_id=str(COURSE),
            version_id=str(VERSION),
            kp_id=str(KP),
            chunk_id=chunk,
            heading_path="列表",
        ),
        **override,
    )


def index_with(distances):
    index = Mock()
    chunks = [str(i) for i in range(len(distances))]
    index.query.return_value = {
        "metadatas": [[meta(i) for i in chunks]],
        "documents": [chunks],
        "distances": [distances],
    }
    return index


def search(index, top_k=4):
    return retrieve(
        "索引",
        COURSE,
        VERSION,
        ["kp1"],
        top_k,
        collection=index,
        embed_fn=lambda _: [VECTOR],
    )


def test_threshold_order_and_logging(caplog):
    index = index_with([0.50, 0.51, 0.49])
    with caplog.at_level(logging.INFO, logger="app.rag.retriever"):
        hits = search(index)
    assert [(h.chunk_id, h.distance, h.content) for h in hits] == [
        ("2", 0.49, "2"),
        ("0", 0.50, "0"),
    ]
    assert hits[0].heading_path == "列表"
    record = caplog.records[-1]
    assert (
        record.hit_count == 2 and record.max_score == 0.51 and record.duration_ms >= 0
    )
    assert search(index, 1) == hits[:1]
    assert index.query.call_args.kwargs["n_results"] == 1


@pytest.mark.parametrize(
    "query,kps,n", [("索引", [], 4), (" ", ["kp1"], 4), ("索引", ["kp1"], 0)]
)
def test_empty_inputs_skip_cloud(query, kps, n):
    embed = Mock()
    assert (
        retrieve(query, COURSE, VERSION, kps, n, collection=Mock(), embed_fn=embed)
        == []
    )
    embed.assert_not_called()


def test_no_match():
    assert search(index_with([])) == []
    assert search(index_with([0.51])) == []


def test_failure_not_empty(caplog):
    index = Mock()
    index.query.side_effect = TimeoutError()
    with (
        caplog.at_level(logging.INFO, logger="app.rag.retriever"),
        pytest.raises(TimeoutError),
    ):
        search(index)
    assert caplog.records[-1].error_code == "TimeoutError"


def test_foreign_result_rejected():
    index = index_with([0.1])
    index.query.return_value["metadatas"][0][0]["version_id"] = str(uuid4())
    with pytest.raises(RuntimeError, match="范围外"):
        search(index)


@pytest.mark.asyncio
async def test_async_uuid_input():
    main = threading.get_ident()

    def embed(texts):
        assert threading.get_ident() != main
        return [VECTOR]

    hits = await aretrieve(
        "列表",
        str(COURSE),
        str(VERSION),
        [KP],
        collection=index_with([0.2]),
        embed_fn=embed,
    )
    assert hits[0].kp_id == str(KP)


def test_real_chroma_filters_each_dimension():
    import chromadb

    client = chromadb.EphemeralClient()
    col = client.create_collection(
        "test-" + uuid4().hex,
        metadata={"hnsw:space": "cosine"},
        embedding_function=None,
    )
    try:
        rows = [
            meta("ok"),
            meta("other", course_id=str(uuid4())),
            meta("v2", version_id=str(uuid4())),
            meta("kp2", kp_id=str(uuid5(COURSE, "kp/kp2"))),
        ]
        ids = [row["chunk_id"] for row in rows]
        col.add(ids=ids, metadatas=rows, documents=ids, embeddings=[VECTOR] * 4)
        assert [hit.chunk_id for hit in search(col)] == ["ok"]
        both = retrieve(
            "列表",
            COURSE,
            VERSION,
            ["kp1", "kp2"],
            collection=col,
            embed_fn=lambda _: [VECTOR],
        )
        assert {hit.chunk_id for hit in both} == {"ok", "kp2"}
    finally:
        client.delete_collection(col.name)
