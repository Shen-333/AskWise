"""课堂载荷模型的单元测试（任务 1.5）。

运行方式（在 backend/ 目录下）：
    uv run --locked python -m pytest tests/test_schemas.py -v
"""

import pytest
from pydantic import ValidationError

from app.classroom.schemas import (
    ActionPayload,
    QuizOutput,
    QuizQuestion,
    SubmissionPayload,
)


def valid_single_choice() -> dict:
    """一份合法的四选一题，各个用例只改动目标字段。"""
    return {
        "type": "single_choice",
        "stem": "列表的索引从几开始？",
        "options": [
            {"id": "A", "text": "0"},
            {"id": "B", "text": "1"},
            {"id": "C", "text": "2"},
            {"id": "D", "text": "3"},
        ],
        "answer": "A",
        "explanation": "列表的索引从 0 开始，第一个元素的下标是 0。",
        "kp_id": "kp1",
        "source_ref": 1,
    }


def valid_true_false() -> dict:
    """一份合法的判断题，各个用例只改动目标字段。"""
    return {
        "type": "true_false",
        "stem": "列表可以按下标取出指定位置的元素。",
        "options": [
            {"id": "T", "text": "正确"},
            {"id": "F", "text": "错误"},
        ],
        "answer": "T",
        "explanation": "列表用索引按下标取值。",
        "kp_id": "kp2",
        "source_ref": 2,
    }


def error_messages(exc: ValidationError) -> str:
    """把校验错误的原因拼成一段文字，便于断言具体原因。"""
    return "；".join(error["msg"] for error in exc.errors())


class TestActionPayload:
    """学生动作。"""

    def test_ask_with_201_chinese_chars_rejected(self):
        """手册必测：提问超过 200 字被拒绝，原因是问题超长。"""
        with pytest.raises(ValidationError) as exc_info:
            ActionPayload(type="ask", text="问" * 201)
        assert "200" in error_messages(exc_info.value)

    def test_ask_with_exactly_200_chars_passed(self):
        payload = ActionPayload(type="ask", text="问" * 200)
        assert len(payload.text) == 200

    def test_ask_with_blank_text_rejected(self):
        with pytest.raises(ValidationError) as exc_info:
            ActionPayload(type="ask", text="   ")
        assert "不能为空" in error_messages(exc_info.value)

    def test_ask_without_text_rejected(self):
        with pytest.raises(ValidationError) as exc_info:
            ActionPayload(type="ask")
        assert "不能为空" in error_messages(exc_info.value)

    def test_ask_text_trimmed(self):
        payload = ActionPayload(type="ask", text="  为什么索引从 0 开始？  ")
        assert payload.text == "为什么索引从 0 开始？"

    def test_continue_and_quiz_without_text_passed(self):
        assert ActionPayload(type="continue").text is None
        assert ActionPayload(type="quiz").text is None

    def test_unknown_action_rejected(self):
        with pytest.raises(ValidationError):
            ActionPayload(type="submit")


class TestSubmissionPayload:
    """交卷载荷。"""

    def test_partial_answers_passed(self):
        """允许部分作答，未作答的题目省略对应键。"""
        payload = SubmissionPayload(request_id="req-1", answers={"qq1": "A"})
        assert payload.answers == {"qq1": "A"}

    def test_missing_request_id_rejected(self):
        with pytest.raises(ValidationError):
            SubmissionPayload(answers={"qq1": "A"})

    def test_blank_request_id_rejected(self):
        with pytest.raises(ValidationError):
            SubmissionPayload(request_id="   ", answers={})


class TestQuizQuestion:
    """单题校验。"""

    def test_valid_single_choice_passed(self):
        question = QuizQuestion.model_validate(valid_single_choice())
        assert len(question.options) == 4

    def test_valid_true_false_passed(self):
        question = QuizQuestion.model_validate(valid_true_false())
        assert [option.text for option in question.options] == ["正确", "错误"]

    def test_duplicate_option_ids_rejected(self):
        """手册必测：选项 ID 为 A、B、B、D 时被拒绝，原因是 ID 重复。"""
        data = valid_single_choice()
        data["options"] = [
            {"id": "A", "text": "0"},
            {"id": "B", "text": "1"},
            {"id": "B", "text": "2"},
            {"id": "D", "text": "3"},
        ]
        with pytest.raises(ValidationError) as exc_info:
            QuizQuestion.model_validate(data)
        assert "不能重复" in error_messages(exc_info.value)

    def test_answer_not_in_options_rejected(self):
        data = valid_single_choice()
        data["answer"] = "E"
        with pytest.raises(ValidationError) as exc_info:
            QuizQuestion.model_validate(data)
        assert "选项 ID" in error_messages(exc_info.value)

    def test_single_choice_without_four_options_rejected(self):
        data = valid_single_choice()
        data["options"] = data["options"][:3]
        with pytest.raises(ValidationError) as exc_info:
            QuizQuestion.model_validate(data)
        assert "4 个选项" in error_messages(exc_info.value)

    def test_true_false_with_wrong_option_texts_rejected(self):
        data = valid_true_false()
        data["options"] = [
            {"id": "T", "text": "对"},
            {"id": "F", "text": "错"},
        ]
        with pytest.raises(ValidationError) as exc_info:
            QuizQuestion.model_validate(data)
        assert "判断题" in error_messages(exc_info.value)

    def test_source_ref_starting_from_zero_rejected(self):
        data = valid_single_choice()
        data["source_ref"] = 0
        with pytest.raises(ValidationError):
            QuizQuestion.model_validate(data)


class TestQuizOutput:
    """整份测验的题量校验。"""

    @staticmethod
    def make_questions(count: int) -> list[dict]:
        return [valid_single_choice() for _ in range(count)]

    @pytest.mark.parametrize("count", [2, 6])
    def test_invalid_count_rejected(self, count):
        with pytest.raises(ValidationError) as exc_info:
            QuizOutput.model_validate(self.make_questions(count))
        assert "3" in error_messages(exc_info.value)
        assert "5" in error_messages(exc_info.value)

    @pytest.mark.parametrize("count", [3, 5])
    def test_valid_count_passed(self, count):
        quiz = QuizOutput.model_validate(self.make_questions(count))
        assert len(quiz.root) == count
