from decimal import Decimal
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evaluations"))
from baseline import SESSION, bounds, costs


def test_retries_and_duplicates():
    failed = dict(session_id=SESSION, operation_id="op", trace_id="trace", node="examiner",
                  event="model_call", mode="json", model="deepseek-flash", ts="t1",
                  attempt=1, status="error", tokens_in=100, tokens_out=10)
    retry = dict(failed, attempt=2, status="ok", tokens_out=20)
    query = dict(failed, mode="embedding", model="qwen3.7-text-embedding-flash",
                 tokens_out=None, status="ok")
    assert costs([failed, failed.copy(), retry, query, dict(retry, session_id="other"),
                  dict(query, event="retrieval")]) == {"op": [200, 30, 100]}
    with pytest.raises(ValueError, match="冲突"):
        costs([failed, dict(failed, tokens_in=102)])
    for bad in [dict(failed, tokens_out=None), dict(query, tokens_in=None)]:
        with pytest.raises(ValueError, match="未知"):
            costs([bad])


def test_peak_per_million():
    assert bounds(1000000, 1000000, 1000000) == (Decimal("8.165"), Decimal("10.125"))
    assert bounds(657, 195, 21)[1] == Decimal("0.002876625")
