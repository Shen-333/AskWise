"""第 1 天模拟课堂的示范数据与模型构建（任务 1.7）。

示范课内容集中在这里，测试和命令行脚本共用；
通用模拟模型不写死课程名，也不知道自己扮演哪个角色。
"""

import json
from pathlib import Path
from dataclasses import dataclass, field

from app.classroom.llm_mock import MockChatModel

# 每个讲段对应的知识点 ID，索引 0 是第 1 讲
SEGMENT_KPS = ["kp1", "kp2"]
TOTAL_SEGMENTS = len(SEGMENT_KPS)

# ---- 讲师两讲、助教一答 ----

LECTURE_1 = """列表用方括号创建，可以一次存放多个元素。

```python
items = ["苹果", "梨"]
print(items[1])
```

打印结果是「梨」。索引从 0 开始，`items[0]` 是「苹果」，`items[1]` 才是「梨」。[1]
"""

LECTURE_2 = """列表支持修改，append 把新元素追加到末尾。

```python
items = ["苹果", "梨"]
items.append("桃")
print(items)
```

打印结果是 ["苹果", "梨", "桃"]，原来的两个元素保持不变。[1]
"""

LECTURES = [LECTURE_1, LECTURE_2]

ANSWER_1 = (
    "因为索引从 0 开始：items[0] 是「苹果」，items[1] 才是「梨」，"
    "所以取到的是第二个元素。[1]"
)

ANSWERS = [ANSWER_1]

# ---- 出题官：讲完两讲后的整份测验 ----

QUIZ_QUESTIONS = [
    {
        "type": "single_choice",
        "stem": '执行 items = ["苹果", "梨"] 后，items[1] 的值是什么？',
        "options": [
            {"id": "A", "text": "苹果"},
            {"id": "B", "text": "梨"},
            {"id": "C", "text": "列表长度"},
            {"id": "D", "text": "报错"},
        ],
        "answer": "B",
        "explanation": "索引从 0 开始，下标 1 对应第二个元素「梨」。",
        "kp_id": "kp1",
        "source_ref": 1,
    },
    {
        "type": "true_false",
        "stem": "append 会把新元素添加到列表末尾。",
        "options": [
            {"id": "T", "text": "正确"},
            {"id": "F", "text": "错误"},
        ],
        "answer": "T",
        "explanation": "append 把元素追加到列表末尾。",
        "kp_id": "kp2",
        "source_ref": 1,
    },
    {
        "type": "single_choice",
        "stem": '执行 items.append("桃") 后，items 的最后一个元素是什么？',
        "options": [
            {"id": "A", "text": "苹果"},
            {"id": "B", "text": "梨"},
            {"id": "C", "text": "桃"},
            {"id": "D", "text": "空"},
        ],
        "answer": "C",
        "explanation": 'append 把「桃」加在末尾，列表变成 ["苹果", "梨", "桃"]。',
        "kp_id": "kp2",
        "source_ref": 1,
    },
]

QUIZ_JSON = json.dumps(QUIZ_QUESTIONS, ensure_ascii=False)

# ---- 出题官：只讲完第 1 讲时的测验，题目只涉及 kp1 ----

QUIZ_KP1_QUESTIONS = [
    {
        "type": "single_choice",
        "stem": '执行 items = ["苹果", "梨"] 后，items[0] 的值是什么？',
        "options": [
            {"id": "A", "text": "苹果"},
            {"id": "B", "text": "梨"},
            {"id": "C", "text": "列表长度"},
            {"id": "D", "text": "报错"},
        ],
        "answer": "A",
        "explanation": "索引从 0 开始，items[0] 是第一个元素「苹果」。",
        "kp_id": "kp1",
        "source_ref": 1,
    },
    {
        "type": "true_false",
        "stem": "列表的索引从 0 开始。",
        "options": [
            {"id": "T", "text": "正确"},
            {"id": "F", "text": "错误"},
        ],
        "answer": "T",
        "explanation": "列表索引从 0 开始，第一个元素的下标是 0。",
        "kp_id": "kp1",
        "source_ref": 1,
    },
    {
        "type": "single_choice",
        "stem": '要取出 items = ["苹果", "梨"] 中的第二个元素，正确的写法是？',
        "options": [
            {"id": "A", "text": "items[0]"},
            {"id": "B", "text": "items[1]"},
            {"id": "C", "text": "items(1)"},
            {"id": "D", "text": "items{1}"},
        ],
        "answer": "B",
        "explanation": "列表用方括号加索引取值，第二个元素的下标是 1。",
        "kp_id": "kp1",
        "source_ref": 1,
    },
]

QUIZ_KP1_JSON = json.dumps(QUIZ_KP1_QUESTIONS, ensure_ascii=False)


@dataclass
class MockExaminer:
    """按出题时的已讲范围选卷，两份脚本的游标互相独立。"""

    first: MockChatModel = field(
        default_factory=lambda: MockChatModel(
            role="examiner", responses=[QUIZ_KP1_JSON]
        )
    )
    full: MockChatModel = field(
        default_factory=lambda: MockChatModel(role="examiner", responses=[QUIZ_JSON])
    )

    def __call__(self, taught_kps: frozenset[str]) -> MockChatModel:
        if taught_kps == {"kp1"}:
            return self.first
        if taught_kps == set(SEGMENT_KPS):
            return self.full
        raise ValueError(f"没有匹配已讲范围的模拟测验：{sorted(taught_kps)}")

    @property
    def call_count(self) -> int:
        return self.first.call_count + self.full.call_count


@dataclass
class ScenarioModels:
    """一次课堂使用的三个角色模型，课堂之间不共享实例。"""

    lecturer: MockChatModel
    assistant: MockChatModel
    examiner: MockExaminer


def build_mock_models(
    next_segment: int = 1,
    question_seq: int = 0,
) -> ScenarioModels:
    """按课堂进度重建三个角色的模拟模型。

    重启后脚本游标从 0 开始，所以只在创建实例时切片：
    讲师从第 next_segment 讲开始，助教从第 question_seq 次回答开始。

    出题时再根据课堂状态选卷，续课时无需预判学生的下一步动作。
    """
    return ScenarioModels(
        lecturer=MockChatModel(
            role="lecturer",
            responses=LECTURES[next_segment - 1 :],
        ),
        assistant=MockChatModel(
            role="assistant",
            responses=ANSWERS[question_seq:],
        ),
        examiner=MockExaminer(),
    )


def teaching_quiz(taught_kps: frozenset[str]) -> list[dict]:
    """与浏览器共享 v2 脚本，仅接受从第一讲开始的连续已讲范围。"""
    from app.classroom.schemas import QuizOutput

    folder = Path(__file__).resolve().parents[3] / "courses/python-list-dict-v2"
    bank = json.loads((folder / "mock-quiz.json").read_text(encoding="utf8"))
    n = len(taught_kps)
    if not 1 <= n <= len(bank["plans"]) or taught_kps != {
        f"kp{i}" for i in range(1, n + 1)
    }:
        raise ValueError("无效的已讲范围")
    keys = bank["plans"][n - 1]
    questions = QuizOutput.model_validate([bank["questions"][key] for key in keys])
    return [
        dict(q, id=key) for key, q in zip(keys, questions.model_dump(), strict=True)
    ]
