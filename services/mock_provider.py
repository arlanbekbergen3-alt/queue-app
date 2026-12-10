import json
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal

import httpx

from core.config import settings
from services.payment_signature import sign

logger = logging.getLogger(__name__)

MAX_PAYMENTS = 1000
WEBHOOK_PATH = "/api/v1/payments/webhook"

transport: httpx.AsyncBaseTransport | None = None


@dataclass
class MockPayment:
    id: str
    amount: Decimal
    currency: str
    description: str
    reference: str
    method: str
    status: str = "pending"
    webhook_delivered: bool | None = None


class MockStore:
    def __init__(self) -> None:
        self.payments: OrderedDict[str, MockPayment] = OrderedDict()

    def create(
        self, *, amount: Decimal, currency: str, description: str, reference: str, method: str
    ) -> MockPayment:
        payment = MockPayment(
            id="tp_" + uuid.uuid4().hex,
            amount=amount,
            currency=currency,
            description=description,
            reference=reference,
            method=method,
        )
        self.payments[payment.id] = payment
        while len(self.payments) > MAX_PAYMENTS:
            self.payments.popitem(last=False)
        return payment

    def get(self, payment_id: str) -> MockPayment | None:
        return self.payments.get(payment_id)

    def clear(self) -> None:
        self.payments.clear()


store = MockStore()


def pay_url(payment_id: str) -> str:
    return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/mock-provider/pay/{payment_id}"


def webhook_body(payment: MockPayment, status: str) -> bytes:
    event = {
        "event_id": "ev_" + uuid.uuid4().hex,
        "tx_id": payment.id,
        "status": status,
        "amount": str(payment.amount),
        "currency": payment.currency,
    }
    return json.dumps(event, separators=(",", ":")).encode()


async def send_webhook(payment: MockPayment, status: str) -> bool:
    body = webhook_body(payment, status)
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "X-Timestamp": str(timestamp),
        "X-Signature": sign(settings.PAYMENT_WEBHOOK_SECRET, timestamp, body),
    }
    url = settings.PUBLIC_BASE_URL.rstrip("/") + WEBHOOK_PATH
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=settings.PAYMENT_PROVIDER_TIMEOUT_SECONDS
        ) as client:
            response = await client.post(url, content=body, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning("Test provider could not deliver a webhook for %s: %s", payment.id, exc)
        payment.webhook_delivered = False
        return False
    payment.webhook_delivered = response.status_code == 200
    if not payment.webhook_delivered:
        logger.warning("Test provider webhook for %s answered %s", payment.id, response.status_code)
    return payment.webhook_delivered
