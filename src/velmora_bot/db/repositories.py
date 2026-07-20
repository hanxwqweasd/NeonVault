from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from velmora_bot.db.models import (
    AuditLog,
    GiftCode,
    Payment,
    Plan,
    PromoCode,
    PromoRedemption,
    ReferralReward,
    RuntimeState,
    Subscription,
    User,
    WalletTransaction,
)
from velmora_bot.domain import (
    GiftStatus,
    PaymentProvider,
    PaymentPurpose,
    PaymentStatus,
    PromoRedemptionStatus,
    ReferralRewardStatus,
    WalletTransactionKind,
    utcnow,
)


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_or_create(
        self,
        *,
        telegram_id: int,
        username: str | None,
        full_name: str,
    ) -> User:
        user = await self.by_telegram_id(telegram_id)
        if user is None:
            user = User(telegram_id=telegram_id, username=username, full_name=full_name)
            self.session.add(user)
            await self.session.flush()
            return user
        user.username = username
        user.full_name = full_name
        return user

    async def by_telegram_id(self, telegram_id: int, *, for_update: bool = False) -> User | None:
        stmt = (
            select(User)
            .where(User.telegram_id == telegram_id)
            .options(selectinload(User.subscription))
        )
        if for_update:
            stmt = stmt.with_for_update()
        return cast(User | None, await self.session.scalar(stmt))

    async def by_id(self, user_id: UUID, *, for_update: bool = False) -> User | None:
        stmt = select(User).where(User.id == user_id).options(selectinload(User.subscription))
        if for_update:
            stmt = stmt.with_for_update()
        return cast(User | None, await self.session.scalar(stmt))

    async def by_referral_code(self, code: str) -> User | None:
        stmt = select(User).where(User.referral_code == code.upper())
        return cast(User | None, await self.session.scalar(stmt))

    async def search(self, query: str, *, limit: int = 10) -> Sequence[User]:
        filters: list[ColumnElement[bool]] = [User.username.ilike(f"%{query.removeprefix('@')}%")]
        if query.isdigit():
            filters.append(User.telegram_id == int(query))
        stmt = (
            select(User)
            .where(or_(*filters))
            .options(selectinload(User.subscription))
            .order_by(User.created_at.desc())
            .limit(limit)
        )
        return (await self.session.scalars(stmt)).unique().all()

    async def active_telegram_ids(self, *, offset: int, limit: int) -> Sequence[int]:
        return await self.telegram_ids_for_segment("all", offset=offset, limit=limit)

    async def telegram_ids_for_segment(
        self,
        segment: str,
        *,
        offset: int,
        limit: int,
    ) -> Sequence[int]:
        now = utcnow()
        stmt = (
            select(User.telegram_id)
            .where(User.is_blocked.is_(False), User.marketing_opt_in.is_(True))
            .order_by(User.id)
            .offset(offset)
            .limit(limit)
        )
        if segment == "active":
            stmt = stmt.join(Subscription).where(Subscription.expires_at > now)
        elif segment == "expired":
            stmt = stmt.join(Subscription).where(Subscription.expires_at <= now)
        elif segment == "trial":
            paid_exists = (
                select(Payment.id)
                .where(
                    Payment.user_id == User.id,
                    Payment.purpose == PaymentPurpose.SUBSCRIPTION,
                    Payment.status == PaymentStatus.FULFILLED,
                )
                .exists()
            )
            stmt = stmt.where(User.trial_used.is_(True), ~paid_exists)
        elif segment == "new":
            stmt = stmt.where(User.created_at >= now - timedelta(days=7))
        elif segment == "wallet":
            stmt = stmt.where(User.balance_minor > 0)
        elif segment != "all":
            raise ValueError("Unknown broadcast segment")
        return (await self.session.scalars(stmt)).all()


class PlanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def active(self) -> Sequence[Plan]:
        stmt = (
            select(Plan)
            .where(Plan.is_active.is_(True))
            .order_by(Plan.sort_order, Plan.price_rub_minor)
        )
        return (await self.session.scalars(stmt)).all()

    async def all(self) -> Sequence[Plan]:
        stmt = select(Plan).order_by(Plan.sort_order, Plan.price_rub_minor)
        return (await self.session.scalars(stmt)).all()

    async def by_id(self, plan_id: UUID) -> Plan | None:
        return await self.session.get(Plan, plan_id)

    async def by_slug(self, slug: str) -> Plan | None:
        return cast(Plan | None, await self.session.scalar(select(Plan).where(Plan.slug == slug)))


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: UUID,
        plan_id: UUID | None,
        provider: PaymentProvider,
        amount_minor: int,
        currency: str,
        purpose: PaymentPurpose = PaymentPurpose.SUBSCRIPTION,
        gift_id: UUID | None = None,
    ) -> Payment:
        payment = Payment(
            user_id=user_id,
            plan_id=plan_id,
            provider=provider,
            purpose=purpose,
            amount_minor=amount_minor,
            currency=currency,
            gift_id=gift_id,
        )
        self.session.add(payment)
        await self.session.flush()
        return payment

    async def by_id(self, payment_id: UUID, *, for_update: bool = False) -> Payment | None:
        stmt = (
            select(Payment)
            .where(Payment.id == payment_id)
            .options(
                selectinload(Payment.plan),
                selectinload(Payment.user).selectinload(User.subscription),
                selectinload(Payment.gift).selectinload(GiftCode.plan),
                selectinload(Payment.promo_code),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return cast(Payment | None, await self.session.scalar(stmt))

    async def by_provider_id(
        self,
        provider: PaymentProvider,
        provider_payment_id: str,
        *,
        for_update: bool = False,
    ) -> Payment | None:
        stmt = (
            select(Payment)
            .where(
                Payment.provider == provider,
                Payment.provider_payment_id == provider_payment_id,
            )
            .options(
                selectinload(Payment.plan),
                selectinload(Payment.user).selectinload(User.subscription),
                selectinload(Payment.gift).selectinload(GiftCode.plan),
                selectinload(Payment.promo_code),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return cast(Payment | None, await self.session.scalar(stmt))

    async def pending_fulfillment(self, *, limit: int = 50) -> Sequence[UUID]:
        stmt = (
            select(Payment.id)
            .where(Payment.status == PaymentStatus.PAID)
            .order_by(Payment.paid_at.asc())
            .limit(limit)
        )
        return (await self.session.scalars(stmt)).all()

    async def latest(self, *, limit: int = 10) -> Sequence[Payment]:
        stmt = (
            select(Payment)
            .options(selectinload(Payment.user), selectinload(Payment.plan))
            .order_by(Payment.created_at.desc())
            .limit(limit)
        )
        return (await self.session.scalars(stmt)).unique().all()

    async def latest_subscription_for_user(self, user_id: UUID) -> Payment | None:
        stmt = (
            select(Payment)
            .where(
                Payment.user_id == user_id,
                Payment.purpose == PaymentPurpose.SUBSCRIPTION,
                Payment.status == PaymentStatus.FULFILLED,
            )
            .order_by(Payment.fulfilled_at.desc())
            .limit(1)
        )
        return cast(Payment | None, await self.session.scalar(stmt))


class WalletRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(
        self,
        *,
        user: User,
        amount_minor: int,
        kind: WalletTransactionKind,
        idempotency_key: str,
        description: str,
        payment_id: UUID | None = None,
    ) -> WalletTransaction:
        existing = await self.session.scalar(
            select(WalletTransaction).where(WalletTransaction.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing
        user.balance_minor += amount_minor
        if user.balance_minor < 0:
            raise ValueError("Insufficient wallet balance")
        transaction = WalletTransaction(
            user_id=user.id,
            payment_id=payment_id,
            kind=kind,
            amount_minor=amount_minor,
            balance_after_minor=user.balance_minor,
            idempotency_key=idempotency_key,
            description=description,
        )
        self.session.add(transaction)
        await self.session.flush()
        return transaction

    async def by_idempotency(self, key: str) -> WalletTransaction | None:
        return cast(
            WalletTransaction | None,
            await self.session.scalar(
                select(WalletTransaction).where(WalletTransaction.idempotency_key == key)
            ),
        )

    async def latest(self, user_id: UUID, *, limit: int = 5) -> Sequence[WalletTransaction]:
        stmt = (
            select(WalletTransaction)
            .where(WalletTransaction.user_id == user_id)
            .order_by(WalletTransaction.created_at.desc())
            .limit(limit)
        )
        return (await self.session.scalars(stmt)).all()


class RuntimeStateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, *, for_update: bool = False) -> RuntimeState:
        stmt = select(RuntimeState).where(RuntimeState.id == 1)
        if for_update:
            stmt = stmt.with_for_update()
        state = await self.session.scalar(stmt)
        if state is None:
            state = RuntimeState(id=1)
            self.session.add(state)
            await self.session.flush()
        return state


class SubscriptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_user_id(self, user_id: UUID, *, for_update: bool = False) -> Subscription | None:
        stmt = select(Subscription).where(Subscription.user_id == user_id)
        if for_update:
            stmt = stmt.with_for_update()
        return cast(Subscription | None, await self.session.scalar(stmt))


class EntitlementRepository:
    """Coordinates expiry reservations made by independent grant workflows."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def max_reserved_expiry(self, user_id: UUID) -> datetime | None:
        subscription_expiry = await self.session.scalar(
            select(func.max(Subscription.expires_at)).where(Subscription.user_id == user_id)
        )
        payment_expiry = await self.session.scalar(
            select(func.max(Payment.target_expires_at)).where(
                Payment.user_id == user_id,
                Payment.purpose == PaymentPurpose.SUBSCRIPTION,
                Payment.status.in_([PaymentStatus.PAID, PaymentStatus.FULFILLED]),
            )
        )
        gift_expiry = await self.session.scalar(
            select(func.max(GiftCode.target_expires_at)).where(
                GiftCode.recipient_user_id == user_id,
                GiftCode.status.in_([GiftStatus.REDEEMING, GiftStatus.REDEEMED]),
            )
        )
        referral_expiry = await self.session.scalar(
            select(func.max(ReferralReward.target_expires_at)).where(
                ReferralReward.referrer_user_id == user_id,
                ReferralReward.status.in_(
                    [
                        ReferralRewardStatus.PENDING,
                        ReferralRewardStatus.FAILED,
                        ReferralRewardStatus.FULFILLED,
                    ]
                ),
            )
        )
        return max(
            (
                expiry
                for expiry in (
                    subscription_expiry,
                    payment_expiry,
                    gift_expiry,
                    referral_expiry,
                )
                if expiry is not None
            ),
            default=None,
        )


class PromoRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_code(self, code: str, *, for_update: bool = False) -> PromoCode | None:
        stmt = select(PromoCode).where(PromoCode.code == code.upper())
        if for_update:
            stmt = stmt.with_for_update()
        return cast(PromoCode | None, await self.session.scalar(stmt))

    async def active(self, *, limit: int = 50) -> Sequence[PromoCode]:
        stmt = select(PromoCode).order_by(PromoCode.created_at.desc()).limit(limit)
        return (await self.session.scalars(stmt)).all()


class GiftRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def by_hash(self, code_hash: str, *, for_update: bool = False) -> GiftCode | None:
        stmt = (
            select(GiftCode)
            .where(GiftCode.code_hash == code_hash)
            .options(selectinload(GiftCode.plan))
        )
        if for_update:
            stmt = stmt.with_for_update()
        return cast(GiftCode | None, await self.session.scalar(stmt))


class ReferralRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def pending(self, *, limit: int = 50) -> Sequence[UUID]:
        from velmora_bot.domain import ReferralRewardStatus

        stmt = (
            select(ReferralReward.id)
            .where(
                ReferralReward.status.in_(
                    [ReferralRewardStatus.PENDING, ReferralRewardStatus.FAILED]
                )
            )
            .order_by(ReferralReward.created_at)
            .limit(limit)
        )
        return (await self.session.scalars(stmt)).all()


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(
        self,
        *,
        action: str,
        target_type: str,
        target_id: str,
        actor_telegram_id: int | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        self.session.add(
            AuditLog(
                actor_telegram_id=actor_telegram_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                details=details or {},
            )
        )

    async def latest(self, *, limit: int = 20) -> Sequence[AuditLog]:
        stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
        return (await self.session.scalars(stmt)).all()


class AnalyticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def snapshot(self) -> dict[str, int]:
        now = utcnow()
        users = await self.session.scalar(select(func.count()).select_from(User)) or 0
        active = (
            await self.session.scalar(
                select(func.count()).select_from(Subscription).where(Subscription.expires_at > now)
            )
            or 0
        )
        payments = (
            await self.session.scalar(
                select(func.count())
                .select_from(Payment)
                .where(Payment.status == PaymentStatus.FULFILLED)
            )
            or 0
        )
        revenue = (
            await self.session.scalar(
                select(func.coalesce(func.sum(Payment.amount_minor), 0)).where(
                    Payment.status == PaymentStatus.FULFILLED,
                    Payment.currency == "RUB",
                    Payment.provider != PaymentProvider.WALLET,
                )
            )
            or 0
        )
        gifts = (
            await self.session.scalar(
                select(func.count())
                .select_from(GiftCode)
                .where(GiftCode.status == GiftStatus.REDEEMED)
            )
            or 0
        )
        promo_uses = (
            await self.session.scalar(
                select(func.count())
                .select_from(PromoRedemption)
                .where(PromoRedemption.status == PromoRedemptionStatus.REDEEMED)
            )
            or 0
        )
        referral_rewards = (
            await self.session.scalar(
                select(func.count())
                .select_from(ReferralReward)
                .where(ReferralReward.status == ReferralRewardStatus.FULFILLED)
            )
            or 0
        )
        awaiting_payment = (
            await self.session.scalar(
                select(func.count())
                .select_from(Payment)
                .where(
                    Payment.status == PaymentStatus.PENDING,
                    Payment.created_at >= now - timedelta(days=1),
                )
            )
            or 0
        )
        awaiting_fulfillment = (
            await self.session.scalar(
                select(func.count())
                .select_from(Payment)
                .where(Payment.status == PaymentStatus.PAID)
            )
            or 0
        )
        wallet_liability = (
            await self.session.scalar(select(func.coalesce(func.sum(User.balance_minor), 0))) or 0
        )
        return {
            "users": int(users),
            "active_subscriptions": int(active),
            "fulfilled_payments": int(payments),
            "revenue_rub_minor": int(revenue),
            "redeemed_gifts": int(gifts),
            "promo_uses": int(promo_uses),
            "referral_rewards": int(referral_rewards),
            "awaiting_payment": int(awaiting_payment),
            "awaiting_fulfillment": int(awaiting_fulfillment),
            "wallet_liability_minor": int(wallet_liability),
        }
