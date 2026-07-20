from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import GiftCode
from velmora_bot.db.repositories import (
    AuditRepository,
    EntitlementRepository,
    GiftRepository,
    PaymentRepository,
    UserRepository,
)
from velmora_bot.domain import GiftStatus, PaymentStatus, calculate_target_expiry, utcnow
from velmora_bot.security import SecretBox, hash_token
from velmora_bot.services.subscriptions import AccessView, SubscriptionService


class GiftValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class GiftOutcome:
    gift_id: UUID
    link: str


class GiftService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        subscriptions: SubscriptionService,
        secrets_box: SecretBox,
        bot_username: str,
        lifetime_days: int,
    ) -> None:
        self._sessions = session_factory
        self._subscriptions = subscriptions
        self._secrets = secrets_box
        self._bot_username = bot_username
        self._lifetime_days = lifetime_days

    async def create_pending(
        self,
        session: AsyncSession,
        *,
        purchaser_user_id: UUID,
        plan_id: UUID,
    ) -> GiftCode:
        token = secrets.token_urlsafe(18)
        gift = GiftCode(
            code_hash=hash_token(token),
            code_encrypted=self._secrets.encrypt(token),
            purchaser_user_id=purchaser_user_id,
            plan_id=plan_id,
            status=GiftStatus.PENDING,
            expires_at=utcnow() + timedelta(days=self._lifetime_days),
        )
        session.add(gift)
        await session.flush()
        return gift

    async def activate_for_payment(self, payment_id: UUID) -> GiftOutcome:
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None or payment.gift is None:
                raise GiftValidationError("Подарок не найден")
            if payment.status not in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
                raise GiftValidationError("Подарок ещё не оплачен")
            gift = payment.gift
            activated = gift.status == GiftStatus.PENDING
            if gift.status == GiftStatus.PENDING:
                gift.status = GiftStatus.READY
            payment.status = PaymentStatus.FULFILLED
            payment.fulfilled_at = payment.fulfilled_at or utcnow()
            token = self._secrets.decrypt(gift.code_encrypted)
            if activated:
                await AuditRepository(session).add(
                    action="gift.activated",
                    target_type="gift",
                    target_id=str(gift.id),
                    details={"payment_id": str(payment.id)},
                )
            return GiftOutcome(gift.id, self._link(token))

    async def outcome_for_payment(self, payment_id: UUID) -> GiftOutcome | None:
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            if payment is None or payment.gift is None or payment.gift.status == GiftStatus.PENDING:
                return None
            token = self._secrets.decrypt(payment.gift.code_encrypted)
            return GiftOutcome(payment.gift.id, self._link(token))

    async def redeem(self, *, token: str, recipient_telegram_id: int) -> AccessView:
        token_hash = hash_token(token)
        expired = False
        async with self._sessions() as session, session.begin():
            gift = await GiftRepository(session).by_hash(token_hash, for_update=True)
            if gift is None:
                raise GiftValidationError("Подарочная ссылка недействительна")
            recipient = await UserRepository(session).by_telegram_id(
                recipient_telegram_id, for_update=True
            )
            if recipient is None:
                raise GiftValidationError("Сначала откройте бота командой /start")
            if gift.status == GiftStatus.REDEEMED:
                if gift.recipient_user_id != recipient.id:
                    raise GiftValidationError("Этот подарок уже активирован другим пользователем")
                existing_redemption = True
            else:
                existing_redemption = False
            if gift.expires_at <= utcnow() and not existing_redemption:
                gift.status = GiftStatus.CANCELED
                gift.redeeming_started_at = None
                expired = True
            else:
                if gift.status == GiftStatus.PENDING:
                    raise GiftValidationError("Оплата подарка ещё не подтверждена")
                if gift.status == GiftStatus.REDEEMING and gift.recipient_user_id != recipient.id:
                    raise GiftValidationError("Подарок уже активируется другим пользователем")
                if (
                    gift.status == GiftStatus.REDEEMING
                    and gift.redeeming_started_at is not None
                    and gift.redeeming_started_at > utcnow() - timedelta(minutes=5)
                ):
                    raise GiftValidationError("Подарок уже активируется — попробуйте через минуту")
                if not existing_redemption:
                    if gift.target_expires_at is None:
                        current_expiry = await EntitlementRepository(session).max_reserved_expiry(
                            recipient.id
                        )
                        gift.target_expires_at = calculate_target_expiry(
                            current_expiry, gift.plan.duration_days
                        )
                    gift.status = GiftStatus.REDEEMING
                    gift.recipient_user_id = recipient.id
                    gift.redeeming_started_at = utcnow()
            target = gift.target_expires_at
            plan = gift.plan

        if expired:
            raise GiftValidationError("Срок подарочной ссылки закончился")
        if existing_redemption:
            access = await self._subscriptions.view_for_telegram_user(recipient_telegram_id)
            if access is None:
                raise GiftValidationError("Не удалось восстановить подарочный доступ")
            return access
        if target is None:
            access = await self._subscriptions.view_for_telegram_user(recipient_telegram_id)
            if access is None:
                raise GiftValidationError("Не удалось восстановить подарочный доступ")
            return access

        try:
            access = await self._subscriptions.grant_until(
                telegram_id=recipient_telegram_id,
                target_expires_at=target,
                device_limit=plan.device_limit,
                traffic_limit_gb=plan.traffic_limit_gb,
                actor_telegram_id=recipient_telegram_id,
                source="gift",
            )
        except Exception:
            async with self._sessions() as session, session.begin():
                gift = await GiftRepository(session).by_hash(token_hash, for_update=True)
                if gift and gift.status == GiftStatus.REDEEMING:
                    gift.status = GiftStatus.READY
                    gift.recipient_user_id = None
                    gift.redeeming_started_at = None
            raise

        async with self._sessions() as session, session.begin():
            gift = await GiftRepository(session).by_hash(token_hash, for_update=True)
            if gift is None:
                raise RuntimeError("Gift disappeared after redemption")
            gift.status = GiftStatus.REDEEMED
            gift.redeemed_at = utcnow()
            gift.redeeming_started_at = None
            await AuditRepository(session).add(
                action="gift.redeemed",
                target_type="gift",
                target_id=str(gift.id),
                actor_telegram_id=recipient_telegram_id,
            )
        return access

    def _link(self, token: str) -> str:
        return f"https://t.me/{self._bot_username}?start=gift_{token}"
