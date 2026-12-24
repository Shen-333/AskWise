"""按题序校验作答与计算成绩，不依赖状态图或数据库。"""

from app.classroom.state import GradingResult


def validate_answers(questions: list[dict], answers: dict[str, str]) -> None:
    if not questions:
        raise ValueError("测验没有题目")
    blanks = {q["id"] for q in questions if q.get("type") == "fill_blank"}
    options = {q["id"]: {o["id"] for o in q["options"]} for q in questions}
    if len(options) != len(questions):
        raise ValueError("测验题目 ID 重复")
    for question_id, option_id in answers.items():
        if question_id not in options:
            raise ValueError(f"题目 {question_id} 不属于本次测验")
        if question_id in blanks:
            if (
                not isinstance(option_id, str)
                or len(option_id) > 64
                or "\n" in option_id
                or "\r" in option_id
            ):
                raise ValueError("填空只允许单行，最多 64 字符")
            continue
        if option_id not in options[question_id]:
            raise ValueError(f"选项 {option_id} 不属于题目 {question_id}")


def grade_answers(questions: list[dict], answers: dict[str, str]) -> GradingResult:
    """缺失题号视作漏答，按试卷顺序列出错题和首次出现的知识点。"""
    validate_answers(questions, answers)
    wrong_ids = []
    wrong_kps = []
    for question in questions:
        value = answers.get(question["id"], "")
        if question.get("type") == "fill_blank":
            value = value.strip()
        elif question["answer"] not in {o["id"] for o in question["options"]}:
            raise ValueError("标准答案不属于本题选项")
        if value != question["answer"]:
            wrong_ids.append(question["id"])
            wrong_kps.append(question["kp_id"])
    return {
        "score": len(questions) - len(wrong_ids),
        "total": len(questions),
        "wrong_question_ids": wrong_ids,
        "wrong_kps": list(dict.fromkeys(wrong_kps)),
    }
