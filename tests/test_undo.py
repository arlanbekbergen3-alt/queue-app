from datetime import timedelta

import pytest
from sqlalchemy import update

from models.entry import EntryORM
from tests.test_correction_idempotency import completed
from tests.test_protocol import call_next
from tests.test_teacher_flow import entry_id, post, queue

API = "/api/v1/sessions"


async def undo(client, headers, code, eid, action):
    return await client.post(
        f"{API}/{code}/entries/{eid}/undo", headers=headers, json={"action": action}
    )


async def status_of(client, headers, code, name):
    entries = (await queue(client, headers, code))["entries"]
    return next((e["status"] for e in entries if e["name"] == name), None)


async def names(client, headers, code):
    entries = (await queue(client, headers, code))["entries"]
    return [e["name"] for e in entries if e["status"] == "waiting"]


async def age(db_session, eid, column, seconds):
    value = getattr(EntryORM, column)
    await db_session.execute(
        update(EntryORM)
        .where(EntryORM.id == eid)
        .values({column: value - timedelta(seconds=seconds)})
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_an_undone_call_puts_the_student_back_first_and_logs_it(
    client, make_teacher, make_session, join
):
    headers = await make_teacher("undo_call")
    code = await make_session(headers)
    for name in ("Anna", "Boris"):
        await join(code, name)
    anna = await entry_id(client, headers, code, "Anna")
    await post(client, headers, code, "next")

    response = await undo(client, headers, code, anna, "call")
    log = (await client.get(f"{API}/{code}/events-log", headers=headers)).json()

    assert response.status_code == 200 and response.json()["status"] == "waiting"
    assert response.json()["called_at"] is None
    assert await names(client, headers, code) == ["Anna", "Boris"]
    assert [(e["kind"], e["details"]["action"]) for e in log] == [("undo", "call")]
    again = await post(client, headers, code, "next")
    assert again.json()["name"] == "Anna"


@pytest.mark.asyncio
async def test_an_undone_finish_calls_the_student_again_and_restores_the_average(
    client, make_teacher, make_session, join, db_session
):
    headers = await make_teacher("undo_done")
    code = await make_session(headers)
    await join(code, "Anna")
    anna = await entry_id(client, headers, code, "Anna")
    before = (await queue(client, headers, code))["avg_service_seconds"]
    await post(client, headers, code, "next")
    await age(db_session, anna, "called_at", 600)
    await post(client, headers, code, "done", anna)
    changed = (await queue(client, headers, code))["avg_service_seconds"]

    response = await undo(client, headers, code, anna, "done")
    after = await queue(client, headers, code)

    assert changed != before
    assert response.status_code == 200 and response.json()["status"] == "called"
    assert abs(after["avg_service_seconds"] - before) <= 1


@pytest.mark.asyncio
async def test_an_undone_skip_returns_a_waiting_student_to_their_place_and_a_called_one_to_the_desk(
    client, make_teacher, make_session, join
):
    headers = await make_teacher("undo_skip")
    code = await make_session(headers)
    for name in ("Anna", "Boris", "Vera"):
        await join(code, name)
    anna = await entry_id(client, headers, code, "Anna")
    boris = await entry_id(client, headers, code, "Boris")

    await post(client, headers, code, "skip", boris)
    waiting_back = await undo(client, headers, code, boris, "skip")
    assert waiting_back.json()["status"] == "waiting"
    assert await names(client, headers, code) == ["Anna", "Boris", "Vera"]

    await post(client, headers, code, "next")
    await post(client, headers, code, "skip", anna)
    called_back = await undo(client, headers, code, anna, "skip")
    assert called_back.json()["status"] == "called"
    assert (await post(client, headers, code, "next")).json()["code"] == "already_serving"


@pytest.mark.asyncio
async def test_undo_is_refused_after_the_window_or_after_the_entry_moved_on(
    client, make_teacher, make_session, join, db_session
):
    headers = await make_teacher("undo_refused")
    code = await make_session(headers)
    for name in ("Anna", "Boris"):
        await join(code, name)
    anna = await entry_id(client, headers, code, "Anna")
    await post(client, headers, code, "next")

    await age(db_session, anna, "called_at", 60)
    late = await undo(client, headers, code, anna, "call")
    await post(client, headers, code, "done", anna)
    stale = await undo(client, headers, code, anna, "call")
    await post(client, headers, code, "next")
    busy = await undo(client, headers, code, anna, "done")
    wrong = await undo(client, headers, code, anna, "jump")

    assert (late.status_code, late.json()["code"]) == (409, "undo_expired")
    assert (stale.status_code, stale.json()["code"]) == (409, "undo_stale")
    assert (busy.status_code, busy.json()["code"]) == (409, "already_serving")
    assert wrong.status_code == 422


@pytest.mark.asyncio
async def test_only_the_owner_can_undo(client, make_teacher, make_session, join):
    headers = await make_teacher("undo_owner")
    other = await make_teacher("undo_stranger")
    code = await make_session(headers)
    await join(code, "Anna")
    anna = await entry_id(client, headers, code, "Anna")
    await post(client, headers, code, "next")

    response = await undo(client, other, code, anna, "call")

    assert response.status_code in (403, 404)
    assert await status_of(client, headers, code, "Anna") == "called"


@pytest.mark.asyncio
async def test_an_undone_call_keeps_the_drawn_questions_for_the_next_call(client, setup):
    ctx = await setup("undo_questions", students=2)
    first = await call_next(client, ctx)

    response = await undo(client, ctx["headers"], ctx["code"], first["entry_id"], "call")
    again = await call_next(client, ctx)

    assert response.status_code == 200
    assert again["id"] == first["id"]
    assert again["questions"] == first["questions"]


@pytest.mark.asyncio
async def test_a_graded_finish_cannot_be_undone_here(client, setup):
    ctx, sub, _ = await completed(client, setup, "undo_graded")

    response = await undo(client, ctx["headers"], ctx["code"], sub["entry_id"], "done")

    assert (response.status_code, response.json()["code"]) == (409, "undo_graded")
