from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID


class UserRole(StrEnum):
    USER = "user"
    SUPPORT = "support"
    ADMIN = "admin"
    OWNER = "owner"


class PaymentProvider(StrEnum):
    TELEGRAM_STARS = "telegram_stars"
    PLATEGA = "platega"
    WALLET = "wallet"
    MANUAL = "manual"


class PaymentStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    FULFILLED = "fulfilled"
    FAILED = "failed"
    CANCELED = "canceled"
    CHARGEBACK = "chargeback"


class PaymentPurpose(StrEnum):
    SUBSCRIPTION = "subscription"
    GIFT = "gift"
    TOPUP = "topup"


class WalletTransactionKind(StrEnum):
    TOPUP = "topup"
    PURCHASE = "purchase"
    CASHBACK = "cashback"
    ADMIN = "admin"
    REFUND = "refund"


class GiftStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    REDEEMING = "redeeming"
    REDEEMED = "redeemed"
    CANCELED = "canceled"


class PromoRedemptionStatus(StrEnum):
    RESERVED = "reserved"
    REDEEMED = "redeemed"
    RELEASED = "released"


class ReferralRewardStatus(StrEnum):
    PENDING = "pending"
    FULFILLED = "fulfilled"
    FAILED = "failed"


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    SUSPENDED = "suspended"
    PENDING = "pending"


@dataclass(frozen=True, slots=True)
class Checkout:
    provider_payment_id: str
    url: str
    expires_in_seconds: int = 900


@dataclass(frozen=True, slots=True)
class EffectiveEntitlement:
    expires_at: datetime
    device_limit: int
    traffic_limit_gb: int


def utcnow() -> datetime:
    return datetime.now(UTC)


def calculate_target_expiry(
    current_expiry: datetime | None,
    days: int,
    *,
    now: datetime | None = None,
) -> datetime:
    point = now or utcnow()
    base = max(point, current_expiry) if current_expiry else point
    return base + timedelta(days=days)


def merge_entitlement(
    *,
    target_expires_at: datetime,
    target_device_limit: int,
    target_traffic_limit_gb: int,
    current_expires_at: datetime | None,
    current_device_limit: int | None,
    current_traffic_limit_gb: int | None,
) -> EffectiveEntitlement:
    expires_at = max(target_expires_at, current_expires_at or target_expires_at)
    device_limit = max(target_device_limit, current_device_limit or target_device_limit)
    current_traffic = (
        target_traffic_limit_gb if current_traffic_limit_gb is None else current_traffic_limit_gb
    )
    traffic_limit_gb = (
        0
        if 0 in {target_traffic_limit_gb, current_traffic}
        else max(target_traffic_limit_gb, current_traffic)
    )
    return EffectiveEntitlement(expires_at, device_limit, traffic_limit_gb)


def plan_invoice_payload(payment_id: UUID) -> str:
    return f"velmora:{payment_id}"


def parse_invoice_payload(payload: str) -> UUID:
    prefix, raw_id = payload.split(":", maxsplit=1)
    if prefix != "velmora":
        raise ValueError("Unknown invoice payload")
    return UUID(raw_id)
