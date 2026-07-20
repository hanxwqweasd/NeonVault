from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from velmora_bot.db.base import Base
from velmora_bot.domain import (
    GiftStatus,
    PaymentProvider,
    PaymentPurpose,
    PaymentStatus,
    PromoRedemptionStatus,
    ReferralRewardStatus,
    SubscriptionStatus,
    UserRole,
    WalletTransactionKind,
)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64), index=True)
    full_name: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        SqlEnum(UserRole, name="user_role", native_enum=False),
        default=UserRole.USER,
        nullable=False,
    )
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    trial_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    referrer_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    referral_code: Mapped[str | None] = mapped_column(String(20), unique=True, index=True)
    balance_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    auto_renew_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_renew_plan_id: Mapped[UUID | None] = mapped_column(ForeignKey("plans.id"), index=True)
    cart_plan_id: Mapped[UUID | None] = mapped_column(ForeignKey("plans.id"), index=True)
    auto_renew_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    marketing_opt_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    subscription: Mapped[Subscription | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    payments: Mapped[list[Payment]] = relationship(
        back_populates="user", foreign_keys="Payment.user_id"
    )
    referrer: Mapped[User | None] = relationship(remote_side="User.id", foreign_keys=[referrer_id])
    wallet_transactions: Mapped[list[WalletTransaction]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Plan(TimestampMixin, Base):
    __tablename__ = "plans"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(96), nullable=False)
    description: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    price_rub_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    price_xtr: Mapped[int] = mapped_column(Integer, nullable=False)
    device_limit: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    traffic_limit_gb: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=100, nullable=False)

    payments: Mapped[list[Payment]] = relationship(back_populates="plan")


class Payment(TimestampMixin, Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("provider", "provider_payment_id", name="uq_payment_provider_id"),
        Index("ix_payments_reconciliation", "provider", "status", "provider_checked_at"),
    )

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    plan_id: Mapped[UUID | None] = mapped_column(ForeignKey("plans.id"))
    provider: Mapped[PaymentProvider] = mapped_column(
        SqlEnum(PaymentProvider, name="payment_provider", native_enum=False), nullable=False
    )
    purpose: Mapped[PaymentPurpose] = mapped_column(
        SqlEnum(PaymentPurpose, name="payment_purpose", native_enum=False),
        default=PaymentPurpose.SUBSCRIPTION,
        nullable=False,
    )
    status: Mapped[PaymentStatus] = mapped_column(
        SqlEnum(PaymentStatus, name="payment_status", native_enum=False),
        default=PaymentStatus.PENDING,
        index=True,
        nullable=False,
    )
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), index=True)
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    discount_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bonus_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    checkout_url: Mapped[str | None] = mapped_column(Text)
    checkout_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    target_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfillment_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(String(512))
    raw_provider_data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    promo_code_id: Mapped[UUID | None] = mapped_column(ForeignKey("promo_codes.id"), index=True)
    gift_id: Mapped[UUID | None] = mapped_column(ForeignKey("gift_codes.id"), unique=True)

    user: Mapped[User] = relationship(back_populates="payments", foreign_keys=[user_id])
    plan: Mapped[Plan | None] = relationship(back_populates="payments")
    promo_code: Mapped[PromoCode | None] = relationship(back_populates="payments")
    gift: Mapped[GiftCode | None] = relationship(back_populates="payment", foreign_keys=[gift_id])


class Subscription(TimestampMixin, Base):
    __tablename__ = "subscriptions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id"), unique=True, index=True, nullable=False
    )
    remnawave_user_uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    subscription_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[SubscriptionStatus] = mapped_column(
        SqlEnum(SubscriptionStatus, name="subscription_status", native_enum=False),
        default=SubscriptionStatus.PENDING,
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False
    )
    device_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    traffic_limit_gb: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reminded_3d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminded_1d_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expired_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="subscription")


class PromoCode(TimestampMixin, Base):
    __tablename__ = "promo_codes"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    discount_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    discount_rub_minor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bonus_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_uses: Mapped[int | None] = mapped_column(Integer)
    per_user_limit: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    payments: Mapped[list[Payment]] = relationship(back_populates="promo_code")
    redemptions: Mapped[list[PromoRedemption]] = relationship(back_populates="promo_code")


class PromoRedemption(TimestampMixin, Base):
    __tablename__ = "promo_redemptions"
    __table_args__ = (UniqueConstraint("payment_id", name="uq_promo_redemptions_payment"),)

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    promo_code_id: Mapped[UUID] = mapped_column(ForeignKey("promo_codes.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    payment_id: Mapped[UUID] = mapped_column(ForeignKey("payments.id"), nullable=False)
    status: Mapped[PromoRedemptionStatus] = mapped_column(
        SqlEnum(PromoRedemptionStatus, name="promo_redemption_status", native_enum=False),
        default=PromoRedemptionStatus.RESERVED,
        index=True,
        nullable=False,
    )
    reservation_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False
    )
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    promo_code: Mapped[PromoCode] = relationship(back_populates="redemptions")


class GiftCode(TimestampMixin, Base):
    __tablename__ = "gift_codes"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    code_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    purchaser_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    plan_id: Mapped[UUID] = mapped_column(ForeignKey("plans.id"), nullable=False)
    recipient_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[GiftStatus] = mapped_column(
        SqlEnum(GiftStatus, name="gift_status", native_enum=False),
        default=GiftStatus.PENDING,
        index=True,
        nullable=False,
    )
    target_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False
    )
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    redeeming_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    payment: Mapped[Payment | None] = relationship(
        back_populates="gift", foreign_keys="Payment.gift_id"
    )
    plan: Mapped[Plan] = relationship()


class ReferralReward(TimestampMixin, Base):
    __tablename__ = "referral_rewards"
    __table_args__ = (
        UniqueConstraint("referred_user_id", name="uq_referral_reward_referred_user"),
    )

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    referrer_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    referred_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    source_payment_id: Mapped[UUID] = mapped_column(ForeignKey("payments.id"), unique=True)
    reward_days: Mapped[int] = mapped_column(Integer, nullable=False)
    target_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[ReferralRewardStatus] = mapped_column(
        SqlEnum(ReferralRewardStatus, name="referral_reward_status", native_enum=False),
        default=ReferralRewardStatus.PENDING,
        index=True,
        nullable=False,
    )
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfilling_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(String(512))


class WalletTransaction(Base):
    __tablename__ = "wallet_transactions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    payment_id: Mapped[UUID | None] = mapped_column(ForeignKey("payments.id"), index=True)
    kind: Mapped[WalletTransactionKind] = mapped_column(
        SqlEnum(WalletTransactionKind, name="wallet_transaction_kind", native_enum=False),
        nullable=False,
    )
    amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="wallet_transactions")
    payment: Mapped[Payment | None] = relationship()


class RuntimeState(Base):
    __tablename__ = "runtime_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    maintenance_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    maintenance_auto_triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    maintenance_reason: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    remnawave_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=uuid4)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )
