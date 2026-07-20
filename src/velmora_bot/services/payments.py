from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import Payment, PromoRedemption, Subscription, User
from velmora_bot.db.repositories import (
    AuditRepository,
    EntitlementRepository,
    PaymentRepository,
    PlanRepository,
    UserRepository,
    WalletRepository,
)
from velmora_bot.domain import (
    PaymentProvider,
    PaymentPurpose,
    PaymentStatus,
    PromoRedemptionStatus,
    WalletTransactionKind,
    calculate_target_expiry,
    parse_invoice_payload,
    plan_invoice_payload,
    utcnow,
)
from velmora_bot.integrations.platega import PlategaClient
from velmora_bot.services.gifts import GiftService
from velmora_bot.services.promotions import PromotionService
from velmora_bot.services.referrals import ReferralService
from velmora_bot.services.subscriptions import SubscriptionService

log = structlog.get_logger()


class PaymentValidationError(ValueError):
    pass


class InsufficientBalance(PaymentValidationError):
    def __init__(self, *, balance_minor: int, required_minor: int) -> None:
        self.balance_minor = balance_minor
        self.required_minor = required_minor
        self.missing_minor = max(required_minor - balance_minor, 0)
        super().__init__("Недостаточно средств на балансе")


@dataclass(frozen=True, slots=True)
class PaymentOutcome:
    payment_id: UUID
    purpose: PaymentPurpose
    access_ready: bool
    gift_link: str | None = None


@dataclass(frozen=True, slots=True)
class WalletTopupShortcut:
    payment_id: UUID
    status: PaymentStatus
    amount_minor: int
    method_label: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class WalletView:
    balance_minor: int
    auto_renew_enabled: bool
    auto_renew_plan_title: str | None
    marketing_opt_in: bool
    history: tuple[tuple[int, str, datetime], ...]
    recent_topups: tuple[WalletTopupShortcut, ...]


@dataclass(frozen=True, slots=True)
class AutoRenewNotice:
    telegram_id: int
    missing_minor: int
    plan_title: str


@dataclass(frozen=True, slots=True)
class PaymentCheckoutView:
    payment_id: UUID
    status: PaymentStatus
    amount_minor: int
    currency: str
    method_label: str
    checkout_url: str | None
    checkout_expires_at: datetime | None
    created_at: datetime


class PaymentService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        subscriptions: SubscriptionService,
        platega: PlategaClient | None,
        promotions: PromotionService,
        gifts: GiftService,
        referrals: ReferralService,
        reconciliation_enabled: bool,
        reconciliation_interval_minutes: int,
        reconciliation_lookback_days: int,
        wallet_enabled: bool,
        cashback_percent: int,
        auto_renew_enabled: bool,
        auto_renew_window_hours: int,
    ) -> None:
        self._sessions = session_factory
        self._subscriptions = subscriptions
        self._platega = platega
        self._promotions = promotions
        self._gifts = gifts
        self._referrals = referrals
        self._reconciliation_enabled = reconciliation_enabled
        self._reconciliation_interval_minutes = reconciliation_interval_minutes
        self._reconciliation_lookback_days = reconciliation_lookback_days
        self._wallet_enabled = wallet_enabled
        self._cashback_percent = cashback_percent
        self._auto_renew_enabled = auto_renew_enabled
        self._auto_renew_window_hours = auto_renew_window_hours

    async def wallet_view(self, telegram_id: int) -> WalletView:
        async with self._sessions() as session:
            user = await UserRepository(session).by_telegram_id(telegram_id)
            if user is None:
                raise PaymentValidationError("User not found")
            plan = (
                await PlanRepository(session).by_id(user.auto_renew_plan_id)
                if user.auto_renew_plan_id
                else None
            )
            history = await WalletRepository(session).latest(user.id, limit=5)
            topups = list(
                await session.scalars(
                    select(Payment)
                    .where(
                        Payment.user_id == user.id,
                        Payment.purpose == PaymentPurpose.TOPUP,
                        Payment.provider == PaymentProvider.PLATEGA,
                    )
                    .order_by(Payment.created_at.desc())
                    .limit(3)
                )
            )
            return WalletView(
                balance_minor=user.balance_minor,
                auto_renew_enabled=user.auto_renew_enabled,
                auto_renew_plan_title=plan.title if plan else None,
                marketing_opt_in=user.marketing_opt_in,
                history=tuple(
                    (item.amount_minor, item.description, item.created_at) for item in history
                ),
                recent_topups=tuple(
                    WalletTopupShortcut(
                        payment_id=item.id,
                        status=item.status,
                        amount_minor=item.amount_minor,
                        method_label=(
                            label
                            if isinstance(
                                (label := item.raw_provider_data.get("payment_method_label")),
                                str,
                            )
                            else item.provider.value
                        ),
                        created_at=item.created_at,
                    )
                    for item in topups
                ),
            )

    async def set_auto_renew(self, telegram_id: int, *, enabled: bool) -> WalletView:
        if enabled and (not self._wallet_enabled or not self._auto_renew_enabled):
            raise PaymentValidationError("Автопродление сейчас отключено")
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            if user is None:
                raise PaymentValidationError("User not found")
            if enabled and user.auto_renew_plan_id is None:
                latest = await PaymentRepository(session).latest_subscription_for_user(user.id)
                if latest is None or latest.plan_id is None:
                    raise PaymentValidationError("Сначала купите хотя бы одну подписку")
                user.auto_renew_plan_id = latest.plan_id
            user.auto_renew_enabled = enabled
            user.auto_renew_notified_at = None
            await AuditRepository(session).add(
                action="wallet.auto_renew_enabled" if enabled else "wallet.auto_renew_disabled",
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=telegram_id,
            )
        return await self.wallet_view(telegram_id)

    async def adjust_balance(
        self,
        *,
        telegram_id: int,
        amount_minor: int,
        actor_telegram_id: int,
        reason: str = "Корректировка администратора",
    ) -> WalletView:
        if amount_minor == 0:
            raise PaymentValidationError("Сумма не может быть нулевой")
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            if user is None:
                raise PaymentValidationError("User not found")
            if user.balance_minor + amount_minor < 0:
                raise InsufficientBalance(
                    balance_minor=user.balance_minor,
                    required_minor=-amount_minor,
                )
            await WalletRepository(session).add(
                user=user,
                amount_minor=amount_minor,
                kind=WalletTransactionKind.ADMIN,
                idempotency_key=f"admin:{actor_telegram_id}:{telegram_id}:{utcnow().isoformat()}",
                description=reason,
            )
            await AuditRepository(session).add(
                action="wallet.adjusted",
                target_type="user",
                target_id=str(user.id),
                actor_telegram_id=actor_telegram_id,
                details={"amount_minor": amount_minor},
            )
        return await self.wallet_view(telegram_id)

    async def checkout_view(self, telegram_id: int, payment_id: UUID) -> PaymentCheckoutView:
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            if payment is None or payment.user.telegram_id != telegram_id:
                raise PaymentValidationError("Транзакция не найдена")
            raw_label = payment.raw_provider_data.get("payment_method_label")
            method_label = raw_label if isinstance(raw_label, str) else payment.provider.value
            return PaymentCheckoutView(
                payment_id=payment.id,
                status=payment.status,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                method_label=method_label,
                checkout_url=payment.checkout_url,
                checkout_expires_at=payment.checkout_expires_at,
                created_at=payment.created_at,
            )

    async def check_payment(self, telegram_id: int, payment_id: UUID) -> PaymentCheckoutView:
        view = await self.checkout_view(telegram_id, payment_id)
        if view.status in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
            await self._finalize(payment_id)
            return await self.checkout_view(telegram_id, payment_id)
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            if (
                payment is None
                or payment.provider != PaymentProvider.PLATEGA
                or payment.provider_payment_id is None
            ):
                raise PaymentValidationError("Проверка этой транзакции недоступна")
            transaction_id = payment.provider_payment_id
        await self.confirm_platega_callback(transaction_id)
        return await self.checkout_view(telegram_id, payment_id)

    async def cancel_payment(self, telegram_id: int, payment_id: UUID) -> PaymentCheckoutView:
        view = await self.checkout_view(telegram_id, payment_id)
        if view.status == PaymentStatus.CANCELED:
            return view
        if view.status != PaymentStatus.PENDING:
            raise PaymentValidationError("Оплаченную транзакцию отменить нельзя")
        if self._platega is not None:
            checked = await self.check_payment(telegram_id, payment_id)
            if checked.status != PaymentStatus.PENDING:
                if checked.status == PaymentStatus.CANCELED:
                    return checked
                raise PaymentValidationError("Платёж уже получен и не может быть отменён")
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None or payment.user.telegram_id != telegram_id:
                raise PaymentValidationError("Транзакция не найдена")
            if payment.status == PaymentStatus.PENDING:
                payment.status = PaymentStatus.CANCELED
                payment.failure_reason = "canceled_by_user"
                await self._promotions.release_for_payment(session, payment.id)
                await AuditRepository(session).add(
                    action="payment.canceled_by_user",
                    target_type="payment",
                    target_id=str(payment.id),
                    actor_telegram_id=telegram_id,
                )
        return await self.checkout_view(telegram_id, payment_id)

    async def create_stars_payment(
        self,
        *,
        telegram_id: int,
        plan_id: UUID,
        purpose: PaymentPurpose = PaymentPurpose.SUBSCRIPTION,
        promo_code: str | None = None,
    ) -> Payment:
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id)
            plan = await PlanRepository(session).by_id(plan_id)
            if user is None or plan is None or not plan.is_active:
                raise PaymentValidationError("User or plan not found")
            gift = None
            if purpose == PaymentPurpose.GIFT:
                gift = await self._gifts.create_pending(
                    session, purchaser_user_id=user.id, plan_id=plan.id
                )
            payment = await PaymentRepository(session).create(
                user_id=user.id,
                plan_id=plan.id,
                provider=PaymentProvider.TELEGRAM_STARS,
                amount_minor=plan.price_xtr,
                currency="XTR",
                purpose=purpose,
                gift_id=gift.id if gift else None,
            )
            if promo_code and purpose == PaymentPurpose.SUBSCRIPTION:
                quote = await self._promotions.quote_and_reserve(
                    session, user=user, plan=plan, payment=payment, code=promo_code
                )
                payment.amount_minor = quote.effective_xtr
                payment.discount_minor = quote.xtr_discount
            return payment

    async def create_platega_checkout(
        self,
        *,
        telegram_id: int,
        plan_id: UUID,
        purpose: PaymentPurpose = PaymentPurpose.SUBSCRIPTION,
        promo_code: str | None = None,
        payment_method: int | None = None,
        method_label: str = "Карта / СБП",
    ) -> Payment:
        if self._platega is None:
            raise PaymentValidationError("Platega is disabled")
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id)
            plan = await PlanRepository(session).by_id(plan_id)
            if user is None or plan is None or not plan.is_active:
                raise PaymentValidationError("User or plan not found")
            gift = None
            if purpose == PaymentPurpose.GIFT:
                gift = await self._gifts.create_pending(
                    session, purchaser_user_id=user.id, plan_id=plan.id
                )
            payment = await PaymentRepository(session).create(
                user_id=user.id,
                plan_id=plan.id,
                provider=PaymentProvider.PLATEGA,
                amount_minor=plan.price_rub_minor,
                currency="RUB",
                purpose=purpose,
                gift_id=gift.id if gift else None,
            )
            if promo_code and purpose == PaymentPurpose.SUBSCRIPTION:
                quote = await self._promotions.quote_and_reserve(
                    session, user=user, plan=plan, payment=payment, code=promo_code
                )
                payment.amount_minor = quote.effective_rub_minor
                payment.discount_minor = quote.rub_discount_minor
            payment.raw_provider_data = {
                "payment_method": payment_method,
                "payment_method_label": method_label,
            }
            payment_id = payment.id
            username = user.username
            title = plan.title

        try:
            checkout = await self._platega.create_checkout(
                payment_id=payment_id,
                telegram_id=telegram_id,
                telegram_username=username,
                amount_minor=payment.amount_minor,
                currency=payment.currency,
                description=f"Velmora VPN — {title}",
                payment_method=payment_method,
            )
        except Exception as exc:
            async with self._sessions() as session, session.begin():
                failed = await PaymentRepository(session).by_id(payment_id, for_update=True)
                if failed:
                    failed.status = PaymentStatus.FAILED
                    failed.failure_reason = type(exc).__name__
                    await self._promotions.release_for_payment(session, payment_id)
            raise

        async with self._sessions() as session, session.begin():
            saved = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if saved is None:
                raise RuntimeError("Payment disappeared")
            saved.provider_payment_id = checkout.provider_payment_id
            saved.checkout_url = checkout.url
            saved.checkout_expires_at = utcnow() + timedelta(seconds=checkout.expires_in_seconds)
            return saved

    async def create_platega_topup_checkout(
        self,
        *,
        telegram_id: int,
        plan_id: UUID | None,
        amount_minor: int,
        promo_code: str | None = None,
        payment_method: int | None = None,
        method_label: str = "СБП",
    ) -> Payment:
        if not self._wallet_enabled:
            raise PaymentValidationError("Кошелёк сейчас отключён")
        if self._platega is None:
            raise PaymentValidationError("Пополнение баланса недоступно")
        if amount_minor < 100:
            raise PaymentValidationError("Минимальная сумма пополнения — 1 ₽")
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            plan = await PlanRepository(session).by_id(plan_id) if plan_id else None
            if user is None or (plan_id is not None and (plan is None or not plan.is_active)):
                raise PaymentValidationError("User or plan not found")
            payment = await PaymentRepository(session).create(
                user_id=user.id,
                plan_id=plan.id if plan else None,
                provider=PaymentProvider.PLATEGA,
                amount_minor=amount_minor,
                currency="RUB",
                purpose=PaymentPurpose.TOPUP,
            )
            payment.raw_provider_data = {
                "cart_promo_code": promo_code or "",
                "payment_method": payment_method,
                "payment_method_label": method_label,
            }
            if plan:
                user.cart_plan_id = plan.id
            payment_id = payment.id
            username = user.username
            title = plan.title if plan else "баланс"

        try:
            checkout = await self._platega.create_checkout(
                payment_id=payment_id,
                telegram_id=telegram_id,
                telegram_username=username,
                amount_minor=amount_minor,
                currency="RUB",
                description=f"Velmora Wallet → {title}",
                payment_method=payment_method,
            )
        except Exception as exc:
            async with self._sessions() as session, session.begin():
                failed = await PaymentRepository(session).by_id(payment_id, for_update=True)
                if failed:
                    failed.status = PaymentStatus.FAILED
                    failed.failure_reason = type(exc).__name__
            raise

        async with self._sessions() as session, session.begin():
            saved = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if saved is None:
                raise RuntimeError("Payment disappeared")
            saved.provider_payment_id = checkout.provider_payment_id
            saved.checkout_url = checkout.url
            saved.checkout_expires_at = utcnow() + timedelta(seconds=checkout.expires_in_seconds)
            return saved

    async def purchase_with_balance(
        self,
        *,
        telegram_id: int,
        plan_id: UUID,
        promo_code: str | None = None,
        idempotency_key: str | None = None,
    ) -> PaymentOutcome:
        if not self._wallet_enabled:
            raise PaymentValidationError("Кошелёк сейчас отключён")
        key = idempotency_key or f"purchase:{telegram_id}:{plan_id}:{utcnow().isoformat()}"
        async with self._sessions() as session, session.begin():
            user = await UserRepository(session).by_telegram_id(telegram_id, for_update=True)
            plan = await PlanRepository(session).by_id(plan_id)
            if user is None or plan is None or not plan.is_active:
                raise PaymentValidationError("User or plan not found")
            wallet = WalletRepository(session)
            existing = await wallet.by_idempotency(key)
            if existing is not None and existing.payment_id is not None:
                payment_id = existing.payment_id
            else:
                payment = await PaymentRepository(session).create(
                    user_id=user.id,
                    plan_id=plan.id,
                    provider=PaymentProvider.WALLET,
                    amount_minor=plan.price_rub_minor,
                    currency="RUB",
                    purpose=PaymentPurpose.SUBSCRIPTION,
                )
                if promo_code:
                    quote = await self._promotions.quote_and_reserve(
                        session, user=user, plan=plan, payment=payment, code=promo_code
                    )
                    payment.amount_minor = quote.effective_rub_minor
                    payment.discount_minor = quote.rub_discount_minor
                if user.balance_minor < payment.amount_minor:
                    raise InsufficientBalance(
                        balance_minor=user.balance_minor,
                        required_minor=payment.amount_minor,
                    )
                base_expiry = await EntitlementRepository(session).max_reserved_expiry(user.id)
                payment.target_expires_at = calculate_target_expiry(
                    base_expiry, plan.duration_days + payment.bonus_days
                )
                payment.status = PaymentStatus.PAID
                payment.paid_at = utcnow()
                payment.provider_payment_id = f"wallet:{payment.id}"
                payment.raw_provider_data = {"wallet": True}
                await wallet.add(
                    user=user,
                    amount_minor=-payment.amount_minor,
                    kind=WalletTransactionKind.PURCHASE,
                    idempotency_key=key,
                    description=f"Подписка: {plan.title}",
                    payment_id=payment.id,
                )
                await self._promotions.redeem_for_payment(session, payment.id)
                user.cart_plan_id = None
                if user.auto_renew_enabled:
                    user.auto_renew_plan_id = plan.id
                await AuditRepository(session).add(
                    action="wallet.purchase",
                    target_type="payment",
                    target_id=str(payment.id),
                    actor_telegram_id=telegram_id,
                    details={"amount_minor": payment.amount_minor},
                )
                payment_id = payment.id
        fulfilled = await self._subscriptions.fulfill_payment(payment_id)
        if fulfilled:
            await self._referrals.reward_for_payment(payment_id)
        return PaymentOutcome(
            payment_id=payment_id,
            purpose=PaymentPurpose.SUBSCRIPTION,
            access_ready=fulfilled,
        )

    async def validate_stars_precheckout(
        self,
        *,
        payload: str,
        currency: str,
        total_amount: int,
    ) -> bool:
        try:
            payment_id = parse_invoice_payload(payload)
        except (ValueError, TypeError):
            return False
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            promo_valid = True
            if payment and payment.promo_code_id:
                promo_valid = bool(
                    await session.scalar(
                        select(PromoRedemption.id).where(
                            PromoRedemption.payment_id == payment.id,
                            PromoRedemption.status == PromoRedemptionStatus.RESERVED,
                            PromoRedemption.reservation_expires_at > utcnow(),
                        )
                    )
                )
            return bool(
                payment
                and payment.provider == PaymentProvider.TELEGRAM_STARS
                and payment.status == PaymentStatus.PENDING
                and payment.currency == currency
                and payment.amount_minor == total_amount
                and promo_valid
            )

    async def confirm_stars(
        self,
        *,
        payload: str,
        currency: str,
        total_amount: int,
        telegram_payment_charge_id: str,
        provider_payment_charge_id: str,
    ) -> PaymentOutcome:
        payment_id = parse_invoice_payload(payload)
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            if payment is None:
                raise PaymentValidationError("Unknown payment")
            if payment.amount_minor != total_amount or payment.currency != currency:
                raise PaymentValidationError("Stars amount mismatch")
        await self._mark_paid(
            payment_id,
            provider_payment_id=telegram_payment_charge_id,
            raw={"provider_payment_charge_id": provider_payment_charge_id},
        )
        return await self._finalize(payment_id)

    async def confirm_platega_callback(self, transaction_id: str) -> tuple[UUID, PaymentStatus]:
        if self._platega is None:
            raise PaymentValidationError("Platega is disabled")
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_provider_id(
                PaymentProvider.PLATEGA, transaction_id
            )
            if payment is None:
                raise PaymentValidationError("Unknown Platega transaction")
            amount_minor = payment.amount_minor
            currency = payment.currency
            payment_id = payment.id
        verified = await self._platega.verify_transaction(
            transaction_id,
            expected_amount_minor=amount_minor,
            expected_currency=currency,
        )
        if verified.status == "CONFIRMED":
            await self._mark_paid(
                payment_id,
                provider_payment_id=transaction_id,
                raw=verified.raw,
            )
            await self._finalize(payment_id)
            return payment_id, PaymentStatus.PAID
        mapped = {
            "CANCELED": PaymentStatus.CANCELED,
            "CHARGEBACKED": PaymentStatus.CHARGEBACK,
        }.get(verified.status, PaymentStatus.PENDING)
        async with self._sessions() as session, session.begin():
            current = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if current:
                current.provider_checked_at = utcnow()
                current.raw_provider_data = {
                    **current.raw_provider_data,
                    "confirmation": verified.raw,
                }
                if mapped == PaymentStatus.CHARGEBACK:
                    current.status = mapped
                    await self._promotions.release_for_payment(session, payment_id)
                    await AuditRepository(session).add(
                        action="payment.chargeback",
                        target_type="payment",
                        target_id=str(payment_id),
                        details={"provider": current.provider.value},
                    )
                elif mapped == PaymentStatus.CANCELED and current.status not in {
                    PaymentStatus.FULFILLED,
                    PaymentStatus.CHARGEBACK,
                }:
                    current.status = mapped
                    await self._promotions.release_for_payment(session, payment_id)
        return payment_id, mapped

    async def retry_pending_fulfillment(self) -> int:
        async with self._sessions() as session:
            ids = await PaymentRepository(session).pending_fulfillment(limit=50)
        completed = 0
        for payment_id in ids:
            outcome = await self._finalize(payment_id)
            if outcome.access_ready:
                completed += 1
        return completed

    async def reconcile_pending_platega(
        self,
        *,
        limit: int = 20,
        force: bool = False,
        lookback_days: int | None = None,
    ) -> int:
        if not self._reconciliation_enabled or self._platega is None:
            return 0
        now = utcnow()
        checked_before = now - timedelta(minutes=self._reconciliation_interval_minutes)
        created_after = now - timedelta(days=lookback_days or self._reconciliation_lookback_days)
        checked_filter = (
            true()
            if force
            else or_(
                Payment.provider_checked_at.is_(None),
                Payment.provider_checked_at <= checked_before,
            )
        )
        async with self._sessions() as session, session.begin():
            payments = list(
                await session.scalars(
                    select(Payment)
                    .where(
                        Payment.provider == PaymentProvider.PLATEGA,
                        Payment.status.in_([PaymentStatus.PENDING, PaymentStatus.CANCELED]),
                        Payment.provider_payment_id.is_not(None),
                        Payment.created_at >= created_after,
                        checked_filter,
                    )
                    .order_by(Payment.provider_checked_at.asc().nullsfirst())
                    .with_for_update(skip_locked=True)
                    .limit(limit)
                )
            )
            transaction_ids = [
                payment.provider_payment_id
                for payment in payments
                if payment.provider_payment_id is not None
            ]
            for payment in payments:
                payment.provider_checked_at = now
        confirmed = 0
        for transaction_id in transaction_ids:
            try:
                _, status = await self.confirm_platega_callback(transaction_id)
                if status in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
                    confirmed += 1
            except Exception:
                log.exception(
                    "platega_reconciliation_failed",
                    transaction_id=transaction_id,
                )
        return confirmed

    async def process_auto_renewals(
        self, *, limit: int = 50
    ) -> tuple[int, tuple[AutoRenewNotice, ...]]:
        if not self._wallet_enabled or not self._auto_renew_enabled:
            return 0, ()
        now = utcnow()
        async with self._sessions() as session:
            rows = (
                await session.execute(
                    select(
                        User.telegram_id,
                        User.id,
                        User.auto_renew_plan_id,
                        User.auto_renew_notified_at,
                        Subscription.expires_at,
                    )
                    .join(Subscription, Subscription.user_id == User.id)
                    .where(
                        User.auto_renew_enabled.is_(True),
                        User.auto_renew_plan_id.is_not(None),
                        User.is_blocked.is_(False),
                        Subscription.expires_at
                        <= now + timedelta(hours=self._auto_renew_window_hours),
                        Subscription.expires_at >= now - timedelta(days=7),
                    )
                    .order_by(Subscription.expires_at)
                    .limit(limit)
                )
            ).all()
        completed = 0
        notices: list[AutoRenewNotice] = []
        for telegram_id, user_id, plan_id, notified_at, expires_at in rows:
            if plan_id is None:
                continue
            try:
                outcome = await self.purchase_with_balance(
                    telegram_id=int(telegram_id),
                    plan_id=plan_id,
                    idempotency_key=f"autorenew:{user_id}:{expires_at.isoformat()}",
                )
            except InsufficientBalance as exc:
                if notified_at is not None and notified_at > now - timedelta(hours=24):
                    continue
                async with self._sessions() as session, session.begin():
                    user = await UserRepository(session).by_id(user_id, for_update=True)
                    plan = await PlanRepository(session).by_id(plan_id)
                    if user is None or plan is None:
                        continue
                    user.auto_renew_notified_at = now
                    notices.append(
                        AutoRenewNotice(
                            telegram_id=int(telegram_id),
                            missing_minor=exc.missing_minor,
                            plan_title=plan.title,
                        )
                    )
                continue
            except Exception:
                log.exception("wallet_auto_renew_failed", telegram_id=telegram_id)
                continue
            if outcome.access_ready:
                completed += 1
                async with self._sessions() as session, session.begin():
                    user = await UserRepository(session).by_id(user_id, for_update=True)
                    if user:
                        user.auto_renew_notified_at = None
        return completed, tuple(notices)

    async def _mark_paid(
        self,
        payment_id: UUID,
        *,
        provider_payment_id: str,
        raw: dict[str, Any],
    ) -> None:
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None:
                raise PaymentValidationError("Payment not found")
            if payment.status in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
                return
            if payment.status not in {PaymentStatus.PENDING, PaymentStatus.CANCELED}:
                raise PaymentValidationError(f"Payment cannot be confirmed from {payment.status}")

            if payment.purpose == PaymentPurpose.SUBSCRIPTION:
                if payment.plan is None:
                    raise PaymentValidationError("Subscription payment has no plan")
                await session.execute(
                    select(User.id).where(User.id == payment.user_id).with_for_update()
                )
                base_expiry = await EntitlementRepository(session).max_reserved_expiry(
                    payment.user_id
                )
                payment.target_expires_at = calculate_target_expiry(
                    base_expiry, payment.plan.duration_days + payment.bonus_days
                )
            payment.status = PaymentStatus.PAID
            payment.provider_payment_id = provider_payment_id
            payment.raw_provider_data = {
                **payment.raw_provider_data,
                "confirmation": raw,
            }
            payment.paid_at = utcnow()
            payment.provider_checked_at = utcnow()
            await self._promotions.redeem_for_payment(session, payment.id)
            await AuditRepository(session).add(
                action="payment.confirmed",
                target_type="payment",
                target_id=str(payment.id),
                details={"provider": payment.provider.value},
            )

    async def _finalize(self, payment_id: UUID) -> PaymentOutcome:
        async with self._sessions() as session:
            payment = await PaymentRepository(session).by_id(payment_id)
            if payment is None:
                raise PaymentValidationError("Payment not found")
            purpose = payment.purpose
        if purpose == PaymentPurpose.GIFT:
            gift = await self._gifts.activate_for_payment(payment_id)
            return PaymentOutcome(
                payment_id=payment_id,
                purpose=purpose,
                access_ready=True,
                gift_link=gift.link,
            )
        if purpose == PaymentPurpose.TOPUP:
            telegram_id, plan_id, promo_code = await self._credit_topup(payment_id)
            if plan_id is None:
                return PaymentOutcome(
                    payment_id=payment_id,
                    purpose=purpose,
                    access_ready=True,
                )
            try:
                purchase = await self.purchase_with_balance(
                    telegram_id=telegram_id,
                    plan_id=plan_id,
                    promo_code=promo_code,
                    idempotency_key=f"cart:{payment_id}",
                )
            except ValueError:
                log.info("wallet_cart_purchase_deferred", payment_id=str(payment_id))
                return PaymentOutcome(
                    payment_id=payment_id,
                    purpose=purpose,
                    access_ready=False,
                )
            return PaymentOutcome(
                payment_id=payment_id,
                purpose=purpose,
                access_ready=purchase.access_ready,
            )
        fulfilled = await self._subscriptions.fulfill_payment(payment_id)
        if fulfilled:
            await self._referrals.reward_for_payment(payment_id)
            await self._credit_cashback(payment_id)
        return PaymentOutcome(
            payment_id=payment_id,
            purpose=purpose,
            access_ready=fulfilled,
        )

    async def _credit_topup(self, payment_id: UUID) -> tuple[int, UUID | None, str | None]:
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if payment is None or payment.purpose != PaymentPurpose.TOPUP:
                raise PaymentValidationError("Top-up payment not found")
            if payment.status not in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
                raise PaymentValidationError("Top-up is not paid")
            user = await UserRepository(session).by_id(payment.user_id, for_update=True)
            if user is None:
                raise PaymentValidationError("User not found")
            await WalletRepository(session).add(
                user=user,
                amount_minor=payment.amount_minor,
                kind=WalletTransactionKind.TOPUP,
                idempotency_key=f"topup:{payment.id}",
                description=(
                    "Пополнение для умной покупки"
                    if payment.plan_id is not None
                    else "Пополнение баланса"
                ),
                payment_id=payment.id,
            )
            payment.status = PaymentStatus.FULFILLED
            payment.fulfilled_at = payment.fulfilled_at or utcnow()
            raw_promo = payment.raw_provider_data.get("cart_promo_code")
            promo_code = raw_promo if isinstance(raw_promo, str) and raw_promo else None
            return user.telegram_id, payment.plan_id, promo_code

    async def _credit_cashback(self, payment_id: UUID) -> None:
        if not self._wallet_enabled or self._cashback_percent <= 0:
            return
        async with self._sessions() as session, session.begin():
            payment = await PaymentRepository(session).by_id(payment_id, for_update=True)
            if (
                payment is None
                or payment.status != PaymentStatus.FULFILLED
                or payment.provider != PaymentProvider.PLATEGA
                or payment.purpose != PaymentPurpose.SUBSCRIPTION
                or payment.currency != "RUB"
            ):
                return
            amount = payment.amount_minor * self._cashback_percent // 100
            if amount <= 0:
                return
            user = await UserRepository(session).by_id(payment.user_id, for_update=True)
            if user is None:
                return
            await WalletRepository(session).add(
                user=user,
                amount_minor=amount,
                kind=WalletTransactionKind.CASHBACK,
                idempotency_key=f"cashback:{payment.id}",
                description=f"Кэшбэк {self._cashback_percent}%",
                payment_id=payment.id,
            )

    @staticmethod
    def invoice_payload(payment_id: UUID) -> str:
        return plan_invoice_payload(payment_id)
