from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import Payment, Plan, PromoCode, PromoRedemption, User
from velmora_bot.db.repositories import (
    AuditRepository,
    PlanRepository,
    PromoRepository,
    UserRepository,
)
from velmora_bot.domain import PromoRedemptionStatus, utcnow

PROMO_PATTERN = re.compile(r"^[A-Z0-9_-]{3,32}$")


class PromoValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PromoQuote:
    promo_code_id: UUID
    code: str
    original_rub_minor: int
    effective_rub_minor: int
    original_xtr: int
    effective_xtr: int
    bonus_days: int

    @property
    def rub_discount_minor(self) -> int:
        return self.original_rub_minor - self.effective_rub_minor

    @property
    def xtr_discount(self) -> int:
        return self.original_xtr - self.effective_xtr


class PromotionService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        reservation_minutes: int,
    ) -> None:
        self._sessions = session_factory
        self._reservation_minutes = reservation_minutes

    async def preview(self, *, telegram_id: int, plan_id: UUID, code: str) -> PromoQuote:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            plan = await PlanRepository(session).by_id(plan_id)
            if user is None or plan is None or not plan.is_active:
                raise PromoValidationError("Пользователь или тариф не найден")
            return await self._quote(session, user=user, plan=plan, code=code, lock=False)

    async def quote_and_reserve(
        self,
        session: AsyncSession,
        *,
        user: User,
        plan: Plan,
        payment: Payment,
        code: str,
    ) -> PromoQuote:
        quote = await self._quote(session, user=user, plan=plan, code=code, lock=True)
        payment.promo_code_id = quote.promo_code_id
        payment.bonus_days = quote.bonus_days
        redemption = PromoRedemption(
            promo_code_id=quote.promo_code_id,
            user_id=user.id,
            payment_id=payment.id,
            status=PromoRedemptionStatus.RESERVED,
            reservation_expires_at=utcnow() + timedelta(minutes=self._reservation_minutes),
        )
        session.add(redemption)
        return quote

    async def redeem_for_payment(self, session: AsyncSession, payment_id: UUID) -> None:
        now = utcnow()
        stmt = (
            update(PromoRedemption)
            .where(
                PromoRedemption.payment_id == payment_id,
                PromoRedemption.status == PromoRedemptionStatus.RESERVED,
            )
            .values(status=PromoRedemptionStatus.REDEEMED, redeemed_at=now)
        )
        await session.execute(stmt)

    async def release_for_payment(self, session: AsyncSession, payment_id: UUID) -> None:
        stmt = (
            update(PromoRedemption)
            .where(
                PromoRedemption.payment_id == payment_id,
                PromoRedemption.status == PromoRedemptionStatus.RESERVED,
            )
            .values(status=PromoRedemptionStatus.RELEASED)
        )
        await session.execute(stmt)

    async def create(
        self,
        *,
        code: str,
        discount_percent: int,
        bonus_days: int,
        max_uses: int | None,
        actor_telegram_id: int,
        discount_rub_minor: int = 0,
        per_user_limit: int = 1,
        lifetime_days: int | None = None,
    ) -> PromoCode:
        normalized = code.strip().upper()
        if not PROMO_PATTERN.fullmatch(normalized):
            raise PromoValidationError("Код: 3–32 символа A-Z, 0-9, _ или -")
        if not 0 <= discount_percent <= 100:
            raise PromoValidationError("Скидка должна быть от 0 до 100%")
        if bonus_days < 0 or discount_rub_minor < 0:
            raise PromoValidationError("Бонусы не могут быть отрицательными")
        if discount_percent == 0 and discount_rub_minor == 0 and bonus_days == 0:
            raise PromoValidationError("Промокод должен давать скидку или дни")
        expires_at = utcnow() + timedelta(days=lifetime_days) if lifetime_days else None
        async with self._sessions() as session, session.begin():
            if await PromoRepository(session).by_code(normalized):
                raise PromoValidationError("Такой промокод уже существует")
            promo = PromoCode(
                code=normalized,
                discount_percent=discount_percent,
                discount_rub_minor=discount_rub_minor,
                bonus_days=bonus_days,
                max_uses=max_uses,
                per_user_limit=per_user_limit,
                expires_at=expires_at,
            )
            session.add(promo)
            await session.flush()
            await AuditRepository(session).add(
                action="promo.created",
                target_type="promo_code",
                target_id=str(promo.id),
                actor_telegram_id=actor_telegram_id,
                details={"code": normalized},
            )
            return promo

    async def deactivate(self, *, code: str, actor_telegram_id: int) -> bool:
        async with self._sessions() as session, session.begin():
            promo = await PromoRepository(session).by_code(code, for_update=True)
            if promo is None:
                return False
            promo.is_active = False
            await AuditRepository(session).add(
                action="promo.deactivated",
                target_type="promo_code",
                target_id=str(promo.id),
                actor_telegram_id=actor_telegram_id,
                details={"code": promo.code},
            )
            return True

    async def list_codes(self) -> list[PromoCode]:
        async with self._sessions() as session:
            return list(await PromoRepository(session).active())

    async def _quote(
        self,
        session: AsyncSession,
        *,
        user: User,
        plan: Plan,
        code: str,
        lock: bool,
    ) -> PromoQuote:
        normalized = code.strip().upper()
        promo = await PromoRepository(session).by_code(normalized, for_update=lock)
        now = utcnow()
        if promo is None or not promo.is_active:
            raise PromoValidationError("Промокод не найден или выключен")
        if promo.starts_at and promo.starts_at > now:
            raise PromoValidationError("Промокод ещё не начал действовать")
        if promo.expires_at and promo.expires_at <= now:
            raise PromoValidationError("Срок промокода закончился")

        active_redemption = or_(
            PromoRedemption.status == PromoRedemptionStatus.REDEEMED,
            and_(
                PromoRedemption.status == PromoRedemptionStatus.RESERVED,
                PromoRedemption.reservation_expires_at > now,
            ),
        )
        total_uses = await session.scalar(
            select(func.count())
            .select_from(PromoRedemption)
            .where(PromoRedemption.promo_code_id == promo.id, active_redemption)
        )
        if promo.max_uses is not None and int(total_uses or 0) >= promo.max_uses:
            raise PromoValidationError("Лимит активаций промокода исчерпан")
        user_uses = await session.scalar(
            select(func.count())
            .select_from(PromoRedemption)
            .where(
                PromoRedemption.promo_code_id == promo.id,
                PromoRedemption.user_id == user.id,
                active_redemption,
            )
        )
        if int(user_uses or 0) >= promo.per_user_limit:
            raise PromoValidationError("Вы уже использовали этот промокод")

        percent_rub = plan.price_rub_minor * promo.discount_percent // 100
        rub_discount = min(plan.price_rub_minor, percent_rub + promo.discount_rub_minor)
        xtr_discount = plan.price_xtr * promo.discount_percent // 100
        effective_rub = max(100, plan.price_rub_minor - rub_discount)
        effective_xtr = max(1, plan.price_xtr - xtr_discount)
        return PromoQuote(
            promo_code_id=promo.id,
            code=promo.code,
            original_rub_minor=plan.price_rub_minor,
            effective_rub_minor=effective_rub,
            original_xtr=plan.price_xtr,
            effective_xtr=effective_xtr,
            bonus_days=promo.bonus_days,
        )
