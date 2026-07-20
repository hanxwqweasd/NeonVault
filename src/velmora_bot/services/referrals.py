from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from aiogram import Bot
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.db.models import ReferralReward, User
from velmora_bot.db.repositories import (
    AuditRepository,
    EntitlementRepository,
    PaymentRepository,
    UserRepository,
)
from velmora_bot.domain import (
    PaymentPurpose,
    PaymentStatus,
    ReferralRewardStatus,
    calculate_target_expiry,
    utcnow,
)
from velmora_bot.services.subscriptions import SubscriptionService


@dataclass(frozen=True, slots=True)
class ReferralStats:
    code: str
    link: str
    invited: int
    rewarded: int
    reward_days: int


class ReferralService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        subscriptions: SubscriptionService,
        bot_username: str,
        enabled: bool,
        reward_days: int,
        device_limit: int,
        bot: Bot,
        emoji: EmojiCatalog,
    ) -> None:
        self._sessions = session_factory
        self._subscriptions = subscriptions
        self._bot_username = bot_username
        self._enabled = enabled
        self._reward_days = reward_days
        self._device_limit = device_limit
        self._bot = bot
        self._emoji = emoji

    async def stats(self, telegram_id: int) -> ReferralStats:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None or user.referral_code is None:
                raise ValueError("Реферальная ссылка ещё не создана")
            invited = await session.scalar(
                select(func.count()).select_from(User).where(User.referrer_id == user.id)
            )
            rewarded = await session.scalar(
                select(func.count())
                .select_from(ReferralReward)
                .where(
                    ReferralReward.referrer_user_id == user.id,
                    ReferralReward.status == ReferralRewardStatus.FULFILLED,
                )
            )
            code = user.referral_code
        return ReferralStats(
            code=code,
            link=f"https://t.me/{self._bot_username}?start=ref_{code}",
            invited=int(invited or 0),
            rewarded=int(rewarded or 0),
            reward_days=self._reward_days,
        )

    async def reward_for_payment(self, payment_id: UUID) -> bool:
        if not self._enabled:
            return False
        reward_id = await self._prepare(payment_id)
        if reward_id is None:
            return False
        return await self._fulfill(reward_id)

    async def retry_pending(self, *, limit: int = 50) -> int:
        if not self._enabled:
            return 0
        async with self._sessions() as session:
            reward_ids = list(
                await session.scalars(
                    select(ReferralReward.id)
                    .where(
                        ReferralReward.status.in_(
                            [ReferralRewardStatus.PENDING, ReferralRewardStatus.FAILED]
                        )
                    )
                    .order_by(ReferralReward.created_at)
                    .limit(limit)
                )
            )
        completed = 0
        for reward_id in reward_ids:
            if await self._fulfill(reward_id):
                completed += 1
        return completed

    async def _prepare(self, payment_id: UUID) -> UUID | None:
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if (
                payment is None
                or payment.status != PaymentStatus.FULFILLED
                or payment.purpose != PaymentPurpose.SUBSCRIPTION
                or payment.user.referrer_id is None
            ):
                return None
            existing = await session.scalar(
                select(ReferralReward).where(ReferralReward.referred_user_id == payment.user_id)
            )
            if existing is not None:
                return existing.id
            referrer = await UserRepository(session).by_id(
                payment.user.referrer_id, for_update=True
            )
            if referrer is None or referrer.is_blocked:
                return None
            current_expiry = await EntitlementRepository(session).max_reserved_expiry(referrer.id)
            reward = ReferralReward(
                referrer_user_id=referrer.id,
                referred_user_id=payment.user_id,
                source_payment_id=payment.id,
                reward_days=self._reward_days,
                target_expires_at=calculate_target_expiry(current_expiry, self._reward_days),
                status=ReferralRewardStatus.PENDING,
            )
            session.add(reward)
            await session.flush()
            await AuditRepository(session).add(
                action="referral.reward_created",
                target_type="referral_reward",
                target_id=str(reward.id),
                details={"payment_id": str(payment.id)},
            )
            return reward.id

    async def _fulfill(self, reward_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            reward = await session.get(ReferralReward, reward_id, with_for_update=True)
            if reward is None or reward.target_expires_at is None:
                return False
            if reward.status == ReferralRewardStatus.FULFILLED:
                return True
            now = utcnow()
            if (
                reward.fulfilling_started_at is not None
                and reward.fulfilling_started_at > now - timedelta(minutes=5)
            ):
                return False
            reward.fulfilling_started_at = now
            referrer = await UserRepository(session).by_id(reward.referrer_user_id)
            if referrer is None:
                return False
            telegram_id = referrer.telegram_id
            target = reward.target_expires_at
        try:
            access = await self._subscriptions.grant_until(
                telegram_id=telegram_id,
                target_expires_at=target,
                device_limit=self._device_limit,
                traffic_limit_gb=0,
                actor_telegram_id=None,
                source="referral",
            )
        except Exception as exc:
            async with self._sessions() as session, session.begin():
                failed = await session.get(ReferralReward, reward_id, with_for_update=True)
                if failed and failed.status != ReferralRewardStatus.FULFILLED:
                    failed.status = ReferralRewardStatus.FAILED
                    failed.failure_reason = type(exc).__name__
                    failed.fulfilling_started_at = None
            return False
        async with self._sessions() as session, session.begin():
            reward = await session.get(ReferralReward, reward_id, with_for_update=True)
            if reward is None:
                return False
            reward.status = ReferralRewardStatus.FULFILLED
            reward.fulfilled_at = reward.fulfilled_at or utcnow()
            reward.failure_reason = None
            reward.fulfilling_started_at = None
            await AuditRepository(session).add(
                action="referral.reward_fulfilled",
                target_type="referral_reward",
                target_id=str(reward.id),
                details={"days": reward.reward_days},
            )
        with suppress(Exception):
            await self._bot.send_message(
                telegram_id,
                f"<b>{self._emoji.html('gift')} Начислен бонус</b>\n\n"
                f"Друг оплатил Velmora — добавлено <b>{self._reward_days} дней</b>. "
                f"VPN теперь работает до <b>{access.expires_at:%d.%m.%Y}</b>.",
            )
        return True
