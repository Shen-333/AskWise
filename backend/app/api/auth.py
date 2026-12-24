"""登录、退出和课堂访问控制。"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.security import hash_password, new_token, token_hash, verify_password
from app.db.models import ClassroomSession, LoginSession, User

router = APIRouter(prefix="/api/auth")
COOKIE = "askwise_session"
# 未知账号也执行一次相同成本的密码校验。
_DUMMY_HASH = hash_password(new_token())


class Credentials(BaseModel):
    username: str = Field(max_length=128)
    password: SecretStr = Field(max_length=1024)


class Profile(BaseModel):
    id: UUID
    username: str
    role: str


def get_db(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as db:
        yield db


Database = Annotated[Session, Depends(get_db)]


def get_current_user(request: Request, db: Database) -> User:
    token = request.cookies.get(COOKIE)
    if not token:
        raise ApiError("unauthenticated")
    user = db.scalar(
        select(User)
        .join(LoginSession)
        .where(
            LoginSession.token_hash == token_hash(token),
            LoginSession.expires_at > func.now(),
        )
    )
    if user is None:
        raise ApiError("unauthenticated")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_owned_session(
    session_id: Annotated[UUID, Path(alias="id")], user: CurrentUser, db: Database
) -> ClassroomSession:
    """后续操作只使用返回记录的 id、course_id 和 version_id。"""
    room = db.scalar(
        select(ClassroomSession).where(
            ClassroomSession.id == session_id, ClassroomSession.user_id == user.id
        )
    )
    if room is None:
        raise ApiError("forbidden")
    return room


def _revoke(request: Request, db: Session) -> None:
    if token := request.cookies.get(COOKIE):
        db.execute(
            delete(LoginSession).where(LoginSession.token_hash == token_hash(token))
        )


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.app.state.site_origin.startswith(
        "https://"
    )


@router.post("/login", status_code=204)
def login(body: Credentials, request: Request, response: Response, db: Database):
    user = db.scalar(select(User).where(User.username == body.username))
    valid = verify_password(
        body.password.get_secret_value(), user.password_hash if user else _DUMMY_HASH
    )
    if not valid or user is None:
        raise ApiError("invalid_credentials")
    _revoke(request, db)
    token = new_token()
    ttl = request.app.state.ttl
    db.add(
        LoginSession(
            user_id=user.id,
            token_hash=token_hash(token),
            expires_at=datetime.now(UTC) + ttl,
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(ttl.total_seconds()),
        path="/",
        httponly=True,
        samesite="lax",
        secure=_secure(request),
    )


@router.get("/me", response_model=Profile)
def me(user: CurrentUser):
    return user


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Database):
    _revoke(request, db)
    db.commit()
    response.delete_cookie(
        COOKIE, path="/", httponly=True, samesite="lax", secure=_secure(request)
    )
