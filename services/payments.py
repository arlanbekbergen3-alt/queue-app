from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import settings
from core.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableError,
)
from models.payment import PaymentEventORM, PaymentORM, RetakeOrderORM
from models.protocol import AssignmentORM
from models.student import StudentORM
from schemas.payments import (
    OrderDetailOut,
    OrderIn,
    OrderOut,
    PaymentOut,
    WebhookIn,
    WebhookOut,
)
from services import payment_provider
from services.identity import resolve_student

PROVIDER_RETRY_AFTER_SECONDS = 5
LIST_LIMIT = 200

TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "paid"): "paid",
    ("pending", "failed"): "failed",
    ("paid", "refunded"): "refunded",
}


def qr_url(pay_url: str) -> str:
    return "/api/v1/qr.svg?text=" + quote(pay_url, safe="")


def payment_out(payment: PaymentORM) -> PaymentOut:
    return PaymentOut(
        id=payment.id,
        method=payment.method,
        status=payment.status,
        amount=payment.amount,
        currency=payment.currency,
        provider=payment.provider,
        pay_url=payment.pay_url,
        qr_url=qr_url(payment.pay_url),
        created_at=payment.created_at,
        paid_at=payment.paid_at,
    )


def order_fields(order: RetakeOrderORM, title: str | None) -> dict[str, Any]:
    return {
        "id": order.id,
        "number": order.number,
        "student_name": order.student_name,
        "student_id": order.student_id,
        "assignment_id": order.assignment_id,
        "assignment_title": title,
        "description": order.description,
        "amount": order.amount,
        "currency": order.currency,
        "status": order.status,
        "created_at": order.created_at,
        "paid_at": order.paid_at,
        "refunded_at": order.refunded_at,
    }


class PaymentsService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _title(self, assignment_id: str | None) -> str | None:
        if assignment_id is None:
            return None
        assignment = await self.db.get(AssignmentORM, assignment_id)
        return assignment.title if assignment else None

    async def _order(self, teacher_id: str, order_id: str, *, lock: bool = False) -> RetakeOrderORM:
        stmt = select(RetakeOrderORM).where(
            RetakeOrderORM.id == order_id, RetakeOrderORM.teacher_id == teacher_id
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        order = await self.db.scalar(stmt)
        if order is None:
            raise NotFoundError("Заказ не найден", code="order_not_found")
        return order

    async def _payments(self, order_id: str) -> list[PaymentORM]:
        stmt = (
            select(PaymentORM)
            .where(PaymentORM.order_id == order_id)
            .order_by(PaymentORM.created_at.desc(), PaymentORM.id)
        )
        return list((await self.db.execute(stmt)).scalars())

    async def _pending_payment(self, order_id: str) -> PaymentORM | None:
        return await self.db.scalar(
            select(PaymentORM).where(
                PaymentORM.order_id == order_id, PaymentORM.status == "pending"
            )
        )

    async def create_order(self, teacher_id: str, data: OrderIn) -> OrderOut:
        if data.amount > settings.PAYMENT_MAX_AMOUNT:
            raise UnprocessableError("Сумма слишком большая", code="amount_too_large")
        title = None
        if data.assignment_id is not None:
            assignment = await self.db.get(AssignmentORM, data.assignment_id)
            if assignment is None or assignment.teacher_id != teacher_id:
                raise NotFoundError("Работа не найдена", code="assignment_not_found")
            title = assignment.title
        student_id = None
        if data.student_id is not None:
            student = await self.db.get(StudentORM, data.student_id)
            if student is None or student.teacher_id != teacher_id:
                raise NotFoundError("Студент не найден", code="student_not_found")
            student_id = (await resolve_student(self.db, student)).id
        order = RetakeOrderORM(
            teacher_id=teacher_id,
            assignment_id=data.assignment_id,
            student_id=student_id,
            student_name=data.student_name,
            description=data.description,
            amount=data.amount,
            currency=data.currency or settings.PAYMENT_CURRENCY,
        )
        self.db.add(order)
        await self.db.commit()
        await self.db.refresh(order)
        return OrderOut(**order_fields(order, title), payment=None)

    async def list_orders(self, teacher_id: str) -> list[OrderOut]:
        stmt = (
            select(RetakeOrderORM, AssignmentORM.title)
            .outerjoin(AssignmentORM, AssignmentORM.id == RetakeOrderORM.assignment_id)
            .where(RetakeOrderORM.teacher_id == teacher_id)
            .order_by(RetakeOrderORM.created_at.desc(), RetakeOrderORM.number.desc())
            .limit(LIST_LIMIT)
        )
        rows = (await self.db.execute(stmt)).all()
        latest: dict[str, PaymentORM] = {}
        if rows:
            payments = select(PaymentORM).where(
                PaymentORM.order_id.in_([order.id for order, _ in rows])
            )
            for payment in (await self.db.execute(payments)).scalars():
                current = latest.get(payment.order_id)
                if current is None or payment.created_at > current.created_at:
                    latest[payment.order_id] = payment
        return [
            OrderOut(
                **order_fields(order, title),
                payment=payment_out(latest[order.id]) if order.id in latest else None,
            )
            for order, title in rows
        ]

    async def get_order(self, teacher_id: str, order_id: str) -> OrderDetailOut:
        order = await self._order(teacher_id, order_id)
        payments = [payment_out(p) for p in await self._payments(order.id)]
        return OrderDetailOut(
            **order_fields(order, await self._title(order.assignment_id)),
            payment=payments[0] if payments else None,
            payments=payments,
        )

    async def start_payment(
        self, teacher_id: str, order_id: str, method: str
    ) -> tuple[PaymentOut, bool]:
        order = await self._order(teacher_id, order_id, lock=True)
        if order.status != "pending":
            await self.db.rollback()
            raise ConflictError("Заказ уже оплачен или возвращён", code="order_not_payable")
        existing = await self._pending_payment(order.id)
        if existing is not None:
            out = payment_out(existing)
            await self.db.rollback()
            return out, False
        try:
            remote = await payment_provider.create_payment(
                amount=order.amount,
                currency=order.currency,
                description=f"Заказ №{order.number}: {order.description}",
                reference=order.id,
                method=method,
            )
        except payment_provider.ProviderUnavailableError:
            await self.db.rollback()
            raise ServiceUnavailableError(
                "Платёжный сервис не отвечает, попробуйте позже",
                code="payment_provider_unavailable",
                headers={"Retry-After": str(PROVIDER_RETRY_AFTER_SECONDS)},
            ) from None
        payment = PaymentORM(
            order_id=order.id,
            amount=order.amount,
            currency=order.currency,
            method=method,
            provider=payment_provider.PROVIDER_NAME,
            provider_tx_id=remote.tx_id,
            pay_url=remote.pay_url,
        )
        self.db.add(payment)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            existing = await self._pending_payment(order.id)
            if existing is None:
                raise
            return payment_out(existing), False
        return payment_out(payment), True

    async def handle_webhook(self, event: WebhookIn, payload: dict[str, Any]) -> WebhookOut:
        provider = payment_provider.PROVIDER_NAME
        found = await self.db.scalar(
            select(PaymentORM).where(
                PaymentORM.provider == provider, PaymentORM.provider_tx_id == event.tx_id
            )
        )
        if found is None:
            raise NotFoundError("Платёж не найден", code="payment_not_found")
        order = await self.db.scalar(
            select(RetakeOrderORM)
            .where(RetakeOrderORM.id == found.order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        payment = await self.db.scalar(
            select(PaymentORM)
            .where(PaymentORM.id == found.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if order is None or payment is None:
            raise NotFoundError("Платёж не найден", code="payment_not_found")
        duplicate = await self.db.scalar(
            select(PaymentEventORM.id).where(PaymentEventORM.provider_event_id == event.event_id)
        )
        if duplicate is not None:
            out = WebhookOut(
                result="duplicate", payment_status=payment.status, order_status=order.status
            )
            await self.db.rollback()
            return out
        if event.amount != payment.amount or event.currency != payment.currency:
            await self.db.rollback()
            raise UnprocessableError(
                "Сумма или валюта не совпадает с платежом", code="amount_mismatch"
            )
        now = datetime.now(UTC)
        target = TRANSITIONS.get((payment.status, event.status))
        outcome = "ignored"
        if target is not None:
            outcome = "applied"
            payment.status = target
            payment.updated_at = now
            if target == "paid":
                payment.paid_at = now
                order.status = "paid"
                order.paid_at = now
                order.updated_at = now
            elif target == "refunded":
                order.status = "refunded"
                order.refunded_at = now
                order.updated_at = now
        self.db.add(
            PaymentEventORM(
                provider=provider,
                provider_event_id=event.event_id,
                payment_id=payment.id,
                event_type=event.status,
                outcome=outcome,
                amount=event.amount,
                currency=event.currency,
                payload=payload,
            )
        )
        payment_id, payment_status, order_status = payment.id, payment.status, order.status
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            row = (
                await self.db.execute(
                    select(PaymentORM.status, RetakeOrderORM.status)
                    .join(RetakeOrderORM, RetakeOrderORM.id == PaymentORM.order_id)
                    .where(PaymentORM.id == payment_id)
                )
            ).one()
            return WebhookOut(result="duplicate", payment_status=row[0], order_status=row[1])
        return WebhookOut(
            result="applied" if outcome == "applied" else "ignored",
            payment_status=payment_status,
            order_status=order_status,
        )
