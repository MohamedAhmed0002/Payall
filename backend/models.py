from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_serializer, field_validator
from sqlalchemy import CheckConstraint, Column, String, UniqueConstraint
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "user"
    __table_args__ = (
        CheckConstraint("reminder_days BETWEEN 1 AND 30"),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str
    email: str = Field(unique=True)
    username: str = Field(unique=True, index=True)
    password_hash: str
    role: str = "admin"
    currency: str = "CHF"
    reminder_days: int = 7
    created_at: datetime


class AuthToken(SQLModel, table=True):
    """A hashed, revocable session token. Raw tokens are never persisted."""

    __tablename__ = "auth_token"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    token_hash: str = Field(unique=True, index=True)
    expires_at: datetime
    revoked_at: datetime | None = None


class UserSubscription(SQLModel, table=True):
    __tablename__ = "usersubscription"
    __table_args__ = (
        CheckConstraint("price_rappen > 0"),
        CheckConstraint("billing_period IN ('weekly', 'monthly', 'yearly')"),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    service: str
    category_id: int = Field(foreign_key="category.id", index=True)
    subscription_id: int | None = Field(default=None, foreign_key="subscription.id", index=True)
    price_rappen: int
    currency: str
    billing_period: str
    start_date: date
    tracked_since: date
    auto_pay: bool
    auto_pay_since: date | None = None
    cancelled_at: date | None = None
    ends_on: date | None = None
    reminder_dismissed_for: date | None = None
    notification_enabled: bool


class Subscription(SQLModel, table=True):
    __tablename__ = "subscription"
    __table_args__ = (
        CheckConstraint("default_price_rappen > 0"),
        CheckConstraint("billing_period IN ('weekly', 'monthly', 'yearly')"),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(sa_column=Column("service", String, nullable=False))
    category_id: int = Field(foreign_key="category.id", index=True)
    default_price_rappen: int = Field(gt=0)
    billing_period: str


class Payment(SQLModel, table=True):
    __tablename__ = "payment"
    __table_args__ = (
        CheckConstraint("amount_rappen > 0"),
        CheckConstraint("method IN ('auto', 'manual')"),
        UniqueConstraint("subscription_id", "period_start"),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    subscription_id: int = Field(foreign_key="usersubscription.id", index=True)
    period_start: date
    amount_rappen: int
    currency: str
    amount_chf_rappen: int
    chf_per_unit_millionths: int
    rate_date: date
    paid_on: date
    method: str


class ExchangeRate(SQLModel, table=True):
    __tablename__ = "exchange_rate"
    __table_args__ = (
        UniqueConstraint("currency", "rate_date"),
        {"sqlite_autoincrement": True},
    )

    id: int | None = Field(default=None, primary_key=True)
    currency: str
    rate_date: date
    chf_per_unit_millionths: int
    fetched_at: datetime


class Category(SQLModel, table=True):
    __tablename__ = "category"
    __table_args__ = {"sqlite_autoincrement": True}

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True)


class SubscriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    catalog_id: int | None = Field(
        default=None,
        description="Catalog entry (GET /catalog) for a listed service. Leave out for a custom subscription.",
    )
    service: str | None = None
    category_id: int | None = None
    price: Decimal | None = None
    currency: Literal["CHF", "USD", "EUR"] = "CHF"
    billing_period: Literal["weekly", "monthly", "yearly"] | None = None
    start_date: date
    auto_pay: bool
    notification_enabled: bool = False

    @field_validator("price")
    @classmethod
    def validate_price_precision(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value.as_tuple().exponent < -2:
            raise ValueError("Price must have at most 2 decimal places")
        return value

    @field_serializer("price")
    def serialize_price(self, value: Decimal | None) -> float | None:
        return float(value) if value is not None else None


class SubscriptionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    service: str | None = None
    category_id: int | None = None
    price: Decimal | None = None
    currency: Literal["CHF", "USD", "EUR"] | None = None
    billing_period: Literal["weekly", "monthly", "yearly"] | None = None
    start_date: date | None = None
    auto_pay: bool | None = None
    notification_enabled: bool | None = None

    @field_validator("price")
    @classmethod
    def validate_price_precision(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value.as_tuple().exponent < -2:
            raise ValueError("Price must have at most 2 decimal places")
        return value


class SubscriptionOutput(BaseModel):
    id: int
    user_id: int
    category: str
    service: str
    category_id: int
    price: Decimal
    currency: Literal["CHF", "USD", "EUR"]
    billing_period: Literal["weekly", "monthly", "yearly"]
    catalog_id: int | None
    is_custom: bool
    start_date: date
    auto_pay: bool
    next_charge_date: date | None
    payment_status: Literal["paid", "pending"]
    status: Literal["active", "cancelled", "ended"]
    cancelled_at: date | None
    ends_on: date | None
    notification_enabled: bool

    @field_serializer("price")
    def serialize_price(self, value: Decimal) -> float:
        return float(value)


class CatalogItem(BaseModel):
    id: int
    name: str
    category_id: int
    category: str
    default_price: Decimal
    billing_period: Literal["weekly", "monthly", "yearly"]

    @field_serializer("default_price")
    def serialize_default_price(self, value: Decimal) -> float:
        return float(value)


class Error(BaseModel):
    error: str
    field: str
    message: str


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=256)


class SignupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    email: str
    username: str
    password: str


class PasswordChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str
    new_password: str


class PasswordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str


class MeOutput(BaseModel):
    id: int
    name: str
    username: str


class CurrentUserOutput(MeOutput):
    active_sessions: int


class AuthenticatedUser(BaseModel):
    id: int
    name: str
    username: str
    role: Literal["admin"]


class LoginOutput(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthenticatedUser


class SubscriptionList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subscriptions: list[SubscriptionOutput]
    monthly_total: Decimal
    annual_total: Decimal
    next_charge: "NextChargeOutput | None"
    currency: str
    cancelled_excluded: int
    totals_approximate: bool
    rates_as_of: date | None
    rates_missing: int

    @field_serializer("monthly_total")
    def serialize_monthly_total(self, value: Decimal) -> float:
        return float(value)

    @field_serializer("annual_total")
    def serialize_annual_total(self, value: Decimal) -> float:
        return float(value)


class NextChargeOutput(BaseModel):
    subscription_id: int
    service: str
    date: date
    amount: Decimal
    currency: Literal["CHF", "USD", "EUR"]

    @field_serializer("amount")
    def serialize_amount(self, value: Decimal) -> float:
        return float(value)


class PaymentOutput(BaseModel):
    id: int
    subscription_id: int
    service: str
    period_start: date
    amount: Decimal
    currency: Literal["CHF", "USD", "EUR"]
    amount_chf: Decimal
    exchange_rate: Decimal
    paid_on: date
    method: Literal["auto", "manual"]

    @field_serializer("amount")
    def serialize_amount(self, value: Decimal) -> float:
        return float(value)

    @field_serializer("amount_chf", "exchange_rate")
    def serialize_decimal(self, value: Decimal) -> float:
        return float(value)


class SettingsOutput(BaseModel):
    reminder_days: int
    currency: str


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reminder_days: int


class NotificationItem(BaseModel):
    subscription_id: int
    service: str
    reason: Literal["payment_overdue", "upcoming_payment"]
    date: date


class NotificationOutput(BaseModel):
    count: int
    message: str | None
    items: list[NotificationItem]


class HistoryPayment(BaseModel):
    type: Literal["payment"]
    date: date
    subscription_id: int
    service: str
    amount: Decimal
    currency: Literal["CHF", "USD", "EUR"]
    amount_chf: Decimal
    exchange_rate: Decimal
    method: Literal["auto", "manual"]

    @field_serializer("amount")
    def serialize_amount(self, value: Decimal) -> float:
        return float(value)

    @field_serializer("amount_chf", "exchange_rate")
    def serialize_decimal(self, value: Decimal) -> float:
        return float(value)


class HistoryCancellation(BaseModel):
    type: Literal["cancellation"]
    date: date
    subscription_id: int
    service: str
    ends_on: date


HistoryItem = HistoryPayment | HistoryCancellation


class HistoryOutput(BaseModel):
    items: list[HistoryItem]
