import pytest
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from velmora_bot.middleware import RateLimitMiddleware
from velmora_bot.storage import ResilientStorage


class FailingStorage(MemoryStorage):
    async def get_state(self, key: StorageKey) -> str | None:
        raise ConnectionError("redis unavailable")


async def test_fsm_falls_back_to_memory_after_redis_error() -> None:
    storage = ResilientStorage(FailingStorage(), allow_fallback=True)
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)

    assert await storage.get_state(key) is None
    assert storage.backend == "memory"

    await storage.set_state(key, "AdminState:search_user")
    assert await storage.get_state(key) == "AdminState:search_user"


async def test_strict_fsm_storage_does_not_hide_redis_error() -> None:
    storage = ResilientStorage(FailingStorage(), allow_fallback=False)
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)

    with pytest.raises(ConnectionError, match="redis unavailable"):
        await storage.get_state(key)
    assert storage.backend == "redis"


async def test_rate_limit_uses_local_fallback_without_redis() -> None:
    middleware = RateLimitMiddleware(None, window_ms=600)

    assert await middleware._allow("ratelimit:1:message") is True
    assert await middleware._allow("ratelimit:1:message") is False
