import json

import pytest
import pytest_asyncio

from core.config import settings
from services.push import dispatcher
from services.webpush import generate_keys
from tests.test_teacher_flow import entry_id, post
from tests.test_webpush import AUTH, decrypt

API = "/api/v1"
S = f"{API}/sessions"


@pytest_asyncio.fixture
async def pushed(monkeypatch):
    private, public = generate_keys()
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", private)
    monkeypatch.setattr(settings, "VAPID_PUBLIC_KEY", public)
    sent: list = []
    answer = {"status": 201}

    async def sender(message):
        sent.append(message)
        return answer["status"]

    monkeypatch.setattr(dispatcher, "sender", sender)
    yield sent, answer
    await dispatcher.wait()


def browser():
    """A fake browser subscription: its private key decrypts what the server sends."""
    private, public = generate_keys()
    endpoint = "https://push.example.org/send/" + public[:12]
    return private, {"endpoint": endpoint, "keys": {"p256dh": public, "auth": AUTH}}


def opened(message, private):
    return json.loads(decrypt(message.body, private, AUTH))


async def subscribe(client, code, token, sub):
    return await client.put(f"{S}/{code}/push", headers={"X-Entry-Token": token}, json=sub)


@pytest.mark.asyncio
async def test_the_key_endpoint_says_whether_push_is_configured(client, pushed):
    on = (await client.get(f"{API}/push/key")).json()
    assert on == {"enabled": True, "public_key": settings.VAPID_PUBLIC_KEY}


@pytest.mark.asyncio
async def test_without_keys_push_is_off_and_subscribing_is_refused(
    client, make_teacher, make_session, join
):
    headers = await make_teacher("push_off")
    code = await make_session(headers)
    anna = await join(code, "Anna")

    key = (await client.get(f"{API}/push/key")).json()
    refused = await subscribe(client, code, anna["token"], browser()[1])

    assert key == {"enabled": False, "public_key": None}
    assert (refused.status_code, refused.json()["code"]) == (404, "push_disabled")


@pytest.mark.asyncio
async def test_the_next_and_the_called_student_are_notified_once_per_step(
    client, make_teacher, make_session, join, pushed
):
    sent, _ = pushed
    headers = await make_teacher("push_steps")
    code = await make_session(headers, "Лаб 2")
    anna = await join(code, "Anna")
    boris = await join(code, "Boris")
    a_key, a_sub = browser()
    b_key, b_sub = browser()
    assert (await subscribe(client, code, anna["token"], a_sub)).status_code == 204
    assert (await subscribe(client, code, boris["token"], b_sub)).status_code == 204
    await dispatcher.wait()
    first = [(m.endpoint, opened(m, a_key)["kind"]) for m in sent]

    await post(client, headers, code, "next")
    await dispatcher.wait()
    await client.get(f"{S}/{code}/queue", headers=headers)
    await post(client, headers, code, "promote", await entry_id(client, headers, code, "Boris"))
    await dispatcher.wait()

    kinds = [
        (m.endpoint, opened(m, a_key if m.endpoint == a_sub["endpoint"] else b_key))
        for m in sent[1:]
    ]
    assert first == [(a_sub["endpoint"], "next")]
    assert [(e, p["kind"]) for e, p in kinds] == [
        (a_sub["endpoint"], "called"),
        (b_sub["endpoint"], "next"),
    ]
    called = kinds[0][1]
    assert called == {
        "kind": "called",
        "title": "Вас вызвали",
        "body": "Подойдите к преподавателю · Лаб 2",
        "tag": f"queue-{code}",
        "url": f"/?code={code}",
    }
    assert "Anna" not in json.dumps([p for _, p in kinds], ensure_ascii=False)
    assert sent[0].headers["Content-Encoding"] == "aes128gcm"
    assert sent[0].headers["Authorization"].startswith("vapid t=")


@pytest.mark.asyncio
async def test_an_undone_call_and_a_second_call_notify_again(
    client, make_teacher, make_session, join, pushed
):
    sent, _ = pushed
    headers = await make_teacher("push_undo")
    code = await make_session(headers)
    anna = await join(code, "Anna")
    key, sub = browser()
    await subscribe(client, code, anna["token"], sub)
    await dispatcher.wait()
    anna_id = await entry_id(client, headers, code, "Anna")

    await post(client, headers, code, "next")
    await dispatcher.wait()
    await client.post(
        f"{S}/{code}/entries/{anna_id}/undo", headers=headers, json={"action": "call"}
    )
    await dispatcher.wait()
    await post(client, headers, code, "next")
    await dispatcher.wait()

    assert [opened(m, key)["kind"] for m in sent] == ["next", "called", "next", "called"]


@pytest.mark.asyncio
async def test_a_subscription_the_push_service_has_forgotten_is_deleted(
    client, make_teacher, make_session, join, pushed, db_session
):
    sent, answer = pushed
    headers = await make_teacher("push_gone")
    code = await make_session(headers)
    anna = await join(code, "Anna")
    await join(code, "Boris")
    _, sub = browser()
    answer["status"] = 410
    await subscribe(client, code, anna["token"], sub)
    await dispatcher.wait()
    answer["status"] = 201
    await post(client, headers, code, "next")
    await dispatcher.wait()

    assert len(sent) == 1
    from sqlalchemy import text

    left = await db_session.scalar(
        text("SELECT count(*) FROM push_subscriptions WHERE endpoint = :e"), {"e": sub["endpoint"]}
    )
    assert left == 0


@pytest.mark.asyncio
async def test_subscriptions_are_validated_limited_and_removed_with_the_entry(
    client, make_teacher, make_session, join, pushed, monkeypatch
):
    monkeypatch.setattr(settings, "PUSH_MAX_PER_ENTRY", 2)
    headers = await make_teacher("push_limits")
    code = await make_session(headers)
    anna = await join(code, "Anna")
    _, good = browser()
    plain = {**good, "endpoint": "http://push.example.org/x"}
    broken = {**good, "keys": {"p256dh": "A" * 87, "auth": AUTH}}

    assert (await subscribe(client, code, anna["token"], plain)).json()["code"] == "push_invalid"
    assert (await subscribe(client, code, anna["token"], broken)).json()["code"] == "push_invalid"
    for _ in range(2):
        assert (await subscribe(client, code, anna["token"], browser()[1])).status_code == 204
    again = await subscribe(client, code, anna["token"], browser()[1])
    assert (again.status_code, again.json()["code"]) == (409, "push_limit")

    removed = await client.request(
        "DELETE", f"{S}/{code}/push", headers={"X-Entry-Token": anna["token"]}
    )
    assert removed.status_code == 204
    assert (await subscribe(client, code, anna["token"], good)).status_code == 204

    await client.post(f"{S}/{code}/leave", headers={"X-Entry-Token": anna["token"]})
    late = await subscribe(client, code, anna["token"], browser()[1])
    assert (late.status_code, late.json()["code"]) == (409, "not_in_queue")


def test_half_configured_keys_are_refused_at_start():
    from core.config import Settings

    with pytest.raises(ValueError, match="VAPID"):
        Settings(VAPID_PUBLIC_KEY="x", VAPID_PRIVATE_KEY="")
    with pytest.raises(ValueError, match="VAPID_SUBJECT"):
        Settings(VAPID_PUBLIC_KEY="x", VAPID_PRIVATE_KEY="y", VAPID_SUBJECT="admin")


@pytest.mark.asyncio
async def test_a_student_back_from_a_pause_is_told_again_that_they_are_next(
    client, make_teacher, make_session, join, pushed
):
    sent, _ = pushed
    headers = await make_teacher("push_pause")
    code = await make_session(headers)
    anna = await join(code, "Anna")
    boris = await join(code, "Boris")
    a_key, a_sub = browser()
    b_key, b_sub = browser()
    await subscribe(client, code, anna["token"], a_sub)
    await subscribe(client, code, boris["token"], b_sub)
    await dispatcher.wait()

    anna_headers = {"X-Entry-Token": anna["token"]}
    await client.post(f"{S}/{code}/not-ready", headers=anna_headers, json={"minutes": 5})
    await dispatcher.wait()
    await client.post(f"{S}/{code}/ready", headers=anna_headers)
    await dispatcher.wait()

    def who(message):
        mine = message.endpoint == a_sub["endpoint"]
        return ("Anna" if mine else "Boris", opened(message, a_key if mine else b_key)["kind"])

    assert [who(m) for m in sent] == [("Anna", "next"), ("Boris", "next"), ("Anna", "next")]
