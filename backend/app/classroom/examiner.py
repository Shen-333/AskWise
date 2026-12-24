"""真实出题路径。模型调用及范围校验共用客户端的两次尝试。"""

import asyncio
import json
import logging
from uuid import uuid4

from app.classroom.prompts.examiner import examiner_prompt
from app.classroom.quiz_validation import (
    ScopeError,
    preset_quiz,
    resolve_hits,
    source_catalog,
    validate_quiz,
)
from app.classroom.schemas import QuizOutput
from app.llm.client import ModelClient

logger = logging.getLogger(__name__)


async def generate_exam(model, resources, state, repository=None):
    data = resources.material
    if (str(data.course_id), str(data.version_id)) != (
        state["course_id"],
        state["version_id"],
    ):
        raise ScopeError("课程或资料版本不匹配")
    taught = set(state["taught_kps"])
    catalog = source_catalog(data, taught)
    if repository is not None:
        # 持久化模式下先核查数据库原文，写事务内再次检查归属。
        stored = await asyncio.to_thread(repository.question_sources, state)
        catalog = {
            k: s for k, s in catalog.items() if stored.get(k) == (s.code, s.content)
        }

    points = {p.id: p.name for p in data.course.knowledge_points if p.id in taught}
    reason = None
    try:
        hits = await resources.retrieve(
            query="、".join(points.values()),
            course_id=state["course_id"],
            version_id=state["version_id"],
            kp_ids=list(points),
            top_k=6,
        )
        sources = resolve_hits(data, catalog, hits)
        if not sources:
            reason = "no_hits"
    except Exception as exc:
        reason = "retrieval:" + type(exc).__name__

    if not reason:
        client = (
            model
            if isinstance(model, ModelClient)
            else ModelClient(model, "examiner", 900, schema=QuizOutput)
        )
        if client.schema is not QuizOutput:
            raise ValueError("出题客户端需配置 QuizOutput")
        prompt = examiner_prompt(points, state.get("confusion", []), sources)
        try:
            reply = await client.ainvoke(
                prompt, transform=lambda quiz: validate_quiz(quiz, taught, sources)
            )
            draft = json.loads(reply.content)
        except Exception as exc:
            reason = "examiner:" + type(exc).__name__
    if reason:
        logger.warning(
            "quiz_fallback",
            extra=dict(
                event="fallback",
                node="examiner",
                session_id=state["session_id"],
                error_code=reason,
            ),
        )
        draft = preset_quiz(data, taught, catalog)
    return dict(
        quiz_op_id=f"quiz-op-{uuid4().hex}",
        quiz_origin="preset" if reason else "model",
        quiz_draft=draft,
    )
