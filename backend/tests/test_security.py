"""认证与课堂归属。测试路由不注册到正式应用。"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from runpy import run_path
from uuid import UUID, uuid4

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.auth import COOKIE, require_owned_session
from app.core.security import hash_password, token_hash, verify_password
from app.db.models import ClassroomSession, LoginSession, User
from app.main import build_app

ORIGIN = "http://localhost:5173"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
LOGOUT = "/api/auth/logout"


def test_password():
    password = uuid4().hex
    a, b = hash_password(password), hash_password(password)
    assert a != b and all(verify_password(password, x) for x in (a, b))
    assert not verify_password("wrong", a)
    for bad in (
        "fixture",
        a[:-1],
        a.replace("600000", "0"),
        a.replace("sha256", "other"),
    ):
        assert not verify_password(password, bad)


def error(response, status, code):
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_write_origin_and_redaction():
    with TestClient(build_app(None, ORIGIN, 1)) as client:
        for headers in (
            [],
            [("origin", ORIGIN + ".invalid")],
            [("origin", ORIGIN)] * 2,
        ):
            error(client.post(LOGIN, headers=headers), 403, "invalid_origin")
        error(client.put("/future", json={}), 403, "invalid_origin")
        secret = uuid4().hex
        response = client.post(
            LOGIN, headers={"origin": ORIGIN}, json={"password": secret}
        )
        error(response, 422, "invalid_request")
        assert secret not in response.text


def test_students(pg_room):
    seed = run_path(str(Path(__file__).resolve().parents[2] / "scripts/seed_users.py"))[
        "seed_users"
    ]
    passwords = [uuid4().hex, uuid4().hex]
    inputs = iter(passwords)
    with Session(pg_room.engine) as db, db.begin():
        assert seed(db, lambda _: next(inputs)) == 2
    with Session(pg_room.engine) as db, db.begin():
        assert seed(db, lambda _: next(inputs)) == 0
        owner = db.scalar(select(User).where(User.username == "student1"))
        room = db.get(ClassroomSession, UUID(pg_room.sid))
        room.user_id = owner.id
        profile = {"id": str(owner.id), "username": owner.username, "role": "student"}
        expected = [pg_room.sid, str(room.course_id), str(room.version_id)]

    app = build_app(pg_room.engine, ORIGIN, 2)
    reads = []

    @app.get("/api/test-ownership/{id}")
    def detail(room=Depends(require_owned_session)):
        reads.append(room.id)
        return [room.id, room.course_id, room.version_id]

    url = "/api/test-ownership/" + pg_room.sid
    headers = {"origin": ORIGIN}
    with (
        TestClient(app, headers=headers) as a,
        TestClient(app, headers=headers, base_url="https://testserver") as b,
    ):
        error(a.get(ME), 401, "unauthenticated")
        error(b.get(url), 401, "unauthenticated")
        for name in ("unknown", "student1"):
            error(
                a.post(LOGIN, json={"username": name, "password": "wrong"}),
                401,
                "invalid_credentials",
            )
        assert not pg_room.rows(LoginSession)
        for i, client in enumerate((a, b)):
            response = client.post(
                LOGIN, json={"username": f"student{i+1}", "password": passwords[i]}
            )
            assert response.status_code == 204 and not response.content
            attrs = set(response.headers["set-cookie"].lower().split("; ")[1:])
            assert {"httponly", "samesite=lax", "path=/", "max-age=7200"} <= attrs
            assert ("secure" in attrs) == bool(i)
        assert a.get(ME).json() == profile
        assert b.get(ME).json()["username"] == "student2"
        assert (
            a.get(url + "?thread_id=fake&course_id=fake&version_id=fake").json()
            == expected
        )
        denied = b.get(url)
        error(denied, 403, "forbidden")
        assert denied.json()["error"]["message"] == "无权访问该课堂"
        assert b.get("/api/test-ownership/" + str(uuid4())).json() == denied.json()
        assert reads == [UUID(pg_room.sid)]
        token = a.cookies[COOKIE]
        assert {row["token_hash"] for row in pg_room.rows(LoginSession)} == {
            token_hash(token),
            token_hash(b.cookies[COOKIE]),
        }
        error(a.post(LOGOUT, headers={"origin": "null"}), 403, "invalid_origin")
        assert a.get(ME).status_code == 200
        assert a.post(LOGOUT).status_code == 204 and COOKIE not in a.cookies
        error(
            a.get(ME, headers={"cookie": f"{COOKIE}={token}"}), 401, "unauthenticated"
        )
        assert b.get(ME).status_code == 200
        with pg_room.engine.begin() as conn:
            conn.execute(
                update(LoginSession).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=5)
                )
            )
        error(b.get(ME), 401, "unauthenticated")
        error(b.get(url), 401, "unauthenticated")
