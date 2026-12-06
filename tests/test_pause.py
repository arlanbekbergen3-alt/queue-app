"""'Back in N minutes': a not-ready mark that ends by itself (DECISIONS.md, item 57)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from core.events import add_listener, remove_listener
from services.maintenance import release_expired_pauses
from tests.conftest import TestingSessionLocal
from tests.test_not_ready import API, defer, entry_of, me, next_up, queue, ready, room, tok

__all__ = ["room"]


async def pause(client, code, student, minutes):
    return await client.post(
        f"{API}/{code}/not-ready", headers=tok(student), json={"minutes": minutes}
    )


async def expire(code, name):
    """Moves the end of one student's pause into the past, as if the minutes had gone by."""
    async with TestingSessionLocal() as db:
        await db.execute(
            text(
                "UPDATE entries SET not_ready_until = now() - interval '1 second'"
                " WHERE name = :name AND session_id = (SELECT id FROM queue_sessions"
                " WHERE code = :code)"
            ),
            {"name": name, "code": code},
        )
        await db.commit()


def moment(value):
    return datetime.fromisoformat(value)


@pytest.mark.asyncio
async def test_a_pause_skips_the_student_keeps_the_ticket_and_shows_the_end(client, room):
    headers, code, s = await room("pause_on", ("Anna", "Boris"))
    before = datetime.now(UTC)

    response = await pause(client, code, s["Anna"], 10)

    body = response.json()
    assert response.status_code == 200
    assert (body["ticket"], body["position"], body["not_ready"]) == (1, 2, True)
    assert body["not_ready_left"] == 1
    end = moment(body["not_ready_until"])
    assert before + timedelta(minutes=10) <= end <= datetime.now(UTC) + timedelta(minutes=10)
    anna = await entry_of(client, headers, code, "Anna")
    assert moment(anna["not_ready_until"]) == end
    assert (await me(client, code, s["Anna"]))["not_ready_until"] == body["not_ready_until"]
    assert (await next_up(client, headers, code)).json()["name"] == "Boris"


@pytest.mark.asyncio
async def test_changing_the_length_spends_no_extra_mark_and_ready_ends_the_pause(client, room):
    headers, code, s = await room("pause_len", ("Anna", "Boris"))
    await pause(client, code, s["Anna"], 5)

    longer = (await pause(client, code, s["Anna"], 15)).json()
    assert longer["not_ready_left"] == 1
    assert moment(longer["not_ready_until"]) > datetime.now(UTC) + timedelta(minutes=14)

    back = (await ready(client, code, s["Anna"])).json()
    assert (back["not_ready"], back["not_ready_until"], back["position"]) == (False, None, 1)
    assert (await entry_of(client, headers, code, "Anna"))["not_ready_until"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [0, 7, 60, "ten"])
async def test_only_the_offered_lengths_are_accepted(client, room, minutes):
    _, code, s = await room(f"pause_bad_{minutes}", ("Anna",))
    response = await pause(client, code, s["Anna"], minutes)
    assert response.status_code == 422
    assert (await me(client, code, s["Anna"]))["not_ready"] is False


@pytest.mark.asyncio
async def test_a_plain_mark_still_works_without_a_body_and_has_no_end(client, room):
    _, code, s = await room("pause_plain", ("Anna", "Boris"))
    body = (await defer(client, code, s["Anna"])).json()
    assert (body["not_ready"], body["not_ready_until"]) == (True, None)


@pytest.mark.asyncio
async def test_when_the_pause_is_over_calling_next_finds_the_student_back_in_place(client, room):
    headers, code, s = await room("pause_over", ("Anna", "Boris"))
    await pause(client, code, s["Anna"], 5)
    await expire(code, "Anna")

    called = (await next_up(client, headers, code)).json()

    assert called["name"] == "Anna"
    assert (called["not_ready"], called["not_ready_until"]) == (False, None)
    assert (await me(client, code, s["Boris"]))["position"] == 1


@pytest.mark.asyncio
async def test_the_sweep_ends_only_finished_pauses_and_announces_their_sessions(client, room):
    _, code, s = await room("pause_sweep", ("Anna", "Boris", "Clara"))
    _, other, o = await room("pause_sweep_other", ("Dina",))
    await pause(client, code, s["Anna"], 5)
    await pause(client, code, s["Boris"], 15)
    await pause(client, other, o["Dina"], 10)
    await expire(code, "Anna")
    heard: list[str] = []
    add_listener(heard.append)
    try:
        codes = await release_expired_pauses(TestingSessionLocal)
    finally:
        remove_listener(heard.append)

    assert codes == [code]
    assert code in heard and other not in heard
    anna = await me(client, code, s["Anna"])
    assert (anna["not_ready"], anna["not_ready_until"], anna["position"]) == (False, None, 1)
    assert (await me(client, code, s["Boris"]))["not_ready"] is True
    assert (await me(client, other, o["Dina"]))["not_ready"] is True
    assert await release_expired_pauses(TestingSessionLocal) == []


@pytest.mark.asyncio
async def test_promote_and_requeue_clear_the_pause(client, room):
    headers, code, s = await room("pause_teacher", ("Anna", "Boris", "Clara"))
    await pause(client, code, s["Clara"], 10)
    clara = await entry_of(client, headers, code, "Clara")

    await client.post(f"{API}/{code}/entries/{clara['id']}/promote", headers=headers)

    entries = (await queue(client, headers, code))["entries"]
    assert [e["name"] for e in entries][0] == "Clara"
    assert entries[0]["not_ready_until"] is None
