import json
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response, status
from pydantic import ValidationError

from core.config import settings
from core.dependencies import CurrentTeacher, DbSession
from core.exceptions import NotFoundError, UnprocessableError
from schemas.payments import (
    OrderDetailOut,
    OrderIn,
    OrderOut,
    PaymentIn,
    PaymentOut,
    WebhookIn,
    WebhookOut,
)
from services.payment_signature import verify
from services.payments import PaymentsService

WEBHOOK_MAX_BYTES = 16 * 1024


async def require_payments() -> None:
    if not settings.PAYMENT_ENABLED:
        raise NotFoundError("Оплата пересдач выключена", code="payments_disabled")


router = APIRouter(tags=["Payments"], dependencies=[Depends(require_payments)])


async def get_payments_service(db: DbSession) -> PaymentsService:
    return PaymentsService(db)


PaymentsDep = Annotated[PaymentsService, Depends(get_payments_service)]


@router.post("/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(data: OrderIn, teacher: CurrentTeacher, service: PaymentsDep):
    return await service.create_order(teacher.id, data)


@router.get("/orders", response_model=list[OrderOut])
async def list_orders(teacher: CurrentTeacher, service: PaymentsDep):
    return await service.list_orders(teacher.id)


@router.get("/orders/{order_id}", response_model=OrderDetailOut)
async def get_order(order_id: str, teacher: CurrentTeacher, service: PaymentsDep):
    return await service.get_order(teacher.id, order_id)


@router.post(
    "/orders/{order_id}/payments",
    response_model=PaymentOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Заказ уже ждёт оплаты: возвращён тот же платёж"}},
)
async def start_payment(
    order_id: str,
    data: PaymentIn,
    response: Response,
    teacher: CurrentTeacher,
    service: PaymentsDep,
):
    payment, created = await service.start_payment(teacher.id, order_id, data.method)
    if not created:
        response.status_code = status.HTTP_200_OK
    return payment


@router.post("/payments/webhook", response_model=WebhookOut)
async def webhook(
    request: Request,
    service: PaymentsDep,
    x_timestamp: Annotated[str | None, Header()] = None,
    x_signature: Annotated[str | None, Header()] = None,
):
    body = await request.body()
    if len(body) > WEBHOOK_MAX_BYTES:
        raise UnprocessableError("Тело вебхука слишком большое", code="webhook_too_large")
    verify(
        settings.PAYMENT_WEBHOOK_SECRET,
        x_timestamp,
        x_signature,
        body,
        now=time.time(),
        tolerance_seconds=settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS,
    )
    try:
        payload = json.loads(body)
        event = WebhookIn.model_validate(payload)
    except (ValueError, ValidationError):
        raise UnprocessableError("Неверный формат вебхука", code="webhook_invalid") from None
    return await service.handle_webhook(event, payload)
