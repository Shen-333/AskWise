"""将本次检索编号绑定到当前版本的教材分块，正式卷与预置卷分开校验。"""

import ast
import re
from collections import Counter
from dataclasses import dataclass
from uuid import uuid5

from app.classroom.schemas import QuizOutput, QuizQuestion
from app.llm.client import OutputError
from app.rag.ingest import Material
from app.rag.retriever import Hit


class QuizUnavailable(ValueError):
    """没有足够的已核实题目，不能进入答题阶段。"""


class ScopeError(OutputError):
    """题目涉及未讲知识点。"""


class SourceError(OutputError):
    """出处无效或与题目不匹配。"""


@dataclass(frozen=True)
class Source:
    code: str
    chunk_id: str
    content: str


def source_catalog(data: Material, taught: set[str]) -> dict[str, Source]:
    points = {p.name: p.id for p in data.course.knowledge_points if p.id in taught}
    if not taught or set(points.values()) != taught:
        raise ScopeError("已讲范围为空或含未知知识点")
    sources = {}
    for block in data.chunks:
        if block.heading in points:
            key = str(uuid5(data.version_id, str(block.seq)))
            sources[key] = Source(points[block.heading], key, block.content)
    return sources


def resolve_hits(
    data: Material, catalog: dict[str, Source], hits: list[Hit]
) -> list[Source]:
    """保留原命中顺序，拒绝跨版本、越界和索引内容过期。"""
    sources = []
    for hit in hits:
        src = catalog.get(hit.chunk_id)
        if src is None or src.content != hit.content:
            raise SourceError("检索分块不存在或内容不符")
        key = str(uuid5(data.course_id, "kp/" + src.code))
        if hit.kp_id not in (key, src.code):
            raise SourceError("分块知识点不匹配")
        sources.append(src)
    return sources


def paper_types(count: int, *, blank: bool = True) -> list[str]:
    if count < 1:
        raise ScopeError("未完成第一讲")
    types = ["single_choice"] * (2 if count == 1 else 3) + ["true_false"] * (
        1 if count < 3 else 2
    )

    if blank:
        types[0] = "fill_blank"
    return types


def check_code(stem: str):
    """仅检查本课的直线示例，不执行代码，不推断分支的输出。"""
    if re.search(r";\s*(if|for|while)\s", stem):
        raise OutputError("复合语句需要单独换行")
    for name, params in re.findall(r"\.(insert|append|app)\(([^()]*)\)", stem):
        try:
            call = ast.parse(f"f({params})", mode="eval").body
        except SyntaxError as exc:
            raise OutputError("方法参数格式错误") from exc
        if name == "app" or len(call.args) != {"insert": 2, "append": 1}[name]:
            raise OutputError("列表方法或参数个数错误")
    blocks = re.findall(r"```(?:python|py)?[ \t]*\n(.*?)```", stem, re.S)
    if not blocks:
        lines = [
            line
            for line in stem.splitlines()
            if re.match(
                r"^(?:\w+(?:\[.*\])?\s*=|print\(|del |\w+\.(?:append|insert)\()", line
            )
        ]
        if len(lines) > 1:
            blocks = ["\n".join(lines)]
    for block in blocks:
        try:
            tree = ast.parse(block.strip())
        except SyntaxError as exc:
            raise OutputError("题目代码语法错误") from exc
        if not all(
            isinstance(node, (ast.Expr, ast.Assign, ast.Delete)) for node in tree.body
        ):
            continue
        names = {"print", "len", "list", "dict", "str", "int", "bool"}
        prints = 0
        for node in tree.body:
            for part in ast.walk(node):
                if (
                    isinstance(part, ast.Name)
                    and isinstance(part.ctx, ast.Load)
                    and part.id not in names
                ):
                    raise OutputError("示例变量未定义")
            names.update(
                part.id
                for part in ast.walk(node)
                if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store)
            )
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "id", None) == "print"
            ):
                prints += 1
        if not prints and "输出" in stem:
            raise OutputError("输出题未提供打印语句")
        if len(blocks) == 1:
            for digit in re.findall(
                r"第([一二三四五1-5])次\s*(?:打印|输出|print)", stem
            ):
                if ("一二三四五12345".index(digit) % 5) + 1 > prints:
                    raise OutputError("题干打印次数与代码不符")



def _list_result(stem):
    """只推导单个字符串列表的直接替换与删除。遇到其他语法不作推断。"""
    blocks = re.findall(r"```(?:python|py)?[ \t]*\n(.*?)```", stem, re.S)
    if len(blocks) != 1 or "的值" not in stem:
        return None
    statements = ast.parse(blocks[0].strip()).body
    if not statements:
        return None
    match statements[0]:
        case ast.Assign(targets=[ast.Name(id=name)], value=ast.List(elts=items)):
            if not all(isinstance(e, ast.Constant) and type(e.value) is str for e in items):
                return None
            values = [e.value for e in items]
        case _:
            return None
    for stmt in statements[1:]:
        match stmt:
            case ast.Assign(targets=[target], value=ast.Constant(value=str() as value)):
                pass
            case ast.Delete(targets=[target]):
                value = None
            case _:
                return None
        match target:
            case ast.Subscript(value=ast.Name(id=var), slice=ast.Constant(value=index)):
                if var != name or type(index) is not int:
                    return None
            case _:
                return None
        if not 0 <= index < len(values):
            raise OutputError("列表修改下标越界")
        if value is None:
            del values[index]
        else:
            values[index] = value
    return values


def check_list_question(q, lessons=None):
    if q.kp_id not in {"kp1", "kp2"}:
        return
    text = " ".join([q.stem, *(o.text for o in q.options), q.explanation])
    if re.search(r"\[\s*-\d+\s*\]", text):
        raise ScopeError("本课程未讲负索引")
    if lessons is not None:
        lesson = lessons.get(q.kp_id, "")
        for term in ("insert", "append", "IndexError", "del"):
            if re.search(rf"(?<![a-zA-Z]){term}(?![a-zA-Z])", text) and term not in lesson:
                raise ScopeError("涉及讲义未介绍的列表操作")
    if q.type == "fill_blank" and re.search(r"\.insert\(\s*___\s*,", q.stem):
        if re.search(r"(?:索引|下标)\s*(?:为|是|=)?\s*\d+", q.stem):
            raise OutputError("题干直接给出了插入下标")
        if not re.search(r"第.{1,3}(?:位|个|项)|最前|首位|使.{0,20}(?:打印|输出|得到)", q.stem):
            raise OutputError("缺少明确的插入目标")
        if not re.fullmatch(r"0|[1-9][0-9]*", q.answer):
            raise OutputError("本课插入下标须为非负整数")
    if q.type != "single_choice" or q.kp_id != "kp2":
        return
    values = _list_result(q.stem)
    if values is None:
        return
    matches = []
    for option in q.options:
        try:
            parsed = ast.literal_eval(option.text.strip("` "))
        except (ValueError, SyntaxError):
            return  # 含自然语言描述的选项无法只按列表比较
        if not isinstance(parsed, list):
            return
        if parsed == values:
            matches.append(option.id)
    if matches != [q.answer]:
        raise OutputError("选项与列表修改结果不一致")


BRANCH = re.compile(r"(?<![a-zA-Z0-9_])(?:if|elif|else)(?![a-zA-Z0-9_])")


def check_teaching_scope(q: QuizQuestion, lessons: dict[str, str] | None):
    # 只检查新生成试卷，已有试卷和学生作答继续按原字符串规则判分。
    if q.type == "fill_blank" and q.answer.strip().startswith(("[", "{", "(")):
        raise OutputError("填空应为唯一短值，不能要求填写整个容器或表达式")
    if lessons is None:
        return
    lesson = lessons.get(q.kp_id, "")
    text = "\n".join([q.stem, *(o.text for o in q.options), q.explanation])
    if set(BRANCH.findall(text)) - set(BRANCH.findall(lesson)):
        raise ScopeError("条件分支未在本讲中介绍")


def validate_quiz(
    quiz: QuizOutput,
    taught: set[str],
    sources: list[Source],
    *,
    latest: str | None = None,
    lessons: dict[str, str] | None = None,
) -> list[dict]:
    """QuizOutput 已检查结构、题量、选项和唯一答案。另核对范围与出处。"""
    draft = []
    for question in quiz.root:
        if question.kp_id not in taught:
            raise ScopeError("题目涉及未讲知识点")
        if not 1 <= question.source_ref <= len(sources):
            raise SourceError("引用编号超出本次检索范围")
        source = sources[question.source_ref - 1]
        if source.code != question.kp_id:
            raise SourceError("题目与引用的知识点不符")
        draft.append(dict(question.model_dump(), chunk_id=source.chunk_id))
    if latest:
        if latest not in {q.kp_id for q in quiz.root}:
            raise ScopeError("缺少最新讲段")
        if Counter(q.type for q in quiz.root) != Counter(paper_types(len(taught))):
            raise OutputError("题型组合不符")
        if len({re.sub(r"\s+", "", q.stem) for q in quiz.root}) != len(draft):
            raise OutputError("重复题干")
        for q in quiz.root:
            check_teaching_scope(q, lessons)
            check_code(
                q.stem.replace("___", q.answer) if q.type == "fill_blank" else q.stem
            )
            check_list_question(q, lessons)
    return draft


def preset_quiz(
    data: Material, taught: set[str], catalog: dict[str, Source]
) -> list[dict]:
    """预置题的 source_ref 只指向该题自带的原文，不使用模型的检索顺序。"""
    rows = []
    for item in data.presets.questions:
        if item.kp_id not in taught:
            continue
        try:
            question = QuizQuestion.model_validate(item.model_dump())
            block, _ = data.source(item)
        except (ValueError, IndexError):
            continue
        key = str(uuid5(data.version_id, str(block.seq)))
        source = catalog.get(key)
        if source is not None and source.code == question.kp_id:
            rows.append(dict(question.model_dump(), chunk_id=key))
    if len(rows) < min(3, len(taught)) or not rows:
        raise QuizUnavailable("当前范围内没有足够的有效预置题，请重试")
    return rows[:5]


def public_questions(draft: list[dict]) -> list[dict]:
    """只投影已分配 ID 的公开题面，选项也按字段白名单组装。"""
    return [
        dict(
            id=q["id"],
            seq=i,
            type=q["type"],
            stem=q["stem"],
            kp_id=q["kp_id"],
            options=[dict(id=o["id"], text=o["text"]) for o in q["options"]],
        )
        for i, q in enumerate(draft, 1)
    ]
