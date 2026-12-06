"""Notes about a student for the next time (DECISIONS.md, item 58)."""

from datetime import UTC, datetime, timedelta

import pytest

from services import notes as notes_service
from services.retention import purge_closed_sessions
from tests.conftest import TestingSessionLocal

API = "/api/v1"
S = f"{API}/sessions"


async def lesson(client, headers, title, group, *names):
    response = await client.post(S, headers=headers, json={"title": title, "group": group})
    assert response.status_code == 201, response.text
    code = response.json()["code"]
    for name in names:
        joined = await client.post(
            f"{S}/{code}/join", json={"name": name, "token": (name + code).ljust(16, "x")}
        )
        assert joined.status_code == 200, joined.text
    entries = (await client.get(f"{S}/{code}/queue", headers=headers)).json()["entries"]
    return code, {e["name"]: e["id"] for e in entries}


async def entry_notes(client, headers, code, entry_id):
    return await client.get(f"{S}/{code}/entries/{entry_id}/notes", headers=headers)


async def write(client, headers, code, entry_id, text):
    return await client.post(
        f"{S}/{code}/entries/{entry_id}/notes", headers=headers, json={"text": text}
    )


@pytest.mark.asyncio
async def test_a_note_written_at_one_lesson_is_shown_when_the_student_comes_next_time(
    client, make_teacher
):
    headers = await make_teacher("notes_next")
    code, ids = await lesson(client, headers, "Лаб 2", "ИВТ-21", "Анна Иванова", "Борис")

    written = await write(client, headers, code, ids["Анна Иванова"], "  обещала пункт 3  ")
    assert written.status_code == 201
    note = written.json()
    today = datetime.now(UTC).strftime("%d.%m.%Y")
    assert (note["text"], note["context"]) == ("обещала пункт 3", f"Лаб 2 · ИВТ-21, {today}")

    later, later_ids = await lesson(client, headers, "Лаб 3", "ивт-21", "анна иванова", "Борис")
    shown = (await entry_notes(client, headers, later, later_ids["анна иванова"])).json()
    assert [n["text"] for n in shown["notes"]] == ["обещала пункт 3"]
    other = (await entry_notes(client, headers, later, later_ids["Борис"])).json()
    assert other["notes"] == [] and other["student_id"] != shown["student_id"]


@pytest.mark.asyncio
async def test_a_done_note_leaves_the_work_card_but_stays_on_the_student_card(client, make_teacher):
    headers = await make_teacher("notes_done")
    code, ids = await lesson(client, headers, "Лаб", "Г1", "Анна")
    first = (await write(client, headers, code, ids["Анна"], "первая")).json()
    await write(client, headers, code, ids["Анна"], "вторая")

    resolved = await client.patch(
        f"{API}/notes/{first['id']}", headers=headers, json={"resolved": True}
    )
    assert resolved.status_code == 200 and resolved.json()["resolved_at"] is not None

    card = (await entry_notes(client, headers, code, ids["Анна"])).json()
    assert [n["text"] for n in card["notes"]] == ["вторая"]
    everything = (
        await client.get(f"{API}/students/{card['student_id']}/notes", headers=headers)
    ).json()
    assert [(n["text"], n["resolved_at"] is None) for n in everything] == [
        ("вторая", True),
        ("первая", False),
    ]

    reopened = await client.patch(
        f"{API}/notes/{first['id']}", headers=headers, json={"resolved": False}
    )
    assert reopened.json()["resolved_at"] is None
    deleted = await client.delete(f"{API}/notes/{first['id']}", headers=headers)
    assert deleted.status_code == 204
    left = (await entry_notes(client, headers, code, ids["Анна"])).json()["notes"]
    assert [n["text"] for n in left] == ["вторая"]


@pytest.mark.asyncio
async def test_notes_are_written_from_the_student_card_too(client, make_teacher):
    headers = await make_teacher("notes_card")
    code, ids = await lesson(client, headers, "Лаб", None, "Анна")
    student_id = (await entry_notes(client, headers, code, ids["Анна"])).json()["student_id"]

    added = await client.post(
        f"{API}/students/{student_id}/notes", headers=headers, json={"text": "без сессии"}
    )

    assert added.status_code == 201 and added.json()["context"] is None
    shown = (await entry_notes(client, headers, code, ids["Анна"])).json()["notes"]
    assert [n["text"] for n in shown] == ["без сессии"]


@pytest.mark.asyncio
async def test_another_teacher_can_neither_read_nor_change_the_notes(client, make_teacher):
    owner = await make_teacher("notes_owner")
    stranger = await make_teacher("notes_stranger")
    code, ids = await lesson(client, owner, "Лаб", "Г1", "Анна")
    note = (await write(client, owner, code, ids["Анна"], "секрет")).json()
    student_id = (await entry_notes(client, owner, code, ids["Анна"])).json()["student_id"]

    attempts = [
        await entry_notes(client, stranger, code, ids["Анна"]),
        await write(client, stranger, code, ids["Анна"], "чужая"),
        await client.get(f"{API}/students/{student_id}/notes", headers=stranger),
        await client.post(
            f"{API}/students/{student_id}/notes", headers=stranger, json={"text": "x"}
        ),
        await client.patch(f"{API}/notes/{note['id']}", headers=stranger, json={"resolved": True}),
        await client.delete(f"{API}/notes/{note['id']}", headers=stranger),
        await client.get(f"{S}/{code}/entries/{ids['Анна']}/notes"),
    ]

    assert [r.status_code for r in attempts] == [404, 404, 404, 404, 404, 404, 401]
    mine = (await entry_notes(client, owner, code, ids["Анна"])).json()["notes"]
    assert [(n["text"], n["resolved_at"]) for n in mine] == [("секрет", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   ", "x" * 501])
async def test_empty_and_too_long_notes_are_refused(client, make_teacher, text):
    headers = await make_teacher(f"notes_bad_{len(text)}")
    code, ids = await lesson(client, headers, "Лаб", "Г1", "Анна")
    assert (await write(client, headers, code, ids["Анна"], text)).status_code == 422


@pytest.mark.asyncio
async def test_the_number_of_notes_per_student_is_limited(client, make_teacher, monkeypatch):
    monkeypatch.setattr(notes_service, "MAX_NOTES_PER_STUDENT", 2)
    headers = await make_teacher("notes_limit")
    code, ids = await lesson(client, headers, "Лаб", "Г1", "Анна")
    for text in ("a", "b"):
        assert (await write(client, headers, code, ids["Анна"], text)).status_code == 201
    third = await write(client, headers, code, ids["Анна"], "c")
    assert (third.status_code, third.json()["code"]) == (409, "notes_limit")


@pytest.mark.asyncio
async def test_notes_move_with_a_merge(client, make_teacher):
    headers = await make_teacher("notes_merge")
    code, ids = await lesson(client, headers, "Лаб", "Г1", "Анна Иванова", "Аня Иванова")
    await write(client, headers, code, ids["Аня Иванова"], "про Аню")
    await write(client, headers, code, ids["Анна Иванова"], "про Анну")
    source = (await entry_notes(client, headers, code, ids["Аня Иванова"])).json()["student_id"]
    target = (await entry_notes(client, headers, code, ids["Анна Иванова"])).json()["student_id"]

    merged = await client.post(
        f"{API}/students/{source}/merge", headers=headers, json={"into_student_id": target}
    )

    assert merged.status_code == 200, merged.text
    for entry in ("Аня Иванова", "Анна Иванова"):
        card = (await entry_notes(client, headers, code, ids[entry])).json()
        assert card["student_id"] == target
        assert sorted(n["text"] for n in card["notes"]) == ["про Анну", "про Аню"]
    via_old_id = (await client.get(f"{API}/students/{source}/notes", headers=headers)).json()
    assert len(via_old_id) == 2


@pytest.mark.asyncio
async def test_retention_removes_notes_older_than_the_period(client, make_teacher):
    headers = await make_teacher("notes_retention")
    code, ids = await lesson(client, headers, "Лаб", "Г1", "Анна")
    await write(client, headers, code, ids["Анна"], "старая")

    counted = await purge_closed_sessions(
        TestingSessionLocal, 30, now=datetime.now(UTC) + timedelta(days=31), dry_run=True
    )
    assert counted.notes >= 1
    removed = await purge_closed_sessions(
        TestingSessionLocal, 30, now=datetime.now(UTC) + timedelta(days=31)
    )

    assert removed.notes >= 1
    assert (await entry_notes(client, headers, code, ids["Анна"])).json()["notes"] == []
