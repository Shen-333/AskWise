"""真实出题路径。模型调用及范围校验共用客户端的两次尝试。"""

import asyncio
import json
import logging
from uuid import uuid4

from app.classroom.practice import split_lecture
from app.classroom.prompts.examiner import examiner_prompt
from app.classroom.quiz_validation import (
    ScopeError,
    paper_types,
    preset_quiz,
    resolve_hits,
    source_catalog,
    validate_quiz,
)
from app.classroom.schemas import QuizOutput
from app.llm.client import ModelClient

logger = logging.getLogger(__name__)


async def exam_lessons(state, repository):
    if repository is not None:
        texts = await asyncio.to_thread(repository.lecture_texts, state)
    else:
        texts = state.get("lecture_texts") or {
            msg.additional_kwargs.get("kp_id"): msg.content
            for msg in state.get("recent_messages", [])
            if msg.name == "lecturer"
        }
    return {
        kp: split_lecture(texts[kp])[0]
        for kp in state["taught_kps"] if texts.get(kp)
    }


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
    latest = state["taught_kps"][-1] if data.course.version == "v2" else None
    reason = None
    try:
        hits = await resources.retrieve(
            query="、".join(points.values()),
            course_id=state["course_id"],
            version_id=state["version_id"],
            kp_ids=list(points),
            top_k=max(6, 2 * len(points)),
        )
        sources = resolve_hits(data, catalog, hits)
        if latest and not any(src.code == latest for src in sources):
            reason = "missing_latest"
        if not sources:
            reason = "no_hits"
    except Exception as exc:
        reason = "retrieval:" + type(exc).__name__

    if not reason:
        client = (
            model
            if isinstance(model, ModelClient)
            else ModelClient(model, "examiner", 1800, schema=QuizOutput)
        )
        if client.schema is not QuizOutput:
            raise ValueError("出题客户端需配置 QuizOutput")
        lessons = await exam_lessons(state, repository) if latest else None
        prompt = examiner_prompt(
            points,
            state.get("confusion", []),
            sources,
            paper_types(len(taught)) if latest else None,
            lessons=lessons,
        )
        try:
            reply = await client.ainvoke(
                prompt,
                transform=lambda quiz: validate_quiz(
                    quiz, taught, sources, latest=latest, lessons=lessons
                ),
            )
            draft = json.loads(reply.content)
        except Exception as exc:
            reason = "examiner:" + type(exc).__name__
    if reason:
        logger.warning(
            "quiz_fallback",
            extra=dict(
                event="fallback",
                fallback_to="preset_quiz",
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
