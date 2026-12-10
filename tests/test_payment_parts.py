from decimal import Decimal

import httpx
import pytest
from httpx import ASGITransport

from core.config import settings
from core.exceptions import UnauthorizedError
from main import app
from services import mock_provider
from services.payment_signature import sign, verify

SECRET = "test-webhook-secret-0123456789"
API_KEY = "test-provider-key-0123456789"
BODY = b'{"event_id":"e1"}'
NOW = 1_800_000_000


def check(timestamp, signature, body=BODY, now=NOW):
    verify(SECRET, timestamp, signature, body, now=now, tolerance_seconds=300)


def code_of(call):
    with pytest.raises(UnauthorizedError) as info:
        call()
    return info.value.code


def test_signature_is_hmac_sha256_of_timestamp_dot_body():
    import hashlib
    import hmac

    expected = hmac.new(SECRET.encode(), b"1800000000." + BODY, hashlib.sha256).hexdigest()
    assert sign(SECRET, NOW, BODY) == expected


def test_valid_signature_passes_inside_the_window():
    check(str(NOW), sign(SECRET, NOW, BODY))
    check(str(NOW - 300), sign(SECRET, NOW - 300, BODY))
    check(str(NOW + 300), sign(SECRET, NOW + 300, BODY))
    check(str(NOW), sign(SECRET, NOW, BODY).upper())


def test_bad_signatures_are_named():
    good = sign(SECRET, NOW, BODY)
    assert code_of(lambda: check(None, good)) == "signature_missing"
    assert code_of(lambda: check(str(NOW), None)) == "signature_missing"
    assert code_of(lambda: check("soon", good)) == "signature_invalid"
    assert code_of(lambda: check(str(NOW), sign("other" * 8, NOW, BODY))) == "signature_invalid"
    assert code_of(lambda: check(str(NOW), good, body=BODY + b" ")) == "signature_invalid"
    assert code_of(lambda: check(str(NOW + 1), good)) == "signature_invalid"
    old = sign(SECRET, NOW - 301, BODY)
    assert code_of(lambda: check(str(NOW - 301), old)) == "signature_expired"


@pytest.fixture
def mock_on(monkeypatch):
    monkeypatch.setattr(settings, "PAYMENT_MOCK_ENABLED", True)
    monkeypatch.setattr(settings, "PAYMENT_PROVIDER_API_KEY", API_KEY)
    monkeypatch.setattr(settings, "PAYMENT_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "http://test")
    mock_provider.store.clear()
    yield
    mock_provider.store.clear()


KEY = {"Authorization": f"Bearer {API_KEY}"}
NEW = {
    "amount": "250.00",
    "currency": "KZT",
    "description": "<script>alert(1)</script> & пересдача",
    "reference": "order-1",
    "method": "qr",
}


@pytest.mark.asyncio
async def test_provider_needs_its_key(client, mock_on):
    assert (await client.post("/mock-provider/v1/payments", json=NEW)).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert (
        await client.post("/mock-provider/v1/payments", json=NEW, headers=wrong)
    ).status_code == 401
    created = await client.post("/mock-provider/v1/payments", json=NEW, headers=KEY)
    assert created.status_code == 201
    data = created.json()
    assert data["status"] == "pending" and data["id"].startswith("tp_")
    assert data["pay_url"] == f"http://test/mock-provider/pay/{data['id']}"
    state = await client.get(f"/mock-provider/v1/payments/{data['id']}", headers=KEY)
    assert state.json()["status"] == "pending"
    missing = await client.get("/mock-provider/v1/payments/tp_none", headers=KEY)
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_payment_page_escapes_text_and_has_no_scripts(client, mock_on):
    data = (await client.post("/mock-provider/v1/payments", json=NEW, headers=KEY)).json()
    page = await client.get(f"/mock-provider/pay/{data['id']}")
    assert page.status_code == 200
    assert "<script" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; пересдача" in page.text
    assert "250.00 KZT" in page.text
    assert "content-security-policy" in page.headers
    assert (await client.get("/mock-provider/pay/tp_none")).status_code == 404


@pytest.mark.asyncio
async def test_completing_sends_a_signed_webhook_and_only_once(client, mock_on, monkeypatch):
    seen = []

    def receive(request):
        seen.append(request)
        return httpx.Response(200, json={})

    monkeypatch.setattr(mock_provider, "transport", httpx.MockTransport(receive))
    data = (await client.post("/mock-provider/v1/payments", json=NEW, headers=KEY)).json()
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    bad = await client.post(
        f"/mock-provider/pay/{data['id']}/complete", content="outcome=maybe", headers=form
    )
    assert bad.status_code == 400
    done = await client.post(
        f"/mock-provider/pay/{data['id']}/complete", content="outcome=paid", headers=form
    )
    assert done.status_code == 200 and 'data-status="paid"' in done.text.replace("'", '"')
    assert len(seen) == 1
    request = seen[0]
    assert str(request.url) == "http://test/api/v1/payments/webhook"
    body = request.content
    stamp = int(request.headers["x-timestamp"])
    assert request.headers["x-signature"] == sign(SECRET, stamp, body)
    assert b'"status":"paid"' in body and b'"amount":"250.00"' in body
    again = await client.post(
        f"/mock-provider/pay/{data['id']}/complete", content="outcome=failed", headers=form
    )
    assert again.status_code == 409 and len(seen) == 1
    missing = await client.post(
        "/mock-provider/pay/tp_none/complete", content="outcome=paid", headers=form
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_undelivered_webhook_is_reported_on_the_page(client, mock_on, monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(mock_provider, "transport", httpx.MockTransport(refuse))
    data = (await client.post("/mock-provider/v1/payments", json=NEW, headers=KEY)).json()
    done = await client.post(
        f"/mock-provider/pay/{data['id']}/complete",
        content="outcome=paid",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert "не смог сообщить" in done.text
    monkeypatch.setattr(
        mock_provider, "transport", httpx.MockTransport(lambda r: httpx.Response(500))
    )
    payment = mock_provider.store.get(data["id"])
    assert payment is not None
    assert await mock_provider.send_webhook(payment, "paid") is False


def test_store_forgets_the_oldest_payments(monkeypatch):
    monkeypatch.setattr(mock_provider, "MAX_PAYMENTS", 3)
    store = mock_provider.MockStore()
    made = [
        store.create(
            amount=Decimal("1"), currency="KZT", description="d", reference="r", method="qr"
        )
        for _ in range(4)
    ]
    assert store.get(made[0].id) is None and store.get(made[3].id) is not None


@pytest.mark.asyncio
async def test_the_app_can_reach_the_provider_over_asgi(client, mock_on, monkeypatch):
    from services import payment_provider

    monkeypatch.setattr(settings, "PAYMENT_PROVIDER_URL", "http://test/mock-provider")
    monkeypatch.setattr(payment_provider, "transport", ASGITransport(app=app))
    made = await payment_provider.create_payment(
        amount=Decimal("5.00"), currency="KZT", description="d", reference="r", method="card"
    )
    assert made.tx_id.startswith("tp_") and made.pay_url.endswith(made.tx_id)
