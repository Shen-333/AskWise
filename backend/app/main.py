"""在 backend 目录运行 uvicorn app.main:create_app --factory --loop asyncio:SelectorEventLoop。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy import Engine, create_engine

from app.api import audio, auth, courses, sessions
from app.classroom.operations import Operations, open_graph
from app.core.logging import configure_logging, observe_writes
from app.core.errors import ApiError, error_response


def build_app(
    engine: Engine,
    site_origin: str,
    session_ttl_hours: int,
    *,
    graph_factory=open_graph,
) -> FastAPI:
    site_origin = site_origin.rstrip("/")
    if not site_origin.startswith(("http://", "https://")) or session_ttl_hours <= 0:
        raise ValueError("请检查 SITE_ORIGIN 和 SESSION_TTL_HOURS")
    if engine is not None:
        observe_writes(engine)
    operations = Operations(engine, graph_factory)

    @asynccontextmanager
    async def lifespan(app):
        if engine is not None:
            await operations.recover()
        try:
            yield
        finally:
            await asyncio.gather(*app.state.audio_tasks.values(), return_exceptions=True)
            await operations.close()

    app = FastAPI(lifespan=lifespan)
    app.state.audio_tasks = {}
    app.state.operations = operations
    app.state.engine = engine
    app.state.site_origin = site_origin
    app.state.ttl = timedelta(hours=session_ttl_hours)

    @app.middleware("http")
    async def check_origin(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.getlist(
            "origin"
        ) != [site_origin]:
            return error_response("invalid_origin")
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return error_response(exc.code)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # 框架默认错误可能包含原始请求体。
        return error_response("invalid_request")

    app.include_router(audio.router)
    app.include_router(auth.router)
    app.include_router(courses.router)
    app.include_router(sessions.router)
    app.include_router(sessions.chunks)
    return app


def create_app() -> FastAPI:
    from app.config import settings

    configure_logging()
    return build_app(
        create_engine(settings.database_url, hide_parameters=True),
        settings.site_origin,
        settings.session_ttl_hours,
    )
