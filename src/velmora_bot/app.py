from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from html import escape
from inspect import isawaitable
from uuid import UUID

import structlog
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import ORJSONResponse
from sqlalchemy import text

from velmora_bot import __version__
from velmora_bot.bot.keyboards import subscription_link_keyboard
from velmora_bot.config import Settings, get_settings
from velmora_bot.container import AppContainer
from velmora_bot.db.repositories import PaymentRepository
from velmora_bot.domain import PaymentPurpose, PaymentStatus
from velmora_bot.http_utils import limited_json
from velmora_bot.logging import configure_logging

log = structlog.get_logger()


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or get_settings()
    configure_logging(config.log_level, json_logs=config.environment == "production")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = await AppContainer.create(config)
        app.state.container = container
        try:
            await container.configure_bot_commands()
        except Exception:
            log.exception("bot_commands_setup_failed")
        stop_event = asyncio.Event()
        fulfillment_task = asyncio.create_task(
            _fulfillment_worker(container, stop_event), name="fulfillment-worker"
        )
        maintenance_task = asyncio.create_task(
            _maintenance_worker(container, stop_event), name="maintenance-worker"
        )
        polling_task: asyncio.Task[None] | None = None
        if config.bot_mode == "webhook":
            await container.bot.set_webhook(
                config.telegram_webhook_url,
                secret_token=config.telegram_webhook_secret.get_secret_value(),
                allowed_updates=container.dispatcher.resolve_used_update_types(),
                drop_pending_updates=False,
            )
        else:
            polling_task = asyncio.create_task(
                container.dispatcher.start_polling(
                    container.bot,
                    allowed_updates=container.dispatcher.resolve_used_update_types(),
                ),
                name="telegram-polling",
            )
        try:
            yield
        finally:
            stop_event.set()
            fulfillment_task.cancel()
            maintenance_task.cancel()
            with suppress(asyncio.CancelledError):
                await fulfillment_task
            with suppress(asyncio.CancelledError):
                await maintenance_task
            if polling_task:
                await container.dispatcher.stop_polling()
                polling_task.cancel()
                with suppress(asyncio.CancelledError):
                    await polling_task
            await container.close()

    app = FastAPI(
        title="Velmora Bot API",
        version=__version__,
        default_response_class=ORJSONResponse,
        lifespan=lifespan,
        docs_url=None if config.environment == "production" else "/docs",
        redoc_url=None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def readiness(request: Request) -> ORJSONResponse:
        container: AppContainer = request.app.state.container
        database_ok = redis_ok = False
        try:
            async with container.sessions() as session:
                await session.execute(text("SELECT 1"))
            database_ok = True
        except Exception:
            log.exception("database_readiness_failed")
        if container.redis is not None:
            try:
                redis_result = container.redis.ping()
                redis_ok = (
                    bool(await redis_result) if isawaitable(redis_result) else bool(redis_result)
                )
            except Exception:
                log.exception("redis_readiness_failed")
        remnawave_ok = await container.remnawave.health()
        maintenance = await container.maintenance.view()
        ready = database_ok and (redis_ok or not container.settings.redis_required)
        degraded = (
            container.fsm_storage_backend == "memory" or maintenance.enabled or not remnawave_ok
        )
        code = status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE
        return ORJSONResponse(
            {
                "status": "degraded"
                if ready and degraded
                else ("ready" if ready else "unavailable"),
                "database": database_ok,
                "redis": redis_ok,
                "redis_required": container.settings.redis_required,
                "fsm_storage": container.fsm_storage_backend,
                "degraded": degraded,
                "remnawave": remnawave_ok,
                "maintenance": maintenance.enabled,
            },
            status_code=code,
        )

    @app.post("/webhooks/telegram/{path_secret}")
    async def telegram_webhook(
        path_secret: str,
        request: Request,
        x_telegram_bot_api_secret_token: str = Header(default=""),
    ) -> Response:
        expected = config.telegram_webhook_secret.get_secret_value()
        if path_secret != expected or x_telegram_bot_api_secret_token != expected:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
        container: AppContainer = request.app.state.container
        update = Update.model_validate(
            await limited_json(request, max_bytes=1_000_000),
            context={"bot": container.bot},
        )
        await container.dispatcher.feed_update(container.bot, update)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post("/webhooks/platega")
    async def platega_webhook(
        request: Request,
        x_merchantid: str = Header(default="", alias="X-MerchantId"),
        x_secret: str = Header(default="", alias="X-Secret"),
    ) -> Response:
        container: AppContainer = request.app.state.container
        if container.platega is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        if not container.platega.authenticate_callback(x_merchantid, x_secret):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
        payload = await limited_json(request, max_bytes=128_000)
        transaction_id = str(payload.get("id", "")) if isinstance(payload, dict) else ""
        if not transaction_id:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)
        try:
            payment_id, payment_status = await container.payments.confirm_platega_callback(
                transaction_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
        if payment_status in {PaymentStatus.PAID, PaymentStatus.FULFILLED}:
            await _notify_payment(container, payment_id)
        return Response(status_code=status.HTTP_200_OK)

    return app


async def _fulfillment_worker(container: AppContainer, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            completed = await container.payments.retry_pending_fulfillment()
            if completed:
                log.info("pending_payments_fulfilled", count=completed)
        except Exception:
            log.exception("fulfillment_worker_failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=20)
        except TimeoutError:
            pass


async def _maintenance_worker(container: AppContainer, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            rewards = await container.referrals.retry_pending()
            reminders = await container.notifications.run_once()
            reconciled = await container.payments.reconcile_pending_platega()
            auto_renewed, auto_renew_notices = await container.payments.process_auto_renewals()
            for notice in auto_renew_notices:
                with suppress(Exception):
                    await container.bot.send_message(
                        notice.telegram_id,
                        "<b>Для автопродления не хватает средств</b>\n\n"
                        f"{notice.plan_title}: пополните баланс ещё на "
                        f"<b>{notice.missing_minor / 100:g} ₽</b>.",
                    )
            remnawave_ok = await container.remnawave.health()
            await container.maintenance.observe_remnawave(remnawave_ok)
            if rewards or reminders or reconciled or auto_renewed:
                log.info(
                    "maintenance_completed",
                    referral_rewards=rewards,
                    reminders=reminders,
                    reconciled_payments=reconciled,
                    auto_renewed=auto_renewed,
                )
        except Exception:
            log.exception("maintenance_worker_failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=300)
        except TimeoutError:
            pass


async def _notify_payment(container: AppContainer, payment_id: UUID) -> None:
    async with container.sessions() as session:
        payment = await PaymentRepository(session).by_id(payment_id)
        if payment is None:
            return
        telegram_id = payment.user.telegram_id
        purpose = payment.purpose
        has_cart = payment.plan_id is not None
    if purpose == PaymentPurpose.TOPUP:
        wallet = await container.payments.wallet_view(telegram_id)
        access = await container.subscriptions.view_for_telegram_user(telegram_id)
        with suppress(Exception):
            await container.bot.send_message(
                telegram_id,
                (
                    "<b>Умная покупка обработана</b>\n\n"
                    if has_cart
                    else "<b>Баланс пополнен</b>\n\n"
                )
                + (
                    f"VPN активирован до <b>{access.expires_at:%d.%m.%Y}</b>.\n\n"
                    "<b>Ссылка для подключения</b>\n"
                    f"<code>{escape(access.subscription_url)}</code>\n\n"
                    if has_cart and access and access.is_active
                    else "Средства зачислены на баланс.\n"
                )
                + f"Остаток: <b>{wallet.balance_minor / 100:g} ₽</b>.",
                reply_markup=(
                    subscription_link_keyboard(access.subscription_url)
                    if has_cart and access and access.is_active
                    else None
                ),
            )
        return
    if purpose == PaymentPurpose.GIFT:
        gift = await container.gifts.outcome_for_payment(payment_id)
        if gift:
            with suppress(Exception):
                await container.bot.send_message(
                    telegram_id,
                    f"<b>{container.emoji.html('gift')} Подарок готов</b>\n\n"
                    "Отправь получателю эту ссылку:\n"
                    f"<code>{gift.link}</code>",
                )
        return
    access = await container.subscriptions.view_for_telegram_user(telegram_id)
    if access and access.is_active:
        with suppress(Exception):
            await container.bot.send_message(
                telegram_id,
                f"<b>{container.emoji.html('bolt')} Оплата подтверждена</b>\n\n"
                f"VPN активен до <b>{access.expires_at:%d.%m.%Y}</b>.\n\n"
                "<b>Ссылка для подключения</b>\n"
                f"<code>{escape(access.subscription_url)}</code>\n\n"
                "Коснись ссылки, чтобы скопировать её, или открой /start.",
                reply_markup=subscription_link_keyboard(access.subscription_url),
            )


app = create_app()
