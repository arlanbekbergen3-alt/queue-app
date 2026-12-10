import asyncio
import json
import time
from decimal import Decimal

import httpx
import pytest
from httpx import ASGITransport
from pydantic import ValidationError
from sqlalchemy import func, select

from core.config import Settings, settings
from main import app
from models.payment import PaymentEventORM, PaymentORM, RetakeOrderORM
from services import mock_provider, payment_provider
from services.payment_signature import sign
from tests.conftest import TestingSessionLocal

API = "/api/v1"
API_KEY = "test-provider-key-0123456789"
SECRET = "test-webhook-secret-0123456789"


@pytest.fixture
def payments_on(monkeypatch):
    monkeypatch.setattr(settings, "PAYMENT_ENABLED", True)
    monkeypatch.setattr(settings, "PAYMENT_MOCK_ENABLED", True)
    monkeypatch.setattr(settings, "PAYMENT_PROVIDER_API_KEY", API_KEY)
    monkeypatch.setattr(settings, "PAYMENT_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(settings, "PAYMENT_PROVIDER_URL", "http://test/mock-provider")
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://test")
    monkeypatch.setattr(payment_provider, "transport", ASGITransport(app=app))
    monkeypatch.setattr(mock_provider, "transport", ASGITransport(app=app))
    mock_provider.store.clear()
    yield
    mock_provider.store.clear()


async def new_order(client, headers, amount="1500.00", name="Анна Иванова"):
    response = await client.post(
        f"{API}/orders",
        headers=headers,
        json={"student_name": name, "description": "Пересдача лаб. 2", "amount": amount},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def start(client, headers, order_id, method="qr"):
    return await client.post(
        f"{API}/orders/{order_id}/payments", headers=headers, json={"method": method}
    )


async def order_state(client, headers, order_id):
    response = await client.get(f"{API}/orders/{order_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def tx_of(payment):
    return payment["pay_url"].rsplit("/", 1)[1]


async def signed(client, event, *, secret=SECRET, timestamp=None):
    body = json.dumps(event).encode()
    timestamp = int(time.time()) if timestamp is None else timestamp
    return await client.post(
        f"{API}/payments/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Timestamp": str(timestamp),
            "X-Signature": sign(secret, timestamp, body),
        },
    )


def event(payment, status, event_id, amount=None, currency=None):
    return {
        "event_id": event_id,
        "tx_id": tx_of(payment),
        "status": status,
        "amount": amount or payment["amount"],
        "currency": currency or payment["currency"],
    }


async def events_of(payment_id):
    async with TestingSessionLocal() as db:
        rows = await db.execute(
            select(PaymentEventORM.event_type, PaymentEventORM.outcome)
            .where(PaymentEventORM.payment_id == payment_id)
            .order_by(PaymentEventORM.received_at)
        )
        return [tuple(row) for row in rows]


async def complete(client, payment, outcome):
    return await client.post(
        f"/mock-provider/pay/{tx_of(payment)}/complete",
        content=f"outcome={outcome}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


@pytest.mark.asyncio
async def test_full_path_pending_qr_test_payment_signed_webhook_paid(
    client, make_teacher, payments_on
):
    headers = await make_teacher("pay_full")
    order = await new_order(client, headers)
    assert order["status"] == "pending" and order["number"] >= 1000
    assert (order["amount"], order["currency"]) == ("1500.00", "KZT")

    started = await start(client, headers, order["id"], "qr")
    assert started.status_code == 201, started.text
    payment = started.json()
    assert payment["status"] == "pending" and payment["provider"] == "testpay"
    assert payment["pay_url"].startswith("http://test/mock-provider/pay/tp_")

    qr = await client.get(payment["qr_url"])
    assert qr.status_code == 200 and qr.headers["content-type"] == "image/svg+xml"
    assert (await order_state(client, headers, order["id"]))["status"] == "pending"

    page = await client.get(payment["pay_url"].removeprefix("http://test"))
    assert page.status_code == 200 and "Оплатить" in page.text and "Отклонить" in page.text
    assert "<script" not in page.text

    done = await complete(client, payment, "paid")
    assert done.status_code == 200 and "Оплата прошла" in done.text

    state = await order_state(client, headers, order["id"])
    assert state["status"] == "paid" and state["paid_at"] is not None
    assert state["payment"]["status"] == "paid" and state["payment"]["paid_at"] is not None
    assert await events_of(payment["id"]) == [("paid", "applied")]


@pytest.mark.asyncio
async def test_double_click_returns_the_same_pending_payment(client, make_teacher, payments_on):
    headers = await make_teacher("pay_double")
    order = await new_order(client, headers)
    first, second = await asyncio.gather(
        start(client, headers, order["id"], "qr"), start(client, headers, order["id"], "card")
    )
    assert sorted([first.status_code, second.status_code]) == [200, 201]
    assert first.json()["id"] == second.json()["id"]
    third = await start(client, headers, order["id"], "qr")
    assert third.status_code == 200 and third.json()["id"] == first.json()["id"]
    assert len((await order_state(client, headers, order["id"]))["payments"]) == 1


@pytest.mark.asyncio
async def test_wrong_or_missing_signature_is_rejected_and_changes_nothing(
    client, make_teacher, payments_on
):
    headers = await make_teacher("pay_badsig")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()

    wrong = await signed(client, event(payment, "paid", "ev_wrong"), secret="x" * 32)
    assert wrong.status_code == 401 and wrong.json()["code"] == "signature_invalid"

    missing = await client.post(f"{API}/payments/webhook", json=event(payment, "paid", "ev_m"))
    assert missing.status_code == 401 and missing.json()["code"] == "signature_missing"

    body = json.dumps(event(payment, "paid", "ev_t")).encode()
    timestamp = int(time.time())
    tampered = await client.post(
        f"{API}/payments/webhook",
        content=body.replace(b"1500.00", b"1.00"),
        headers={"X-Timestamp": str(timestamp), "X-Signature": sign(SECRET, timestamp, body)},
    )
    assert tampered.status_code == 401

    state = await order_state(client, headers, order["id"])
    assert state["status"] == "pending" and state["payment"]["status"] == "pending"
    assert await events_of(payment["id"]) == []


@pytest.mark.asyncio
async def test_expired_signature_is_rejected(client, make_teacher, payments_on):
    headers = await make_teacher("pay_expired")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    old = await signed(client, event(payment, "paid", "ev_old"), timestamp=int(time.time()) - 301)
    assert old.status_code == 401 and old.json()["code"] == "signature_expired"
    future = await signed(
        client, event(payment, "paid", "ev_future"), timestamp=int(time.time()) + 301
    )
    assert future.status_code == 401
    assert (await order_state(client, headers, order["id"]))["status"] == "pending"


@pytest.mark.asyncio
async def test_repeated_event_id_is_a_duplicate(client, make_teacher, payments_on):
    headers = await make_teacher("pay_dup")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    first = await signed(client, event(payment, "paid", "ev_same"))
    again = await signed(client, event(payment, "paid", "ev_same"))
    assert first.json()["result"] == "applied"
    assert again.status_code == 200
    assert again.json() == {"result": "duplicate", "payment_status": "paid", "order_status": "paid"}
    assert await events_of(payment["id"]) == [("paid", "applied")]


@pytest.mark.asyncio
async def test_late_failed_after_paid_is_ignored(client, make_teacher, payments_on):
    headers = await make_teacher("pay_late")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    await signed(client, event(payment, "paid", "ev_paid"))
    late = await signed(client, event(payment, "failed", "ev_late"))
    assert late.status_code == 200 and late.json()["result"] == "ignored"
    state = await order_state(client, headers, order["id"])
    assert state["status"] == "paid" and state["payment"]["status"] == "paid"
    assert await events_of(payment["id"]) == [("paid", "applied"), ("failed", "ignored")]


@pytest.mark.asyncio
async def test_amount_or_currency_mismatch_changes_nothing(client, make_teacher, payments_on):
    headers = await make_teacher("pay_amount")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    less = await signed(client, event(payment, "paid", "ev_less", amount="1499.99"))
    assert less.status_code == 422 and less.json()["code"] == "amount_mismatch"
    other = await signed(client, event(payment, "paid", "ev_usd", currency="USD"))
    assert other.status_code == 422 and other.json()["code"] == "amount_mismatch"
    state = await order_state(client, headers, order["id"])
    assert state["status"] == "pending" and state["payment"]["status"] == "pending"
    assert await events_of(payment["id"]) == []
    fixed = await signed(client, event(payment, "paid", "ev_less", amount="1500"))
    assert fixed.json()["result"] == "applied"


@pytest.mark.asyncio
async def test_after_a_declined_payment_a_new_one_can_be_paid(client, make_teacher, payments_on):
    headers = await make_teacher("pay_retry")
    order = await new_order(client, headers)
    first = (await start(client, headers, order["id"])).json()
    declined = await complete(client, first, "failed")
    assert "Оплата отклонена" in declined.text
    state = await order_state(client, headers, order["id"])
    assert state["status"] == "pending" and state["payment"]["status"] == "failed"

    second = await start(client, headers, order["id"], "card")
    assert second.status_code == 201 and second.json()["id"] != first["id"]
    await complete(client, second.json(), "paid")
    state = await order_state(client, headers, order["id"])
    assert state["status"] == "paid"
    assert [p["status"] for p in state["payments"]] == ["paid", "failed"]

    again = await start(client, headers, order["id"])
    assert again.status_code == 409 and again.json()["code"] == "order_not_payable"


@pytest.mark.asyncio
async def test_refund_through_the_provider_marks_the_order_refunded(
    client, make_teacher, payments_on
):
    headers = await make_teacher("pay_refund")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    key = {"Authorization": f"Bearer {API_KEY}"}
    early = await client.post(f"/mock-provider/v1/payments/{tx_of(payment)}/refund", headers=key)
    assert early.status_code == 409
    await complete(client, payment, "paid")
    refunded = await client.post(f"/mock-provider/v1/payments/{tx_of(payment)}/refund", headers=key)
    assert refunded.status_code == 200 and refunded.json()["webhook_delivered"] is True
    state = await order_state(client, headers, order["id"])
    assert state["status"] == "refunded" and state["refunded_at"] is not None
    assert state["payment"]["status"] == "refunded"
    assert await events_of(payment["id"]) == [("paid", "applied"), ("refunded", "applied")]


@pytest.mark.asyncio
async def test_five_parallel_webhooks_apply_once(client, make_teacher, payments_on):
    headers = await make_teacher("pay_parallel")
    order = await new_order(client, headers)
    payment = (await start(client, headers, order["id"])).json()
    same = await asyncio.gather(
        *[signed(client, event(payment, "paid", "ev_burst")) for _ in range(5)]
    )
    assert all(r.status_code == 200 for r in same)
    assert sorted(r.json()["result"] for r in same) == ["applied"] + ["duplicate"] * 4

    other = (await new_order(client, headers, name="Борис")).copy()
    second = (await start(client, headers, other["id"])).json()
    distinct = await asyncio.gather(
        *[signed(client, event(second, "paid", f"ev_d{i}")) for i in range(5)]
    )
    assert sorted(r.json()["result"] for r in distinct) == ["applied"] + ["ignored"] * 4
    assert (await order_state(client, headers, other["id"]))["status"] == "paid"
    async with TestingSessionLocal() as db:
        applied = await db.scalar(
            select(func.count())
            .select_from(PaymentEventORM)
            .where(
                PaymentEventORM.payment_id.in_([payment["id"], second["id"]]),
                PaymentEventORM.outcome == "applied",
            )
        )
    assert applied == 2


@pytest.mark.asyncio
async def test_unavailable_provider_gives_503_and_no_payment(
    client, make_teacher, payments_on, monkeypatch
):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(payment_provider, "transport", httpx.MockTransport(refuse))
    headers = await make_teacher("pay_down")
    order = await new_order(client, headers)
    response = await start(client, headers, order["id"])
    assert response.status_code == 503
    assert response.json()["code"] == "payment_provider_unavailable"
    assert response.headers["retry-after"] == "5"
    assert (await order_state(client, headers, order["id"]))["payments"] == []

    monkeypatch.setattr(
        payment_provider, "transport", httpx.MockTransport(lambda r: httpx.Response(500))
    )
    assert (await start(client, headers, order["id"])).status_code == 503
    monkeypatch.setattr(
        payment_provider,
        "transport",
        httpx.MockTransport(lambda r: httpx.Response(201, json={"id": "x", "pay_url": "ftp://x"})),
    )
    assert (await start(client, headers, order["id"])).status_code == 503
    async with TestingSessionLocal() as db:
        count = await db.scalar(
            select(func.count()).select_from(PaymentORM).where(PaymentORM.order_id == order["id"])
        )
    assert count == 0


@pytest.mark.asyncio
async def test_orders_belong_to_their_teacher(client, make_teacher, payments_on):
    owner = await make_teacher("pay_owner")
    stranger = await make_teacher("pay_stranger")
    order = await new_order(client, owner)
    assert (await client.get(f"{API}/orders/{order['id']}", headers=stranger)).status_code == 404
    assert (await start(client, stranger, order["id"])).status_code == 404
    assert (await client.get(f"{API}/orders", headers=stranger)).json() == []
    assert [o["id"] for o in (await client.get(f"{API}/orders", headers=owner)).json()] == [
        order["id"]
    ]
    assert (await client.get(f"{API}/orders")).status_code == 401

    assignment = await client.post(
        f"{API}/assignments", headers=owner, json={"title": "Лаб 2", "questions_per_submission": 1}
    )
    foreign = await client.post(
        f"{API}/orders",
        headers=stranger,
        json={
            "student_name": "Анна",
            "description": "x",
            "amount": "10",
            "assignment_id": assignment.json()["id"],
        },
    )
    assert foreign.status_code == 404 and foreign.json()["code"] == "assignment_not_found"
    mine = await client.post(
        f"{API}/orders",
        headers=owner,
        json={
            "student_name": "Анна",
            "description": "x",
            "amount": "10",
            "assignment_id": assignment.json()["id"],
        },
    )
    assert mine.json()["assignment_title"] == "Лаб 2"
    listed = (await client.get(f"{API}/orders", headers=owner)).json()
    assert listed[0]["assignment_title"] == "Лаб 2"


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", ["0", "-5", "10.001", "abc"])
async def test_bad_amounts_are_rejected(client, make_teacher, payments_on, amount):
    headers = await make_teacher(f"pay_amt_{abs(hash(amount)) % 10000}")
    response = await client.post(
        f"{API}/orders",
        headers=headers,
        json={"student_name": "Анна", "description": "x", "amount": amount},
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_amount_above_the_limit_is_rejected(client, make_teacher, payments_on, monkeypatch):
    monkeypatch.setattr(settings, "PAYMENT_MAX_AMOUNT", 100)
    headers = await make_teacher("pay_max")
    response = await client.post(
        f"{API}/orders",
        headers=headers,
        json={"student_name": "Анна", "description": "x", "amount": "100.01"},
    )
    assert response.status_code == 422 and response.json()["code"] == "amount_too_large"


@pytest.mark.asyncio
async def test_unknown_payment_and_malformed_webhook(client, payments_on):
    unknown = await signed(
        client,
        {"event_id": "e1", "tx_id": "tp_none", "status": "paid", "amount": "1", "currency": "KZT"},
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "payment_not_found"
    broken = await signed(client, {"event_id": "e2"})
    assert broken.status_code == 422 and broken.json()["code"] == "webhook_invalid"


@pytest.mark.asyncio
async def test_everything_is_off_by_default(client, make_teacher):
    assert settings.PAYMENT_ENABLED is False and settings.PAYMENT_MOCK_ENABLED is False
    headers = await make_teacher("pay_off")
    off = await client.get(f"{API}/orders", headers=headers)
    assert off.status_code == 404 and off.json()["code"] == "payments_disabled"
    assert (await client.post(f"{API}/payments/webhook", content=b"{}")).status_code == 404
    assert (await client.get("/mock-provider/pay/tp_x")).status_code == 404
    assert (await client.post("/mock-provider/v1/payments", json={})).status_code == 404
    page = await client.get("/orders")
    assert page.status_code == 200 and "Платные пересдачи" in page.text


@pytest.mark.asyncio
async def test_orders_stay_in_the_database_with_constraints(client, make_teacher, payments_on):
    headers = await make_teacher("pay_db")
    order = await new_order(client, headers, amount="99.50")
    async with TestingSessionLocal() as db:
        row = await db.get(RetakeOrderORM, order["id"])
        assert row is not None and row.amount == Decimal("99.50") and row.status == "pending"
        numbers = list(await db.scalars(select(RetakeOrderORM.number)))
    assert min(numbers) >= 1000


def test_settings_require_real_secrets_when_payments_are_on():
    base = {
        "DATABASE_URL": settings.DATABASE_URL,
        "JWT_SECRET_KEY": "k" * 40,
        "TEACHER_INVITE_CODE": "invite-code-123",
    }
    with pytest.raises(ValidationError, match="PAYMENT_PROVIDER_API_KEY"):
        Settings(**base, PAYMENT_ENABLED=True, PAYMENT_PROVIDER_API_KEY="short")
    with pytest.raises(ValidationError, match="PAYMENT_WEBHOOK_SECRET"):
        Settings(
            **base,
            PAYMENT_ENABLED=True,
            PAYMENT_PROVIDER_API_KEY=API_KEY,
            PAYMENT_WEBHOOK_SECRET="change-me-please-1234",
        )
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings(
            **base,
            PAYMENT_ENABLED=True,
            PAYMENT_PROVIDER_API_KEY=API_KEY,
            PAYMENT_WEBHOOK_SECRET=SECRET,
            PUBLIC_BASE_URL="example.org",
        )
    with pytest.raises(ValidationError, match="WEB_WORKERS"):
        Settings(
            **base,
            PAYMENT_MOCK_ENABLED=True,
            PAYMENT_PROVIDER_API_KEY=API_KEY,
            PAYMENT_WEBHOOK_SECRET=SECRET,
            WEB_WORKERS=2,
            LIVE_BUS="postgres",
        )
    ok = Settings(
        **base,
        PAYMENT_ENABLED=True,
        PAYMENT_PROVIDER_API_KEY=API_KEY,
        PAYMENT_WEBHOOK_SECRET=SECRET,
    )
    assert ok.PAYMENT_ENABLED and not ok.PAYMENT_MOCK_ENABLED


@pytest.mark.asyncio
async def test_an_order_follows_its_student_through_a_merge(client, make_teacher, payments_on):
    headers = await make_teacher("pay_merge")
    session = await client.post(
        f"{API}/sessions", headers=headers, json={"title": "Лаб", "group": "Г1"}
    )
    code = session.json()["code"]
    for name in ("Анна Иванова", "Аня Иванова"):
        await client.post(
            f"{API}/sessions/{code}/join",
            json={"name": name, "token": (name + code).ljust(16, "x")},
        )
    entries = (await client.get(f"{API}/sessions/{code}/queue", headers=headers)).json()["entries"]
    ids = {}
    for entry in entries:
        notes = await client.get(
            f"{API}/sessions/{code}/entries/{entry['id']}/notes", headers=headers
        )
        ids[entry["name"]] = notes.json()["student_id"]
    created = await client.post(
        f"{API}/orders",
        headers=headers,
        json={
            "student_name": "Аня Иванова",
            "description": "x",
            "amount": "10",
            "student_id": ids["Аня Иванова"],
        },
    )
    assert created.status_code == 201 and created.json()["student_id"] == ids["Аня Иванова"]
    merged = await client.post(
        f"{API}/students/{ids['Аня Иванова']}/merge",
        headers=headers,
        json={"into_student_id": ids["Анна Иванова"]},
    )
    assert merged.status_code == 200, merged.text
    state = await order_state(client, headers, created.json()["id"])
    assert state["student_id"] == ids["Анна Иванова"]
    via_old = await client.post(
        f"{API}/orders",
        headers=headers,
        json={
            "student_name": "А",
            "description": "x",
            "amount": "10",
            "student_id": ids["Аня Иванова"],
        },
    )
    assert via_old.json()["student_id"] == ids["Анна Иванова"]
    stranger = await make_teacher("pay_merge_other")
    foreign = await client.post(
        f"{API}/orders",
        headers=stranger,
        json={
            "student_name": "А",
            "description": "x",
            "amount": "10",
            "student_id": ids["Анна Иванова"],
        },
    )
    assert foreign.status_code == 404 and foreign.json()["code"] == "student_not_found"
