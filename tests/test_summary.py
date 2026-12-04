from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from models.entry import EntryORM
from tests.test_correction_idempotency import completed
from tests.test_teacher_flow import entry_id, post

API = "/api/v1/sessions"


async def summary(client, headers, code):
    response = await client.get(f"{API}/{code}/summary", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def set_times(db_session, eid, **values):
    await db_session.execute(update(EntryORM).where(EntryORM.id == eid).values(**values))
    await db_session.commit()


@pytest.mark.asyncio
async def test_the_summary_counts_the_lesson_and_lists_who_has_to_come_back(
    client, make_teacher, make_session, join, db_session
):
    headers = await make_teacher("sum_main")
    code = await make_session(headers)
    for name in ("Anna", "Boris", "Vera", "Gleb", "Dina"):
        await join(code, name)
    ids = {n: await entry_id(client, headers, code, n) for n in ("Anna", "Boris", "Vera", "Gleb")}

    await post(client, headers, code, "next")
    await post(client, headers, code, "done", ids["Anna"])
    await post(client, headers, code, "next")
    await post(client, headers, code, "done", ids["Boris"])
    await post(client, headers, code, "skip", ids["Vera"])
    await client.post(f"{API}/{code}/leave", headers={"X-Entry-Token": "Gleb".ljust(16, "x")})
    start = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    await set_times(
        db_session,
        ids["Anna"],
        joined_at=start,
        called_at=start + timedelta(minutes=2),
        finished_at=start + timedelta(minutes=8),
    )
    await set_times(
        db_session,
        ids["Boris"],
        joined_at=start,
        called_at=start + timedelta(minutes=8),
        finished_at=start + timedelta(minutes=18),
    )

    data = await summary(client, headers, code)

    assert (data["joined"], data["done"], data["skipped"], data["left"], data["waiting"]) == (
        5,
        2,
        1,
        1,
        1,
    )
    assert data["answer_seconds"] == {"count": 2, "mean": 480, "median": 480, "max": 600}
    assert data["wait_seconds"]["max"] == 480
    assert data["per_hour"] == 7.5
    assert [(p["name"], p["status"]) for p in data["unserved"]] == [
        ("Vera", "skipped"),
        ("Gleb", "left"),
        ("Dina", "waiting"),
    ]
    assert data["grades"] is None


@pytest.mark.asyncio
async def test_a_student_who_came_back_and_finished_is_not_on_the_list(
    client, make_teacher, make_session, join
):
    headers = await make_teacher("sum_back")
    code = await make_session(headers)
    await join(code, "Anna", token="a" * 16)
    first = await entry_id(client, headers, code, "Anna")
    await client.post(f"{API}/{code}/leave", headers={"X-Entry-Token": "a" * 16})
    await join(code, "anna ", token="b" * 16)
    await post(client, headers, code, "next")
    entries = (await client.get(f"{API}/{code}/queue", headers=headers)).json()["entries"]
    second = next(e["id"] for e in entries if e["status"] == "called")
    await post(client, headers, code, "done", second)

    data = await summary(client, headers, code)

    assert first != second
    assert (data["joined"], data["entries"], data["done"]) == (1, 2, 1)
    assert data["unserved"] == []


@pytest.mark.asyncio
async def test_graded_sessions_add_a_line_about_points(client, setup):
    ctx, _, _ = await completed(client, setup, "sum_grades", students=2)

    data = await summary(client, ctx["headers"], ctx["code"])

    assert data["grades"] == {"completed": 1, "mean_points": 4.0, "max_points": 10}
    assert [p["status"] for p in data["unserved"]] == ["waiting"]


@pytest.mark.asyncio
async def test_an_empty_session_has_a_summary_and_strangers_get_none(
    client, make_teacher, make_session
):
    headers = await make_teacher("sum_empty")
    other = await make_teacher("sum_other")
    code = await make_session(headers)

    data = await summary(client, headers, code)
    foreign = await client.get(f"{API}/{code}/summary", headers=other)

    assert (data["joined"], data["per_hour"], data["answer_seconds"]["count"]) == (0, None, 0)
    assert foreign.status_code == 404
