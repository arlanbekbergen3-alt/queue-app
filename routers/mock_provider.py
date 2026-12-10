import hmac
from decimal import Decimal
from html import escape
from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from core.config import settings
from core.exceptions import ConflictError, NotFoundError, UnauthorizedError
from services.mock_provider import MockPayment, pay_url, send_webhook, store

FORM_MAX_BYTES = 1024


async def require_mock() -> None:
    if not settings.PAYMENT_MOCK_ENABLED:
        raise NotFoundError("Not found", code="not_found")


async def require_key(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = f"Bearer {settings.PAYMENT_PROVIDER_API_KEY}"
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise UnauthorizedError("Неверный ключ провайдера", code="provider_key_invalid")


router = APIRouter(
    prefix="/mock-provider", tags=["Test payment provider"], dependencies=[Depends(require_mock)]
)


class ProviderPaymentIn(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    description: str = Field(min_length=1, max_length=300)
    reference: str = Field(min_length=1, max_length=64)
    method: Literal["card", "qr"]


def _payment(payment_id: str) -> MockPayment:
    payment = store.get(payment_id)
    if payment is None:
        raise NotFoundError("Платёж не найден", code="payment_not_found")
    return payment


def _state(payment: MockPayment) -> dict:
    return {
        "id": payment.id,
        "status": payment.status,
        "pay_url": pay_url(payment.id),
        "webhook_delivered": payment.webhook_delivered,
    }


@router.post("/v1/payments", status_code=201, dependencies=[Depends(require_key)])
async def create_payment(data: ProviderPaymentIn):
    payment = store.create(
        amount=data.amount,
        currency=data.currency,
        description=data.description,
        reference=data.reference,
        method=data.method,
    )
    return _state(payment)


@router.get("/v1/payments/{payment_id}", dependencies=[Depends(require_key)])
async def payment_state(payment_id: str):
    return _state(_payment(payment_id))


@router.post("/v1/payments/{payment_id}/refund", dependencies=[Depends(require_key)])
async def refund(payment_id: str):
    payment = _payment(payment_id)
    if payment.status != "paid":
        raise ConflictError("Вернуть можно только оплаченный платёж", code="not_refundable")
    payment.status = "refunded"
    await send_webhook(payment, "refunded")
    return _state(payment)


STYLE = (
    "body{font-family:system-ui,sans-serif;max-width:420px;margin:40px auto;padding:0 16px;"
    "color:#1b1f24}.card{border:1px solid #d0d7de;border-radius:12px;padding:20px}"
    ".sum{font-size:28px;font-weight:700;margin:8px 0}.note{color:#57606a;font-size:14px}"
    "button{width:100%;min-height:48px;font-size:17px;border-radius:8px;border:0;margin-top:12px;"
    "cursor:pointer}.pay{background:#1a7f37;color:#fff}.decline{background:#eaeef2;color:#1b1f24}"
)


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    html = (
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body><div class='card'>{body}</div>"
        "<p class='note'>Тестовый платёжный сервис. Настоящие деньги не списываются, "
        "данные карты не нужны.</p></body></html>"
    )
    return HTMLResponse(html, status_code=status_code, headers={"Cache-Control": "no-store"})


def _summary(payment: MockPayment) -> str:
    return (
        f"<h1>Оплата</h1><p>{escape(payment.description)}</p>"
        f"<p class='sum'>{escape(str(payment.amount))} {escape(payment.currency)}</p>"
    )


RESULT_TEXT = {
    "paid": "Оплата прошла.",
    "failed": "Оплата отклонена.",
    "refunded": "Деньги возвращены.",
}


def _result(payment: MockPayment) -> str:
    text = RESULT_TEXT.get(payment.status, "Платёж ожидает оплаты.")
    if payment.webhook_delivered is False:
        text += " Сервис не смог сообщить об этом приложению, статус заказа не изменится."
    return f"{_summary(payment)}<p id='result' data-status='{payment.status}'>{escape(text)}</p>"


@router.get("/pay/{payment_id}", include_in_schema=False)
async def pay_page(payment_id: str):
    payment = store.get(payment_id)
    if payment is None:
        return _page("Платёж не найден", "<h1>Платёж не найден</h1>", 404)
    if payment.status != "pending":
        return _page("Оплата", _result(payment))
    action = f"/mock-provider/pay/{escape(payment.id)}/complete"
    forms = (
        f"<form method='post' action='{action}'>"
        "<input type='hidden' name='outcome' value='paid'>"
        "<button class='pay' type='submit'>Оплатить</button></form>"
        f"<form method='post' action='{action}'>"
        "<input type='hidden' name='outcome' value='failed'>"
        "<button class='decline' type='submit'>Отклонить</button></form>"
    )
    return _page("Оплата", _summary(payment) + forms)


@router.post("/pay/{payment_id}/complete", include_in_schema=False)
async def complete(payment_id: str, request: Request):
    payment = store.get(payment_id)
    if payment is None:
        return _page("Платёж не найден", "<h1>Платёж не найден</h1>", 404)
    body = await request.body()
    fields = parse_qs(body[:FORM_MAX_BYTES].decode("utf-8", "replace"))
    outcome = (fields.get("outcome") or [""])[0]
    if outcome not in ("paid", "failed"):
        return _page("Оплата", "<h1>Неверный запрос</h1>", 400)
    if payment.status != "pending":
        return _page("Оплата", _result(payment), 409)
    payment.status = outcome
    await send_webhook(payment, outcome)
    return _page("Оплата", _result(payment))
