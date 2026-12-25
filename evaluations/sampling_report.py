"""按课堂顺序选取前 20 条可定位样本，保留原始上下文和未入选原因。"""

import re
from collections import Counter

from app.classroom.citations import _markers

TARGET = 20


def statements(text):
    # 先识别正文引用，避免将代码、下标或 Markdown 链接当成来源。
    groups = {}
    for pos, end, digits in _markers(text):
        # “陈述。【来源 [1]】” 的编号属于前一句，不能单独算一条陈述。
        wrapper = re.search(r"【来源\s*$", text[:pos])
        start = wrapper.start() if wrapper else pos
        while start and text[start - 1] in " \t。！？":
            start -= 1
        start = max(text.rfind(ch, 0, start) for ch in "。！？\n") + 1
        stop = re.search(r"[。！？\n]", text[end:])
        stop = (
            end
            if text[:pos].rstrip().endswith(("。", "！", "？"))
            else (end + stop.end() if stop else len(text))
        )
        key = start
        if groups and not re.sub(
            r"[\s。！？]", "", text[groups[next(reversed(groups))]["end"] : pos]
        ):
            key = next(reversed(groups))
        item = groups.setdefault(key, dict(start=key, end=end, stop=stop, numbers=[]))
        item["end"] = end
        item["stop"] = max(stop, item["stop"])
        if int(digits) not in item["numbers"]:
            item["numbers"].append(int(digits))
    for item in groups.values():
        start = item["start"]
        line = text[start : item["stop"]].strip()
        if re.sub(r"\[\d+\]|[。！？\s]", "", line):
            yield start, line, item["numbers"]


def select_samples(archive):
    groups = {"Q": [], "C": []}
    stats = Counter()
    issues = []
    seen = set()

    def add(kind, key, item, ids):
        if key in seen:
            stats["重复"] += 1
            return
        seen.add(key)
        if not ids or any(i not in archive["sources"] for i in ids):
            stats["缺原文"] += 1
            issues.append(f"{key} 引用映射缺失或分块不属于当前版本")
            return
        stats[kind] += 1
        if len(groups[kind]) < TARGET:
            groups[kind].append((item, ids))

    for row in archive["rounds"]:
        sid = row["session_id"]
        if row.get("failure"):
            stats["失败"] += 1
            issues.append(f"{sid} {row['failure']}")
            continue
        if row["taught"] != ["kp1", "kp2"]:
            raise ValueError("采样范围不符")
        for q in row["questions"]:
            if row["quiz_origin"] == "model":
                add("Q", (sid, q["id"]), (sid, q), [q.get("chunk_id")])
            elif row["quiz_origin"] == "preset":
                stats["预置题"] += 1
                issues.append(f"{sid} 预置 {q['id']} · {q['stem']}")
        for msg in row["messages"]:
            if msg["origin"] != "model":
                stats["非模型讲解"] += 1
                continue
            refs = {ref["number"]: ref["chunk_id"] for ref in msg["citations"]}
            for pos, line, nums in statements(msg["text"]):
                if archive.get("version") == "v2" and re.search(
                    r"[?？](?:[\s*]|\[\d+\])*$", line
                ):
                    stats["问句"] += 1
                    continue
                add(
                    "C",
                    (sid, msg["id"], pos),
                    (sid, msg, pos, line, nums),
                    [refs.get(n) for n in nums],
                )
    return dict(
        **groups,
        stats=stats,
        issues=issues,
        complete=all(len(g) == TARGET for g in groups.values()),
    )


def report(archive, path):
    trial = "../sampling-v2-trial.json" if path.parent.name in {"day4-7", "day5-2"} else "sampling-v2-trial.json"
    version = archive.get("version", "v1")
    selected = select_samples(archive)
    rows = archive["rounds"]
    s = selected["stats"]
    events = [e for r in rows for e in r["events"]]
    calls = [e for e in events if e["event"] == "model_call"]
    fallbacks = [e for e in events if e["event"] == "fallback"]
    lines = [
        "# 两讲后测验与讲解引用抽检",
        "",
        f"课程 python-list-dict · {version} · {archive['version_id']}。共 {len(rows)} 轮。详见[原始记录、提示词哈希和调用明细](sampling-{version}.json)。",
        "",
        "## 采样规则",
        "",
        "每轮使用新的内存课堂和独立检查点，不创建学生或占用活动课堂。按第一讲、第二讲、测验的顺序运行。按归档顺序分别取前 20 道模型题和前 20 条带编号的模型讲解陈述。未按答案或支持程度筛选。相同内容在不同课堂独立计数。",
        "",
        "题目按课堂和题号去重，陈述按课堂、消息及字符起点去重。同句多标记合并，排除代码下标和预置讲义。按版本和分块 UUID 回查 PostgreSQL，核对教材标题、正文后归档。文末按编号列出完整原文及消息，便于核对示例上下文。",
        "",
        f"可定位模型题 {s['Q']} 道，入选 {len(selected['Q'])}/20。可定位陈述 {s['C']} 条，入选 {len(selected['C'])}/20。整轮中断 {s['失败']}，重复记录 {s['重复']}，缺原文 {s['缺原文']}，模型调用错误 {sum(e['status']!='ok' for e in calls)} 次，降级 {len(fallbacks)} 次，预置题 {s['预置题']} 道，非模型讲解 {s['非模型讲解']} 条。",
        "",
        "4.7 分别人工判定范围和引用支持，各需至少 18/20。原文可定位仅代表具备评审条件。第三讲 missing_citation 单独追踪，不在本轮范围内。",
        "",
        "## 调用记录",
        "",
    ]
    if version == "v2":
        lines[8:8] = [
            f"本版排除带编号的问句 {s['问句']} 条。此前[试采]({trial})发现列表方法拼写与参数数量问题，增加静态校验后重新采集，试采未并入本批。",
            "",
        ]
    for model in sorted({e["model"] for e in calls}):
        subset = [e for e in calls if e["model"] == model]
        lines.append(
            f"- {model} 共 {len(subset)} 次，已报告输入 {sum(e.get('tokens_in') or 0 for e in subset)} token，输出 {sum(e.get('tokens_out') or 0 for e in subset)} token。"
        )
    lines += [
        "",
        "| 轮次 | 课堂 | 开始时间 | 两讲来源 | 出题来源 | 降级原因 |",
        "|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        reasons = [
            e.get("error_code", "未知") for e in r["events"] if e["event"] == "fallback"
        ]
        lines.append(
            f"| {i} | {r['session_id']} | {r['started']} | {', '.join(m['origin'] for m in r['messages'])} | {r.get('quiz_origin','未完成')} | {', '.join(reasons) or '无'} |"
        )
    lines += ["", "## 预置题及异常", "", *["- " + x for x in selected["issues"]], ""]
    sources = {}
    messages = {}

    def link(key):
        n = sources.setdefault(key, len(sources) + 1)
        return f"[原文 {n}](#source-{n}) · {key}"

    lines += ["## AC-03 · 已讲范围 kp1、kp2", ""]
    for i, ((sid, q), ids) in enumerate(selected["Q"], 1):
        lines += [
            f"### Q{i:02} · {q['kp_id']}",
            "",
            f"课堂 {sid} · {q['id']} · {link(ids[0])}",
            "",
            "~~~~",
            q["stem"],
            "~~~~",
            "",
        ]
        lines.extend(f"- {o['id']} · {o['text']}" for o in q["options"])
        lines += [
            "",
            f"答案 {q['answer']}。{q['explanation']}",
            "",
            "仅涉及已讲内容　待评 ｜ 答案有依据　待评 ｜ 原因　待评",
            "",
        ]
    lines += ["## AC-04 · 讲师陈述", ""]
    for i, ((sid, msg, pos, line, nums), ids) in enumerate(selected["C"], 1):
        mid = msg["id"]
        n = messages.setdefault(mid, (len(messages) + 1, msg))[0]
        lines += [
            f"### C{i:02} · {msg['role']} · {msg['kp_id']}",
            "",
            f"课堂 {sid} · [消息 {mid}](#message-{n}) · 偏移 {pos}",
            "",
            line,
            "",
        ]
        lines.extend(f"- 标记 [{num}] → {link(key)}" for num, key in zip(nums, ids))
        lines += ["", "原文支持陈述　待评 ｜ 原因　待评", ""]
    lines += ["## 原文索引", ""]
    for key, n in sources.items():
        title, text = archive["sources"][key]
        lines += [
            f'<a id="source-{n}"></a>',
            f"### 原文 {n} · {title}",
            "",
            key,
            "",
            "~~~~",
            text,
            "~~~~",
            "",
        ]
    lines += ["## 完整讲解上下文", ""]
    for n, msg in messages.values():
        lines += [
            f'<a id="message-{n}"></a>',
            f"### 消息 {n} · {msg['id']}",
            "",
            "~~~~",
            msg["text"],
            "~~~~",
            "",
        ]
    body = "\n".join(line.rstrip() for line in lines)
    if path.exists() and path.read_text(encoding="utf8") != body:
        raise ValueError("报告已存在且内容不同，请先归档已有评审")
    path.write_text(body, encoding="utf8")
    print(s)
