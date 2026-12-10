from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Money = Decimal


def _stripped(value: str) -> str:
    value = " ".join(value.split())
    if not value:
        raise ValueError("Поле пустое")
    return value


class OrderIn(BaseModel):
    student_name: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=200)
    amount: Money = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    assignment_id: str | None = Field(default=None, max_length=64)
    student_id: str | None = Field(default=None, max_length=64)

    @field_validator("student_name", "description")
    @classmethod
    def not_blank(cls, value: str) -> str:
        return _stripped(value)


class PaymentIn(BaseModel):
    method: Literal["card", "qr"]


class PaymentOut(BaseModel):
    id: str
    method: str
    status: str
    amount: Money
    currency: str
    provider: str
    pay_url: str
    qr_url: str
    created_at: datetime
    paid_at: datetime | None


class OrderOut(BaseModel):
    id: str
    number: int
    student_name: str
    student_id: str | None
    assignment_id: str | None
    assignment_title: str | None
    description: str
    amount: Money
    currency: str
    status: str
    created_at: datetime
    paid_at: datetime | None
    refunded_at: datetime | None
    payment: PaymentOut | None


class OrderDetailOut(OrderOut):
    payments: list[PaymentOut]


class WebhookIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=64)
    tx_id: str = Field(min_length=1, max_length=64)
    status: Literal["paid", "failed", "refunded"]
    amount: Money = Field(max_digits=12, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class WebhookOut(BaseModel):
    result: Literal["applied", "ignored", "duplicate"]
    payment_status: str
    order_status: str
