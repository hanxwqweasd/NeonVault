from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import User
from velmora_bot.db.repositories import AuditRepository, UserRepository
from velmora_bot.domain import utcnow
from velmora_bot.integrations.remnawave import RemnawaveClient
from velmora_bot.security import make_referral_code


class UserService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        remnawave: RemnawaveClient,
        referral_secret: str,
    ) -> None:
        self._sessions = session_factory
        self._remnawave = remnawave
        self._referral_secret = referral_secret

    async def register(
        self,
        *,
        telegram_id: int,
        username: str | None,
        full_name: str,
        referral_code: str | None = None,
    ) -> User:
        async with self._sessions() as session, session.begin():
            repository = UserRepository(session)
            user = await repository.by_telegram_id(telegram_id, for_update=True)
            if user is None:
                referrer = (
                    await repository.by_referral_code(referral_code) if referral_code else None
                )
                user = User(
                    telegram_id=telegram_id,
                    username=username,
                    full_name=full_name,
                    referral_code=make_referral_code(telegram_id, self._referral_secret),
                    referrer_id=(
                        referrer.id if referrer and referrer.telegram_id != telegram_id else None
                    ),
                    last_seen_at=utcnow(),
                )
                session.add(user)
                await session.flush()
                return user
            user.username = username
            user.full_name = full_name
            user.last_seen_at = utcnow()
            if user.referral_code is None:
                user.referral_code = make_referral_code(telegram_id, self._referral_secret)
            return user

    async def set_blocked(
        self,
        *,
        telegram_id: int,
        blocked: bool,
        actor_telegram_id: int,
    ) -> None:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None:
                raise ValueError("User not found")
            subscription = user.subscription
            if subscription:
                if blocked:
                    await self._remnawave.disable_user(subscription.remnawave_user_uuid)
                else:
                    await self._remnawave.update_user(
                        user_uuid=subscription.remnawave_user_uuid,
                        expires_at=subscription.expires_at,
                        traffic_limit_gb=subscription.traffic_limit_gb,
                        device_limit=subscription.device_limit,
                    )
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            if user is None:
                raise ValueError("User not found")
            user.is_blocked = blocked
            await AuditRepository(session).add(
                action="user.blocked" if blocked else "user.unblocked",
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=actor_telegram_id,
            )

    async def toggle_marketing(self, telegram_id: int) -> bool:
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            if user is None:
                raise ValueError("User not found")
            user.marketing_opt_in = not user.marketing_opt_in
            await AuditRepository(session).add(
                action=(
                    "user.marketing_opt_in" if user.marketing_opt_in else "user.marketing_opt_out"
                ),
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=telegram_id,
            )
            return user.marketing_opt_in
