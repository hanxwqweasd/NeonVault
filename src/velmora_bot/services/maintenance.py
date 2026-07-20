from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.repositories import AuditRepository, RuntimeStateRepository


@dataclass(frozen=True, slots=True)
class MaintenanceView:
    enabled: bool
    auto_triggered: bool
    reason: str
    remnawave_failures: int


class MaintenanceService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        auto_enable: bool,
        failure_threshold: int,
        default_message: str,
    ) -> None:
        self._sessions = session_factory
        self._auto_enable = auto_enable
        self._failure_threshold = failure_threshold
        self._default_message = default_message

    async def view(self) -> MaintenanceView:
        async with self._sessions() as session, session.begin():
            state = await RuntimeStateRepository(session).get()
            return MaintenanceView(
                enabled=state.maintenance_enabled,
                auto_triggered=state.maintenance_auto_triggered,
                reason=state.maintenance_reason or self._default_message,
                remnawave_failures=state.remnawave_failures,
            )

    async def toggle(self, *, actor_telegram_id: int) -> MaintenanceView:
        async with self._sessions() as session, session.begin():
            state = await RuntimeStateRepository(session).get(for_update=True)
            state.maintenance_enabled = not state.maintenance_enabled
            state.maintenance_auto_triggered = False
            state.maintenance_reason = self._default_message if state.maintenance_enabled else ""
            await AuditRepository(session).add(
                action=(
                    "maintenance.enabled" if state.maintenance_enabled else "maintenance.disabled"
                ),
                target_type="runtime",
                target_id="maintenance",
                actor_telegram_id=actor_telegram_id,
                details={"auto": False},
            )
            return MaintenanceView(
                enabled=state.maintenance_enabled,
                auto_triggered=False,
                reason=state.maintenance_reason or self._default_message,
                remnawave_failures=state.remnawave_failures,
            )

    async def observe_remnawave(self, healthy: bool) -> MaintenanceView:
        async with self._sessions() as session, session.begin():
            state = await RuntimeStateRepository(session).get(for_update=True)
            if healthy:
                state.remnawave_failures = 0
                if state.maintenance_auto_triggered:
                    state.maintenance_enabled = False
                    state.maintenance_auto_triggered = False
                    state.maintenance_reason = ""
                    await AuditRepository(session).add(
                        action="maintenance.auto_recovered",
                        target_type="runtime",
                        target_id="maintenance",
                    )
            else:
                state.remnawave_failures += 1
                if (
                    self._auto_enable
                    and state.remnawave_failures >= self._failure_threshold
                    and not state.maintenance_enabled
                ):
                    state.maintenance_enabled = True
                    state.maintenance_auto_triggered = True
                    state.maintenance_reason = self._default_message
                    await AuditRepository(session).add(
                        action="maintenance.auto_enabled",
                        target_type="runtime",
                        target_id="maintenance",
                        details={"failures": state.remnawave_failures},
                    )
            return MaintenanceView(
                enabled=state.maintenance_enabled,
                auto_triggered=state.maintenance_auto_triggered,
                reason=state.maintenance_reason or self._default_message,
                remnawave_failures=state.remnawave_failures,
            )
