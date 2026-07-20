from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from typing import Any, Literal

import structlog
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

log = structlog.get_logger()


class ResilientStorage(BaseStorage):
    """Use Redis for FSM and permanently fail over to process memory on an outage."""

    def __init__(self, primary: BaseStorage, *, allow_fallback: bool) -> None:
        self._primary = primary
        self._fallback = MemoryStorage()
        self._allow_fallback = allow_fallback
        self._fallback_active = False

    @property
    def backend(self) -> Literal["redis", "memory"]:
        return "memory" if self._fallback_active else "redis"

    def _activate_fallback(self, operation: str) -> None:
        if not self._allow_fallback:
            return
        if not self._fallback_active:
            self._fallback_active = True
            log.exception(
                "fsm_storage_degraded_to_memory",
                failed_operation=operation,
            )

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        if self._fallback_active:
            await self._fallback.set_state(key, state)
            return
        try:
            await self._primary.set_state(key, state)
        except Exception:
            self._activate_fallback("set_state")
            if not self._fallback_active:
                raise
            await self._fallback.set_state(key, state)

    async def get_state(self, key: StorageKey) -> str | None:
        if self._fallback_active:
            return await self._fallback.get_state(key)
        try:
            return await self._primary.get_state(key)
        except Exception:
            self._activate_fallback("get_state")
            if not self._fallback_active:
                raise
            return await self._fallback.get_state(key)

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        if self._fallback_active:
            await self._fallback.set_data(key, data)
            return
        try:
            await self._primary.set_data(key, data)
        except Exception:
            self._activate_fallback("set_data")
            if not self._fallback_active:
                raise
            await self._fallback.set_data(key, data)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        if self._fallback_active:
            return await self._fallback.get_data(key)
        try:
            return await self._primary.get_data(key)
        except Exception:
            self._activate_fallback("get_data")
            if not self._fallback_active:
                raise
            return await self._fallback.get_data(key)

    async def close(self) -> None:
        with suppress(Exception):
            await self._primary.close()
        await self._fallback.close()
