from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import Subscription
from velmora_bot.db.repositories import AuditRepository, PaymentRepository, UserRepository
from velmora_bot.domain import (
    PaymentStatus,
    SubscriptionStatus,
    calculate_target_expiry,
    merge_entitlement,
    utcnow,
)
from velmora_bot.integrations.remnawave import (
    RemnawaveClient,
    RemnawaveError,
    RemnawaveUser,
)
from velmora_bot.security import SecretBox

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class AccessView:
    status: SubscriptionStatus
    expires_at: datetime
    device_limit: int
    traffic_limit_gb: int
    subscription_url: str

    @property
    def is_active(self) -> bool:
        return self.status == SubscriptionStatus.ACTIVE and self.expires_at > utcnow()


@dataclass(frozen=True, slots=True)
class SubscriptionDashboard:
    access: AccessView
    used_traffic_bytes: int
    lifetime_used_traffic_bytes: int
    online_at: datetime | None
    devices: tuple[DeviceView, ...]
    live_data_available: bool


@dataclass(frozen=True, slots=True)
class DeviceView:
    key: str
    label: str
    created_at: datetime | None


def device_key(hwid: str) -> str:
    return sha256(hwid.encode()).hexdigest()[:12]


class SubscriptionService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        remnawave: RemnawaveClient,
        secrets: SecretBox,
    ) -> None:
        self._sessions = session_factory
        self._remnawave = remnawave
        self._secrets = secrets

    async def view_for_telegram_user(self, telegram_id: int) -> AccessView | None:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None or user.subscription is None:
                return None
            subscription = user.subscription
            status = subscription.status
            if subscription.expires_at <= utcnow() and status == SubscriptionStatus.ACTIVE:
                status = SubscriptionStatus.EXPIRED
            return AccessView(
                status=status,
                expires_at=subscription.expires_at,
                device_limit=subscription.device_limit,
                traffic_limit_gb=subscription.traffic_limit_gb,
                subscription_url=self._secrets.decrypt(subscription.subscription_url_encrypted),
            )

    async def dashboard_for_telegram_user(self, telegram_id: int) -> SubscriptionDashboard | None:
        access = await self.view_for_telegram_user(telegram_id)
        if access is None:
            return None
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None or user.subscription is None:
                return None
            user_uuid = user.subscription.remnawave_user_uuid
        try:
            usage = await self._remnawave.get_usage(user_uuid)
            devices = await self._remnawave.get_devices(user_uuid)
        except RemnawaveError:
            log.info("subscription_dashboard_live_data_unavailable", telegram_id=telegram_id)
            return SubscriptionDashboard(access, 0, 0, None, (), False)
        device_views = tuple(
            DeviceView(
                key=device_key(device.hwid),
                label=(
                    " · ".join(part for part in (device.platform, device.device_model) if part)
                    or "Неизвестное устройство"
                ),
                created_at=device.created_at,
            )
            for device in devices
        )
        return SubscriptionDashboard(
            access=access,
            used_traffic_bytes=usage.used_traffic_bytes,
            lifetime_used_traffic_bytes=usage.lifetime_used_traffic_bytes,
            online_at=usage.online_at,
            devices=device_views,
            live_data_available=True,
        )

    async def reset_devices(self, telegram_id: int) -> int:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None or user.subscription is None:
                raise ValueError("Активная подписка не найдена")
            user_uuid = user.subscription.remnawave_user_uuid
        devices = await self._remnawave.get_devices(user_uuid)
        await self._remnawave.delete_all_devices(user_uuid)
        return len(devices)

    async def delete_device(self, telegram_id: int, key: str) -> str:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None or user.subscription is None:
                raise ValueError("Активная подписка не найдена")
            user_uuid = user.subscription.remnawave_user_uuid
        devices = await self._remnawave.get_devices(user_uuid)
        matches = [device for device in devices if device_key(device.hwid) == key]
        if len(matches) != 1:
            raise ValueError("Устройство уже удалено или список изменился")
        device = matches[0]
        await self._remnawave.delete_device(user_uuid, device.hwid)
        return (
            " · ".join(part for part in (device.platform, device.device_model) if part)
            or "Неизвестное устройство"
        )

    async def fulfill_payment(self, payment_id: UUID) -> bool:
        """Set an exact, precomputed entitlement in Remnawave and persist the result."""
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None:
                return False
            if payment.status == PaymentStatus.FULFILLED:
                return True
            if payment.status != PaymentStatus.PAID or payment.target_expires_at is None:
                return False
            if payment.plan is None:
                log.error("subscription_payment_has_no_plan", payment_id=str(payment.id))
                return False
            now = utcnow()
            if (
                payment.fulfillment_started_at is not None
                and payment.fulfillment_started_at > now - timedelta(minutes=5)
            ):
                return False
            payment.fulfillment_started_at = now
            user = payment.user
            subscription = user.subscription
            target = payment.target_expires_at
            device_limit = payment.plan.device_limit
            traffic_limit_gb = payment.plan.traffic_limit_gb
            remnawave_uuid = subscription.remnawave_user_uuid if subscription else None
            remnawave_username = self._remnawave_username(user.telegram_id)
            telegram_id = user.telegram_id

        try:
            remote = await self._provision_remote(
                remnawave_uuid=remnawave_uuid,
                username=remnawave_username,
                telegram_id=telegram_id,
                expires_at=target,
                traffic_limit_gb=traffic_limit_gb,
                device_limit=device_limit,
            )
        except Exception as exc:
            log.exception("payment_fulfillment_remote_failed", payment_id=str(payment_id))
            async with self._sessions() as session, session.begin():
                payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
                if payment and payment.status == PaymentStatus.PAID:
                    payment.fulfillment_started_at = None
                    payment.failure_reason = type(exc).__name__
            return False

        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None:
                return False
            if payment.status == PaymentStatus.FULFILLED:
                return True
            if payment.status != PaymentStatus.PAID:
                return False
            if payment.plan is None:
                return False
            subscription = payment.user.subscription
            encrypted_url = self._secrets.encrypt(remote.subscription_url)
            if subscription is None:
                subscription = Subscription(
                    user_id=payment.user_id,
                    remnawave_user_uuid=remote.uuid,
                    subscription_url_encrypted=encrypted_url,
                    status=SubscriptionStatus.ACTIVE,
                    expires_at=payment.target_expires_at or remote.expires_at,
                    device_limit=payment.plan.device_limit,
                    traffic_limit_gb=payment.plan.traffic_limit_gb,
                )
                session.add(subscription)
            else:
                subscription.remnawave_user_uuid = remote.uuid
                subscription.subscription_url_encrypted = encrypted_url
                subscription.status = SubscriptionStatus.ACTIVE
                subscription.expires_at = payment.target_expires_at or remote.expires_at
                subscription.device_limit = payment.plan.device_limit
                subscription.traffic_limit_gb = payment.plan.traffic_limit_gb
            subscription.reminded_3d_at = None
            subscription.reminded_1d_at = None
            subscription.expired_notified_at = None
            payment.status = PaymentStatus.FULFILLED
            payment.fulfilled_at = utcnow()
            payment.fulfillment_started_at = None
            payment.failure_reason = None
            await AuditRepository(session).add(
                action="payment.fulfilled",
                target_type="payment",
                target_id=str(payment.id),
                details={"remnawave_user_uuid": remote.uuid},
            )
        return True

    async def grant_access(
        self,
        *,
        telegram_id: int,
        days: int,
        device_limit: int,
        traffic_limit_gb: int,
        actor_telegram_id: int | None,
        mark_trial_used: bool = False,
    ) -> AccessView:
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            if user is None:
                raise ValueError("User has not opened the bot yet")
            if mark_trial_used and user.trial_used:
                raise ValueError("Trial has already been used")
            subscription = user.subscription
            current_expiry = subscription.expires_at if subscription else None
            target = calculate_target_expiry(current_expiry, days)
            remnawave_uuid = subscription.remnawave_user_uuid if subscription else None
            if mark_trial_used:
                user.trial_used = True
            user_id = user.id

        try:
            remote = await self._provision_remote(
                remnawave_uuid=remnawave_uuid,
                username=self._remnawave_username(telegram_id),
                telegram_id=telegram_id,
                expires_at=target,
                traffic_limit_gb=traffic_limit_gb,
                device_limit=device_limit,
            )
        except Exception:
            if mark_trial_used:
                async with self._sessions() as session, session.begin():
                    failed_user = await UserRepository(session).by_id(user_id, for_update=True)
                    if failed_user and failed_user.subscription is None:
                        failed_user.trial_used = False
            raise

        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_id(user_id, for_update=True)
            if user is None:
                raise RuntimeError("User disappeared during access grant")
            encrypted_url = self._secrets.encrypt(remote.subscription_url)
            if user.subscription is None:
                user.subscription = Subscription(
                    remnawave_user_uuid=remote.uuid,
                    subscription_url_encrypted=encrypted_url,
                    status=SubscriptionStatus.ACTIVE,
                    expires_at=target,
                    device_limit=device_limit,
                    traffic_limit_gb=traffic_limit_gb,
                )
            else:
                user.subscription.remnawave_user_uuid = remote.uuid
                user.subscription.subscription_url_encrypted = encrypted_url
                user.subscription.status = SubscriptionStatus.ACTIVE
                user.subscription.expires_at = target
                user.subscription.device_limit = device_limit
                user.subscription.traffic_limit_gb = traffic_limit_gb
            user.subscription.reminded_3d_at = None
            user.subscription.reminded_1d_at = None
            user.subscription.expired_notified_at = None
            await AuditRepository(session).add(
                action="subscription.granted",
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=actor_telegram_id,
                details={"days": days, "trial": mark_trial_used},
            )

        return AccessView(
            status=SubscriptionStatus.ACTIVE,
            expires_at=target,
            device_limit=device_limit,
            traffic_limit_gb=traffic_limit_gb,
            subscription_url=remote.subscription_url,
        )

    async def grant_until(
        self,
        *,
        telegram_id: int,
        target_expires_at: datetime,
        device_limit: int,
        traffic_limit_gb: int,
        actor_telegram_id: int | None,
        source: str,
    ) -> AccessView:
        """Apply an exact entitlement; retries are safe because the date never changes."""
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None:
                raise ValueError("User has not opened the bot yet")
            subscription = user.subscription
            remnawave_uuid = subscription.remnawave_user_uuid if subscription else None
            entitlement = merge_entitlement(
                target_expires_at=target_expires_at,
                target_device_limit=device_limit,
                target_traffic_limit_gb=traffic_limit_gb,
                current_expires_at=subscription.expires_at if subscription else None,
                current_device_limit=subscription.device_limit if subscription else None,
                current_traffic_limit_gb=(subscription.traffic_limit_gb if subscription else None),
            )
            effective_expiry = entitlement.expires_at
            effective_devices = entitlement.device_limit
            effective_traffic = entitlement.traffic_limit_gb
            user_id = user.id

        remote = await self._provision_remote(
            remnawave_uuid=remnawave_uuid,
            username=self._remnawave_username(telegram_id),
            telegram_id=telegram_id,
            expires_at=effective_expiry,
            traffic_limit_gb=effective_traffic,
            device_limit=effective_devices,
        )

        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_id(user_id, for_update=True)
            if user is None:
                raise RuntimeError("User disappeared during exact access grant")
            encrypted_url = self._secrets.encrypt(remote.subscription_url)
            if user.subscription is None:
                user.subscription = Subscription(
                    remnawave_user_uuid=remote.uuid,
                    subscription_url_encrypted=encrypted_url,
                    status=SubscriptionStatus.ACTIVE,
                    expires_at=effective_expiry,
                    device_limit=effective_devices,
                    traffic_limit_gb=effective_traffic,
                )
            else:
                user.subscription.remnawave_user_uuid = remote.uuid
                user.subscription.subscription_url_encrypted = encrypted_url
                user.subscription.status = SubscriptionStatus.ACTIVE
                user.subscription.expires_at = effective_expiry
                user.subscription.device_limit = effective_devices
                user.subscription.traffic_limit_gb = effective_traffic
            user.subscription.reminded_3d_at = None
            user.subscription.reminded_1d_at = None
            user.subscription.expired_notified_at = None
            await AuditRepository(session).add(
                action="subscription.exact_grant",
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=actor_telegram_id,
                details={"source": source, "expires_at": effective_expiry.isoformat()},
            )

        return AccessView(
            status=SubscriptionStatus.ACTIVE,
            expires_at=effective_expiry,
            device_limit=effective_devices,
            traffic_limit_gb=effective_traffic,
            subscription_url=remote.subscription_url,
        )

    @staticmethod
    def _remnawave_username(telegram_id: int) -> str:
        return f"vm_{telegram_id}"

    async def _provision_remote(
        self,
        *,
        remnawave_uuid: str | None,
        username: str,
        telegram_id: int,
        expires_at: datetime,
        traffic_limit_gb: int,
        device_limit: int,
    ) -> RemnawaveUser:
        if remnawave_uuid:
            return await self._remnawave.update_user(
                user_uuid=remnawave_uuid,
                expires_at=expires_at,
                traffic_limit_gb=traffic_limit_gb,
                device_limit=device_limit,
            )
        try:
            return await self._remnawave.create_user(
                username=username,
                telegram_id=telegram_id,
                expires_at=expires_at,
                traffic_limit_gb=traffic_limit_gb,
                device_limit=device_limit,
            )
        except RemnawaveError as create_error:
            existing = await self._remnawave.get_user_by_username(username)
            if existing is None:
                raise create_error
            return await self._remnawave.update_user(
                user_uuid=existing.uuid,
                expires_at=expires_at,
                traffic_limit_gb=traffic_limit_gb,
                device_limit=device_limit,
            )
