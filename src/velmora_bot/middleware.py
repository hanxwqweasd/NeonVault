from __future__ import annotations

from collections.abc import Awaitable, Callable
from html import escape
from time import monotonic
from typing import Any

import structlog
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery, TelegramObject
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import User
from velmora_bot.services.maintenance import MaintenanceService

log = structlog.get_logger()


class MaintenanceMiddleware(BaseMiddleware):
    def __init__(self, maintenance: MaintenanceService, *, admin_ids: set[int]) -> None:
        self._maintenance = maintenance
        self._admin_ids = admin_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        actor = data.get("event_from_user")
        if actor is None or actor.id in self._admin_ids:
            return await handler(event, data)
        if isinstance(event, PreCheckoutQuery) or (
            isinstance(event, Message) and event.successful_payment is not None
        ):
            return await handler(event, data)
        state = await self._maintenance.view()
        if not state.enabled:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(state.reason, show_alert=True)
        elif isinstance(event, Message):
            await event.answer(f"<b>Технические работы</b>\n\n{escape(state.reason)}")
        return None


class BlockedUserMiddleware(BaseMiddleware):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        admin_ids: set[int],
    ) -> None:
        self._sessions = sessions
        self._admin_ids = admin_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        actor = data.get("event_from_user")
        if actor is None or actor.id in self._admin_ids:
            return await handler(event, data)
        async with self._sessions() as session:
            blocked = await session.scalar(
                select(User.is_blocked).where(User.telegram_id == actor.id)
            )
        if not blocked:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer("Доступ ограничен. Обратитесь в поддержку.", show_alert=True)
        elif isinstance(event, PreCheckoutQuery):
            await event.answer(
                ok=False,
                error_message="Доступ ограничен. Обратитесь в поддержку.",
            )
        elif isinstance(event, Message):
            await event.answer("Доступ ограничен. Обратитесь в поддержку.")
        return None


class RateLimitMiddleware(BaseMiddleware):
    def __init__(self, redis: Redis | None, *, window_ms: int = 600) -> None:
        self._redis = redis
        self._window_ms = window_ms
        self._local_deadlines: dict[str, float] = {}

    def _allow_locally(self, key: str) -> bool:
        now = monotonic()
        if self._local_deadlines.get(key, 0) > now:
            return False
        self._local_deadlines[key] = now + self._window_ms / 1000
        if len(self._local_deadlines) > 10_000:
            self._local_deadlines = {
                item: deadline for item, deadline in self._local_deadlines.items() if deadline > now
            }
        return True

    async def _allow(self, key: str) -> bool:
        if self._redis is None:
            return self._allow_locally(key)
        try:
            allowed = await self._redis.set(key, "1", nx=True, px=self._window_ms)
        except Exception:
            log.warning("rate_limit_degraded_to_memory")
            self._redis = None
            return self._allow_locally(key)
        return bool(allowed)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        actor = data.get("event_from_user")
        if actor is None:
            return await handler(event, data)
        if isinstance(event, PreCheckoutQuery) or (
            isinstance(event, Message) and event.successful_payment is not None
        ):
            return await handler(event, data)
        category = "message"
        if isinstance(event, CallbackQuery):
            category = (event.data or "callback").split(":", maxsplit=1)[0]
        key = f"ratelimit:{actor.id}:{category}"
        allowed = await self._allow(key)
        if allowed:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer("Слишком быстро — одну секунду")
        return None
