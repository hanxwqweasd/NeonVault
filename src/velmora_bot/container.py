from __future__ import annotations

import asyncio
from dataclasses import dataclass
from inspect import isawaitable

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand, BotCommandScopeChat
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from velmora_bot.bot.admin import router as admin_router
from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.bot.user import router as user_router
from velmora_bot.config import Settings
from velmora_bot.db.base import create_engine, create_session_factory
from velmora_bot.db.seed import seed_default_plans
from velmora_bot.integrations.platega import PlategaClient
from velmora_bot.integrations.remnawave import RemnawaveClient
from velmora_bot.middleware import (
    BlockedUserMiddleware,
    MaintenanceMiddleware,
    RateLimitMiddleware,
)
from velmora_bot.security import SecretBox
from velmora_bot.services.gifts import GiftService
from velmora_bot.services.maintenance import MaintenanceService
from velmora_bot.services.notifications import NotificationService
from velmora_bot.services.payments import PaymentService
from velmora_bot.services.promotions import PromotionService
from velmora_bot.services.referrals import ReferralService
from velmora_bot.services.subscriptions import SubscriptionService
from velmora_bot.services.users import UserService
from velmora_bot.storage import ResilientStorage

log = structlog.get_logger()


async def _redis_ping(redis: Redis) -> bool:
    result = redis.ping()
    return bool(await result) if isawaitable(result) else bool(result)


@dataclass(slots=True)
class AppContainer:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    redis: Redis | None
    fsm_storage: BaseStorage
    bot: Bot
    dispatcher: Dispatcher
    emoji: EmojiCatalog
    remnawave: RemnawaveClient
    platega: PlategaClient | None
    users: UserService
    subscriptions: SubscriptionService
    payments: PaymentService
    promotions: PromotionService
    gifts: GiftService
    referrals: ReferralService
    notifications: NotificationService
    maintenance: MaintenanceService

    @classmethod
    async def create(cls, settings: Settings) -> AppContainer:
        engine = create_engine(settings.database_url, echo=False)
        sessions = create_session_factory(engine)
        redis_client = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        redis: Redis | None
        storage: BaseStorage
        try:
            await asyncio.wait_for(_redis_ping(redis_client), timeout=3)
        except Exception as exc:
            await redis_client.aclose(close_connection_pool=True)
            redis = None
            if settings.redis_required:
                await engine.dispose()
                raise RuntimeError(
                    "Redis is required but unavailable; check REDIS_URL or disable "
                    "REDIS_REQUIRED for a single bot replica"
                ) from exc
            log.warning(
                "redis_unavailable_memory_fallback",
                redis_required=False,
            )
            storage = MemoryStorage()
        else:
            redis = redis_client
            storage = ResilientStorage(
                RedisStorage(redis=redis_client),
                allow_fallback=not settings.redis_required,
            )
        bot = Bot(
            token=settings.bot_token.get_secret_value(),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        dispatcher = Dispatcher(storage=storage)
        remnawave = RemnawaveClient(
            base_url=settings.remnawave_base_url,
            token=settings.remnawave_api_token.get_secret_value(),
            internal_squad_uuid=settings.remnawave_internal_squad_uuid,
            timeout_seconds=settings.remnawave_timeout_seconds,
        )
        platega = None
        if settings.platega_enabled:
            assert settings.platega_merchant_id is not None
            assert settings.platega_secret is not None
            platega = PlategaClient(
                base_url=settings.platega_base_url,
                merchant_id=settings.platega_merchant_id.get_secret_value(),
                secret=settings.platega_secret.get_secret_value(),
                payment_method=settings.platega_payment_method,
                success_url=settings.payment_success_url,
                failed_url=settings.payment_failed_url,
            )
        secrets_box = SecretBox(settings.encryption_key.get_secret_value())
        subscriptions = SubscriptionService(
            session_factory=sessions,
            remnawave=remnawave,
            secrets=secrets_box,
        )
        users = UserService(
            sessions,
            remnawave,
            settings.telegram_webhook_secret.get_secret_value(),
        )
        promotions = PromotionService(
            sessions,
            reservation_minutes=settings.promo_reservation_minutes,
        )
        gifts = GiftService(
            session_factory=sessions,
            subscriptions=subscriptions,
            secrets_box=secrets_box,
            bot_username=settings.bot_username,
            lifetime_days=settings.gift_link_lifetime_days,
        )
        emoji = EmojiCatalog(settings)
        referrals = ReferralService(
            session_factory=sessions,
            subscriptions=subscriptions,
            bot_username=settings.bot_username,
            enabled=settings.referral_enabled,
            reward_days=settings.referral_reward_days,
            device_limit=settings.referral_device_limit,
            bot=bot,
            emoji=emoji,
        )
        notifications = NotificationService(
            session_factory=sessions,
            bot=bot,
            emoji=emoji,
            enabled=settings.subscription_reminders_enabled,
        )
        maintenance = MaintenanceService(
            sessions,
            auto_enable=settings.maintenance_auto_enable,
            failure_threshold=settings.maintenance_failure_threshold,
            default_message=settings.maintenance_message,
        )
        payments = PaymentService(
            session_factory=sessions,
            subscriptions=subscriptions,
            platega=platega,
            promotions=promotions,
            gifts=gifts,
            referrals=referrals,
            reconciliation_enabled=settings.payment_reconciliation_enabled,
            reconciliation_interval_minutes=(settings.payment_reconciliation_interval_minutes),
            reconciliation_lookback_days=settings.payment_reconciliation_lookback_days,
            wallet_enabled=settings.wallet_enabled,
            cashback_percent=settings.wallet_cashback_percent,
            auto_renew_enabled=settings.auto_renew_enabled,
            auto_renew_window_hours=settings.auto_renew_window_hours,
        )
        container = cls(
            settings=settings,
            engine=engine,
            sessions=sessions,
            redis=redis,
            fsm_storage=storage,
            bot=bot,
            dispatcher=dispatcher,
            emoji=emoji,
            remnawave=remnawave,
            platega=platega,
            users=users,
            subscriptions=subscriptions,
            payments=payments,
            promotions=promotions,
            gifts=gifts,
            referrals=referrals,
            notifications=notifications,
            maintenance=maintenance,
        )
        dispatcher["container"] = container
        dispatcher.update.outer_middleware(
            MaintenanceMiddleware(maintenance, admin_ids=set(settings.admin_ids))
        )
        dispatcher.update.outer_middleware(
            BlockedUserMiddleware(sessions, admin_ids=set(settings.admin_ids))
        )
        dispatcher.update.outer_middleware(RateLimitMiddleware(redis))
        dispatcher.include_router(admin_router)
        dispatcher.include_router(user_router)
        await seed_default_plans(sessions)
        return container

    async def close(self) -> None:
        await self.bot.session.close()
        await self.dispatcher.storage.close()
        await self.remnawave.close()
        if self.platega:
            await self.platega.close()
        await self.engine.dispose()

    @property
    def fsm_storage_backend(self) -> str:
        if isinstance(self.fsm_storage, ResilientStorage):
            return self.fsm_storage.backend
        if isinstance(self.fsm_storage, MemoryStorage):
            return "memory"
        return type(self.fsm_storage).__name__

    async def configure_bot_commands(self) -> None:
        user_commands = [
            BotCommand(command="start", description="Главная и подключение"),
            BotCommand(command="gift", description="Подарить VPN"),
            BotCommand(command="bonus", description="Бонусы за друзей"),
            BotCommand(command="help", description="Помощь с подключением"),
            BotCommand(command="paysupport", description="Помощь с оплатой"),
            BotCommand(command="privacy", description="Конфиденциальность"),
            BotCommand(command="terms", description="Условия сервиса"),
        ]
        await self.bot.set_my_commands(user_commands)
        admin_commands = [
            *user_commands,
            BotCommand(command="admin", description="Velmora Control"),
            BotCommand(command="promo", description="Создать промокод"),
            BotCommand(command="promos", description="Список промокодов"),
            BotCommand(command="reconcile", description="Проверить платежи"),
            BotCommand(command="payment", description="Карточка платежа"),
            BotCommand(command="balance", description="Изменить баланс пользователя"),
            BotCommand(command="emoji", description="Получить Premium Emoji ID"),
        ]
        for admin_id in self.settings.admin_ids:
            await self.bot.set_my_commands(
                admin_commands,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
