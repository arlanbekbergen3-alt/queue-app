from dataclasses import dataclass
from decimal import Decimal

import httpx

from core.config import settings

PROVIDER_NAME = "testpay"

transport: httpx.AsyncBaseTransport | None = None


class ProviderUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class ProviderPayment:
    tx_id: str
    pay_url: str


async def create_payment(
    *, amount: Decimal, currency: str, description: str, reference: str, method: str
) -> ProviderPayment:
    payload = {
        "amount": str(amount),
        "currency": currency,
        "description": description,
        "reference": reference,
        "method": method,
    }
    headers = {"Authorization": f"Bearer {settings.PAYMENT_PROVIDER_API_KEY}"}
    url = settings.PAYMENT_PROVIDER_URL.rstrip("/") + "/v1/payments"
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=settings.PAYMENT_PROVIDER_TIMEOUT_SECONDS
        ) as client:
            response = await client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
        tx_id, pay_url = str(data["id"]), str(data["pay_url"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ProviderUnavailableError(str(exc)) from exc
    if not tx_id or len(tx_id) > 64 or not pay_url.startswith(("http://", "https://")):
        raise ProviderUnavailableError("provider returned an unusable payment")
    return ProviderPayment(tx_id=tx_id, pay_url=pay_url)
