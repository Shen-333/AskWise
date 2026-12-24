"""课堂载荷模型（对应 TRD 第 3～5、9 节）。

三类载荷：
- ActionPayload：学生动作，进入状态图之前校验；
- SubmissionPayload：交卷请求；
- QuizOutput：出题官返回的题目数组，单题可独立校验。

模型只做不依赖外部资源的字段与字段关系校验，不导入应用配置，
也不打开数据库连接，因此单元测试不需要密钥或数据库。
"""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    Field,
    RootModel,
    StringConstraints,
    field_validator,
    model_validator,
)

# 去掉首尾空白后必须非空的字符串
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# 出题官可用的题型
QuestionType = Literal["single_choice", "true_false", "fill_blank"]

# 判断题固定的两个选项文本
TRUE_FALSE_TEXTS = {"正确", "错误"}

# 提问长度上限与整份测验的题量范围（PRD 第 7 节、9.4 节）
QUESTION_MAX_LEN = 200
QUIZ_MIN_QUESTIONS = 3
QUIZ_MAX_QUESTIONS = 5


class ActionPayload(BaseModel):
    """学生的课堂动作。

    TRD 第 9 节的 HTTP 请求使用 action 字段，第 4 节的图节点读取 type，
    接口层负责转换。请求 ID 留给操作记录，不进入本模型。
    """

    type: Literal["ask", "continue", "quiz"]
    text: str | None = None

    @field_validator("text", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        """去掉问题首尾空白后再校验和保存。"""
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_ask_text(self) -> "ActionPayload":
        """只有提问动作必须带问题，其他动作可以不传。"""
        if self.type != "ask":
            return self
        if not self.text:
            raise ValueError("提问内容不能为空")
        if len(self.text) > QUESTION_MAX_LEN:
            raise ValueError(f"问题不能超过 {QUESTION_MAX_LEN} 字")
        return self


class SubmissionPayload(BaseModel):
    """交卷请求。

    允许部分作答：未作答的题目省略对应键，不要求每道题都有答案。
    题目和选项的归属校验需要本次测验的数据，由恢复节点完成。
    """

    request_id: NonEmptyStr
    answers: dict[str, str]


class QuizOption(BaseModel):
    """题目选项。同一道题内 ID 唯一，跨题可复用。"""

    id: NonEmptyStr
    text: NonEmptyStr


class QuizQuestion(BaseModel):
    """一道题。含答案和解析，交卷前不得整份返回给前端。"""

    type: QuestionType
    stem: NonEmptyStr
    options: list[QuizOption]
    answer: NonEmptyStr
    explanation: NonEmptyStr
    kp_id: NonEmptyStr
    source_ref: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def _check_options(self) -> "QuizQuestion":
        """校验选项与答案之间的关系，按题型检查选项数量。"""
        if self.type == "fill_blank":
            if (
                self.options
                or self.stem.count("___") != 1
                or "____" in self.stem
                or len(self.answer) > 64
                or len(self.answer.splitlines()) != 1
            ):
                raise ValueError("填空题需要一个空、无选项和单行标准答案")
            return self
        ids = [option.id for option in self.options]
        if len(set(ids)) != len(ids):
            raise ValueError("同一题内的选项 ID 不能重复")
        if len({option.text for option in self.options}) != len(ids):
            raise ValueError("同一题内选项内容不能重复")
        if self.answer not in ids:
            raise ValueError("答案必须是本题的选项 ID")

        if self.type == "single_choice":
            if len(self.options) != 4:
                raise ValueError("单选题必须有 4 个选项")
        else:
            texts = [option.text for option in self.options]
            if len(texts) != 2 or set(texts) != TRUE_FALSE_TEXTS:
                raise ValueError("判断题的选项必须恰好是「正确」和「错误」两项")
        return self


class QuizOutput(RootModel[list[QuizQuestion]]):
    """出题官的完整输出，对应 TRD 第 5 节规定的顶层 JSON 数组。"""

    @model_validator(mode="after")
    def _check_count(self) -> "QuizOutput":
        """整份测验按 PRD 生成 3～5 道题。"""
        count = len(self.root)
        if not QUIZ_MIN_QUESTIONS <= count <= QUIZ_MAX_QUESTIONS:
            raise ValueError(
                f"题目数量必须在 {QUIZ_MIN_QUESTIONS} 到 {QUIZ_MAX_QUESTIONS} 道之间"
            )
        return self
