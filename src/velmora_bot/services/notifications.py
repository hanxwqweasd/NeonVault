from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import structlog
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.bot.callbacks import NavCallback
from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.db.models import Subscription, User
from velmora_bot.domain import SubscriptionStatus, utcnow

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class Reminder:
    subscription_id: UUID
    telegram_id: int
    kind: str
    text: str
    claimed_at: datetime


class NotificationService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        bot: Bot,
        emoji: EmojiCatalog,
        enabled: bool,
    ) -> None:
        self._sessions = session_factory
        self._bot = bot
        self._emoji = emoji
        self._enabled = enabled

    async def run_once(self, *, limit: int = 100) -> int:
        if not self._enabled:
            return 0
        reminders = await self._claim(limit)
        sent = 0
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Продлить VPN",
                        callback_data=NavCallback(page="plans").pack(),
                        style="primary",
                    )
                ]
            ]
        )
        for reminder in reminders:
            try:
                await self._bot.send_message(
                    reminder.telegram_id,
                    reminder.text,
                    reply_markup=keyboard,
                )
            except Exception:
                log.info(
                    "subscription_reminder_failed",
                    telegram_id=reminder.telegram_id,
                    kind=reminder.kind,
                )
                await self._release(reminder)
                continue
            sent += 1
        return sent

    async def _claim(self, limit: int) -> list[Reminder]:
        now = utcnow()
        one_day = now + timedelta(days=1)
        three_days = now + timedelta(days=3)
        async with self._sessions() as session, session.begin():
            rows = await session.execute(
                select(Subscription, User.telegram_id)
                .join(User, User.id == Subscription.user_id)
                .where(
                    User.is_blocked.is_(False),
                    Subscription.status.in_(
                        [SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED]
                    ),
                    or_(
                        and_(
                            Subscription.expires_at <= now,
                            Subscription.expired_notified_at.is_(None),
                        ),
                        and_(
                            Subscription.expires_at > now,
                            Subscription.expires_at <= one_day,
                            Subscription.reminded_1d_at.is_(None),
                        ),
                        and_(
                            Subscription.expires_at > one_day,
                            Subscription.expires_at <= three_days,
                            Subscription.reminded_3d_at.is_(None),
                        ),
                    ),
                )
                .order_by(Subscription.expires_at)
                .with_for_update(skip_locked=True)
                .limit(limit)
            )
            result: list[Reminder] = []
            for subscription, telegram_id in rows.all():
                if subscription.expires_at <= now:
                    kind = "expired"
                    subscription.expired_notified_at = now
                    subscription.status = SubscriptionStatus.EXPIRED
                    text = (
                        f"<b>{self._emoji.html('shield')} Подписка закончилась</b>\n\n"
                        "Продли её — персональная ссылка снова заработает автоматически."
                    )
                elif subscription.expires_at <= one_day:
                    kind = "1d"
                    subscription.reminded_1d_at = now
                    text = (
                        f"<b>{self._emoji.html('bolt')} Остался один день</b>\n\n"
                        f"VPN работает до <b>{subscription.expires_at:%d.%m.%Y}</b>. "
                        "Продление суммируется с текущим сроком."
                    )
                else:
                    kind = "3d"
                    subscription.reminded_3d_at = now
                    text = (
                        f"<b>{self._emoji.html('bolt')} Подписка скоро закончится</b>\n\n"
                        f"VPN работает до <b>{subscription.expires_at:%d.%m.%Y}</b>. "
                        "Можно продлить заранее без потери дней."
                    )
                result.append(
                    Reminder(
                        subscription_id=subscription.id,
                        telegram_id=int(telegram_id),
                        kind=kind,
                        text=text,
                        claimed_at=now,
                    )
                )
            return result

    async def _release(self, reminder: Reminder) -> None:
        async with self._sessions() as session, session.begin():
            subscription = await session.get(
                Subscription, reminder.subscription_id, with_for_update=True
            )
            if subscription is None:
                return
            if (
                reminder.kind == "expired"
                and subscription.expired_notified_at == reminder.claimed_at
            ):
                subscription.expired_notified_at = None
            elif reminder.kind == "1d" and subscription.reminded_1d_at == reminder.claimed_at:
                subscription.reminded_1d_at = None
            elif reminder.kind == "3d" and subscription.reminded_3d_at == reminder.claimed_at:
                subscription.reminded_3d_at = None
