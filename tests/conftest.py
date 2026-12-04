import os
import re

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from core.config import settings
from core.ratelimit import hourly_limiter, limiter
from core.readiness import expected_revision
from core.security import pwd_context
from db.base import Base
from db.database import get_db
from main import app
from services import entry_index, presence
from services.ai_drafts import runtime as ai_runtime
from services.auth import login_guard
from services.live import gateway
from services.push import dispatcher as push_dispatcher

API = "/api/v1"

APP_DATABASE_URL = make_url(settings.DATABASE_URL)
# Every pytest process gets its own databases, so two runs at once (say unit tests and
# e2e) no longer drop each other's tables. TEST_DB_SUFFIX pins the name if needed.
# Under pytest-xdist (pytest -n 4) every worker is its own process with its own databases,
# named after the run and the worker; workers of one run never drop each other's databases.
XDIST_RUN = re.sub(r"[^a-z0-9]", "", os.environ.get("PYTEST_XDIST_TESTRUNUID", "").lower())[:8]
XDIST_WORKER = re.sub(r"[^a-z0-9]", "", os.environ.get("PYTEST_XDIST_WORKER", "").lower())
RUN_SUFFIX = re.sub(r"[^a-z0-9_]", "", os.environ.get("TEST_DB_SUFFIX", "").lower()) or (
    f"x{XDIST_RUN}_{XDIST_WORKER}" if XDIST_RUN and XDIST_WORKER else str(os.getpid())
)
TEST_DB_PREFIXES = ("queue_test_", "queue_e2e_", "queue_migration_test_")
TEST_DATABASE_URL = APP_DATABASE_URL.set(database=f"queue_test_{RUN_SUFFIX}")

assert TEST_DATABASE_URL.database != APP_DATABASE_URL.database

pwd_context.update(bcrypt__rounds=4)

engine = create_async_engine(TEST_DATABASE_URL, echo=False, pool_size=20, max_overflow=20)
TestingSessionLocal = async_sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)


async def override_get_db():
    async with TestingSessionLocal() as db:
        try:
            yield db
        except Exception:
            await db.rollback()
            raise


app.dependency_overrides[get_db] = override_get_db
gateway.session_factory = TestingSessionLocal
push_dispatcher.session_factory = TestingSessionLocal
ai_runtime.session_factory = TestingSessionLocal


def admin_engine():
    return create_async_engine(
        TEST_DATABASE_URL.set(database="postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )


async def drop_abandoned_test_databases(conn) -> None:
    # Left by runs that were killed. A plain DROP (no FORCE) fails on a database that
    # another live run is connected to, so only abandoned ones go.
    names = (await conn.execute(text("SELECT datname FROM pg_database"))).scalars()
    for name in names:
        if not name.startswith(TEST_DB_PREFIXES) or name.endswith("_" + RUN_SUFFIX):
            continue
        if XDIST_RUN and f"_x{XDIST_RUN}_" in name:
            continue
        try:
            await conn.execute(text(f'DROP DATABASE "{name}"'))
        except Exception:
            pass


async def create_test_database():
    admin = admin_engine()
    async with admin.connect() as conn:
        await drop_abandoned_test_databases(conn)
        await conn.execute(
            text(f'DROP DATABASE IF EXISTS "{TEST_DATABASE_URL.database}" WITH (FORCE)')
        )
        await conn.execute(text(f'CREATE DATABASE "{TEST_DATABASE_URL.database}"'))
    await admin.dispose()


async def drop_test_database():
    admin = admin_engine()
    async with admin.connect() as conn:
        await conn.execute(
            text(f'DROP DATABASE IF EXISTS "{TEST_DATABASE_URL.database}" WITH (FORCE)')
        )
    await admin.dispose()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def prepare_database():
    await create_test_database()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        await conn.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        )
        await conn.execute(
            text("INSERT INTO alembic_version VALUES (:rev)"), {"rev": expected_revision()}
        )
    yield
    await engine.dispose()
    await drop_test_database()


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    limiter.reset()
    hourly_limiter.reset()
    presence.guard.reset()
    login_guard.reset()
    entry_index.clear()


@pytest_asyncio.fixture
async def db_session():
    async with TestingSessionLocal() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def make_teacher(client):
    async def _make(username: str, password: str = "password123") -> dict:
        response = await client.post(
            "/api/v1/auth/register",
            json={
                "username": username,
                "password": password,
                "invite_code": settings.TEACHER_INVITE_CODE,
            },
        )
        assert response.status_code == 201, response.text
        response = await client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        assert response.status_code == 200
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _make


@pytest.fixture
def make_session(client):
    async def _make(headers: dict, title: str = "Lab 1") -> str:
        response = await client.post("/api/v1/sessions", headers=headers, json={"title": title})
        assert response.status_code == 201, response.text
        return response.json()["code"]

    return _make


@pytest.fixture
def join(client):
    async def _join(code: str, name: str, token: str | None = None) -> dict:
        token = token or name.ljust(16, "x")
        response = await client.post(
            f"/api/v1/sessions/{code}/join", json={"name": name, "token": token}
        )
        assert response.status_code == 200, response.text
        return {**response.json(), "token": token}

    return _join


@pytest.fixture
def setup(client, make_teacher, make_session, join):
    async def _setup(
        username: str,
        *,
        questions: int = 6,
        criteria: tuple[tuple[str, int], ...] = (("Код", 5), ("Защита", 5)),
        students: int = 1,
        per_submission: int = 3,
    ):
        headers = await make_teacher(username)
        response = await client.post(
            f"{API}/assignments",
            headers=headers,
            json={"title": f"Работа {username}", "questions_per_submission": per_submission},
        )
        assert response.status_code == 201, response.text
        assignment = response.json()
        for i in range(questions):
            r = await client.post(
                f"{API}/assignments/{assignment['id']}/questions",
                headers=headers,
                json={"text": f"Вопрос {i}", "difficulty": 1 + i % 3, "topic": "t"},
            )
            assert r.status_code == 201, r.text
        crit = []
        for name, points in criteria:
            r = await client.post(
                f"{API}/assignments/{assignment['id']}/criteria",
                headers=headers,
                json={"name": name, "max_points": points},
            )
            assert r.status_code == 201, r.text
            crit.append(r.json())
        code = await make_session(headers)
        r = await client.put(
            f"{API}/sessions/{code}/assignment",
            headers=headers,
            json={"assignment_id": assignment["id"]},
        )
        assert r.status_code == 204, r.text
        joined = [await join(code, f"{username}-s{i}") for i in range(students)]
        return {
            "headers": headers,
            "assignment": assignment,
            "criteria": crit,
            "code": code,
            "students": joined,
        }

    return _setup
