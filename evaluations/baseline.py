"""仅复算 4.6 固定样本的高峰目录价，不访问网络，不输出课堂正文。"""

from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path

SESSION = "04af819e-77e0-4752-ab70-4044460fbaaf"
LOG = Path(__file__).resolve().parents[1] / "data/logs/events.jsonl"


def costs(events):
    # 4.6 没有独立供应商调用 ID，使用事件时间和尝试序号区分同一操作内的调用。
    seen = {}
    totals = defaultdict(lambda: [0, 0, 0])
    for e in events:
        if e.get("session_id") != SESSION or e.get("event") != "model_call":
            continue
        op = e["operation_id"]
        key = (op, e["trace_id"], e["node"], e["mode"], e["attempt"], e["ts"])
        if key in seen:
            if e != seen[key]:
                raise ValueError("调用记录冲突")
            continue
        seen[key] = e
        if e["mode"] == "embedding" and e["model"] == "qwen3.7-text-embedding-flash":
            values = (0, 0, e.get("tokens_in"))
        elif e["model"] == "deepseek-flash":
            values = (e.get("tokens_in"), e.get("tokens_out"), 0)
        else:
            raise ValueError("费率不适用")
        for i, value in enumerate(values):
            if type(value) is not int or value < 0:
                raise ValueError("用量未知，无法核算整节费用")
            totals[op][i] += value
    return totals


def bounds(prompt, output, vector):
    # 2026-12-25 北京时间 10:09，人民币 / 百万 Token，缓存命中量未知。
    fixed = output * 8 + vector * Decimal("0.125")
    return tuple((prompt * rate + fixed) / 1_000_000 for rate in (Decimal("0.04"), 2))


if __name__ == "__main__":
    with LOG.open(encoding="utf8") as stream:
        rows = costs(json.loads(line) for line in stream if line.strip())
    expected = {"5e462cfd", "83e0b868", "4f57408d", "769e4212", "295bc3ae"}
    total = list(map(sum, zip(*rows.values())))
    if {op[:8] for op in rows} != expected or total != [4052, 1204, 98]:
        raise SystemExit("与 4.6 记录不符，请复核日志完整性")
    for op, usage in [*rows.items(), ("合计", total)]:
        print(op[:8], *usage, *(format(x, ".9f") for x in bounds(*usage)))
