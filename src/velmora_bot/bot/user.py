from __future__ import annotations

from decimal import Decimal, InvalidOperation
from html import escape
from re import fullmatch
from typing import TYPE_CHECKING
from uuid import UUID

import structlog
from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from velmora_bot.bot.callbacks import (
    DeviceCallback,
    NavCallback,
    PayCallback,
    PlanCallback,
    PromoCallback,
    WalletCallback,
)
from velmora_bot.bot.keyboards import (
    account_keyboard,
    back_home_keyboard,
    custom_topup_cancel_keyboard,
    device_delete_confirm_keyboard,
    devices_keyboard,
    devices_reset_keyboard,
    home_keyboard,
    payment_keyboard,
    payment_link_keyboard,
    plans_keyboard,
    referral_keyboard,
    topup_amounts_keyboard,
    topup_methods_keyboard,
    transaction_cancel_confirm_keyboard,
    transaction_keyboard,
    wallet_keyboard,
)
from velmora_bot.bot.texts import help_text, home_text, plans_text
from velmora_bot.db.repositories import PlanRepository
from velmora_bot.domain import PaymentPurpose, PaymentStatus, utcnow
from velmora_bot.services.gifts import GiftValidationError
from velmora_bot.services.payments import (
    InsufficientBalance,
    PaymentCheckoutView,
    PaymentValidationError,
)
from velmora_bot.services.promotions import PromoValidationError

if TYPE_CHECKING:
    from velmora_bot.container import AppContainer

log = structlog.get_logger()
router = Router(name="user")


class CheckoutState(StatesGroup):
    promo = State()


class WalletTopupState(StatesGroup):
    custom_amount = State()


def format_bytes(value: int) -> str:
    if value < 1024**2:
        return f"{value / 1024:.1f} КБ"
    if value < 1024**3:
        return f"{value / 1024**2:.1f} МБ"
    return f"{value / 1024**3:.2f} ГБ"


def parse_start_payload(payload: str | None) -> tuple[str | None, str | None]:
    if not payload:
        return None, None
    if payload.startswith("ref_"):
        return payload.removeprefix("ref_").upper(), None
    if payload.startswith("gift_"):
        return None, payload.removeprefix("gift_")
    return None, None


async def render_home(message: Message, container: AppContainer, *, edit: bool = False) -> None:
    actor = message.chat
    user = await container.users.register(
        telegram_id=actor.id,
        username=actor.username,
        full_name=actor.full_name,
    )
    access = await container.subscriptions.view_for_telegram_user(actor.id)
    text = home_text(first_name=actor.first_name or "друг", access=access, emoji=container.emoji)
    keyboard = home_keyboard(
        access=access,
        trial_available=container.settings.trial_enabled and not user.trial_used and access is None,
        referral_enabled=container.settings.referral_enabled,
        wallet_enabled=container.settings.wallet_enabled,
        emoji=container.emoji,
    )
    if edit:
        await safe_edit(message, text, reply_markup=keyboard)
    else:
        await message.answer(text, reply_markup=keyboard, parse_mode=ParseMode.HTML)


async def render_devices(message: Message, container: AppContainer, *, telegram_id: int) -> None:
    dashboard = await container.subscriptions.dashboard_for_telegram_user(telegram_id)
    if dashboard is None:
        await safe_edit(message, "Подписка не найдена.", reply_markup=back_home_keyboard())
        return
    lines = [f"<b>{container.emoji.html('shield')} Мои устройства</b>", ""]
    if not dashboard.live_data_available:
        lines.append("Live-список Remnawave временно недоступен. Попробуйте обновить позже.")
    elif not dashboard.devices:
        lines.append("Привязанных устройств пока нет.")
    else:
        lines.append(
            "Нажмите на конкретное устройство, чтобы удалить только его. "
            "Остальные продолжат работать."
        )
        for index, device in enumerate(dashboard.devices, start=1):
            created = f" · с {device.created_at:%d.%m.%Y}" if device.created_at else ""
            lines.append(f"\n<b>{index}.</b> {escape(device.label)}{created}")
    await safe_edit(
        message,
        "\n".join(lines),
        reply_markup=devices_keyboard(dashboard.devices if dashboard.live_data_available else ()),
    )


def payment_status_label(status: PaymentStatus, *, expired: bool = False) -> str:
    if status == PaymentStatus.PENDING and expired:
        return "🔴 срок счёта истёк"
    return {
        PaymentStatus.PENDING: "🟡 ожидает оплаты",
        PaymentStatus.PAID: "🟢 оплата получена",
        PaymentStatus.FULFILLED: "🟢 зачислено",
        PaymentStatus.FAILED: "🔴 ошибка",
        PaymentStatus.CANCELED: "⚪️ отменена",
        PaymentStatus.CHARGEBACK: "🔴 возврат",
    }[status]


async def render_transaction(
    message: Message,
    container: AppContainer,
    view: PaymentCheckoutView,
    *,
    notice: str | None = None,
) -> None:
    wallet = await container.payments.wallet_view(message.chat.id)
    expired = bool(view.checkout_expires_at and view.checkout_expires_at <= utcnow())
    amount = (
        f"{view.amount_minor / 100:g} ₽"
        if view.currency == "RUB"
        else f"{view.amount_minor} {escape(view.currency)}"
    )
    lines = [
        f"<b>{container.emoji.html('card')} Транзакция Velmora</b>",
        "",
        f"ID: <code>{view.payment_id}</code>",
        f"Сумма: <b>{amount}</b>",
        f"Способ: <b>{escape(view.method_label)}</b>",
        f"Статус: <b>{payment_status_label(view.status, expired=expired)}</b>",
        f"Создана: <b>{view.created_at:%d.%m.%Y %H:%M}</b>",
    ]
    if view.checkout_expires_at:
        lines.append(f"Счёт действует до: <b>{view.checkout_expires_at:%H:%M}</b>")
    lines.extend(["", f"Баланс сейчас: <b>{wallet.balance_minor / 100:g} ₽</b>"])
    if notice:
        lines.extend(["", escape(notice)])
    elif view.status == PaymentStatus.PENDING:
        lines.extend(
            [
                "",
                "После оплаты вернитесь сюда и нажмите «Проверить оплату». "
                "Callback также зачислит средства автоматически.",
            ]
        )
    await safe_edit(
        message,
        "\n".join(lines),
        reply_markup=transaction_keyboard(
            payment_id=str(view.payment_id),
            checkout_url=view.checkout_url,
            pending=view.status == PaymentStatus.PENDING,
            payable=view.status == PaymentStatus.PENDING and not expired,
        ),
    )


def parse_topup_amount(text: str) -> int:
    normalized = text.strip().replace(" ", "").replace(",", ".")
    if fullmatch(r"\d+(?:\.\d+)?", normalized) is None:
        raise ValueError("Введите сумму числом, например 500 или 750,50")
    if "." in normalized and len(normalized.rsplit(".", 1)[1]) > 2:
        raise ValueError("Используйте не больше двух знаков после запятой")
    try:
        amount = Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError("Введите сумму числом, например 500") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Сумма должна быть положительной")
    minor = amount * 100
    if minor != minor.to_integral_value():
        raise ValueError("Используйте не больше двух знаков после запятой")
    return int(minor)


@router.message(CommandStart())
async def start(
    message: Message,
    command: CommandObject,
    container: AppContainer,
) -> None:
    actor = message.from_user
    if actor is None:
        return
    referral_code, gift_token = parse_start_payload(command.args)
    await container.users.register(
        telegram_id=actor.id,
        username=actor.username,
        full_name=actor.full_name,
        referral_code=referral_code,
    )
    if gift_token:
        try:
            access = await container.gifts.redeem(token=gift_token, recipient_telegram_id=actor.id)
        except GiftValidationError as exc:
            await message.answer(escape(str(exc)))
        except Exception:
            log.exception("gift_redemption_failed", telegram_id=actor.id)
            await message.answer("Подарок найден, но активация временно не удалась.")
        else:
            await message.answer(
                f"<b>{container.emoji.html('gift')} Подарок активирован</b>\n\n"
                f"VPN доступен до <b>{access.expires_at:%d.%m.%Y}</b>.\n\n"
                "<b>Ссылка для подключения</b>\n"
                f"<code>{escape(access.subscription_url)}</code>\n\n"
                "Коснись ссылки, чтобы скопировать её.",
                reply_markup=home_keyboard(
                    access=access,
                    trial_available=False,
                    referral_enabled=container.settings.referral_enabled,
                    wallet_enabled=container.settings.wallet_enabled,
                    emoji=container.emoji,
                ),
            )
            return
    await render_home(message, container)


@router.message(Command("help"))
async def help_command(message: Message, container: AppContainer) -> None:
    await message.answer(
        help_text(container.settings.support_username, container.emoji),
        reply_markup=back_home_keyboard(),
    )


@router.message(Command("paysupport"))
async def payment_support_command(message: Message, container: AppContainer) -> None:
    await message.answer(
        f"<b>{container.emoji.html('card')} Помощь с оплатой</b>\n\n"
        "Пришли дату, сумму и способ оплаты. Не отправляй номер карты, CVV или коды из SMS.\n\n"
        f"Поддержка: @{escape(container.settings.support_username)}"
    )


@router.message(Command("privacy"))
async def privacy_command(message: Message, container: AppContainer) -> None:
    await message.answer(
        "<b>Конфиденциальность</b>\n\n"
        "Бот хранит Telegram ID, имя/username, состояние подписки и технические данные "
        "платежа, баланс и историю начислений. Для раздела «Мой VPN» бот запрашивает "
        "в Remnawave объём трафика и список устройств. Данные банковской карты бот "
        "не получает и не хранит. Ссылки VPN хранятся в зашифрованном виде.\n\n"
        f"По вопросам данных: @{escape(container.settings.support_username)}"
    )


@router.message(Command("terms"))
async def terms_command(message: Message, container: AppContainer) -> None:
    await message.answer(
        "<b>Условия сервиса</b>\n\n"
        "Оплата предоставляет цифровой доступ на срок выбранного тарифа. Пользователь "
        "отвечает за соблюдение законов своей страны и не должен передавать персональную "
        "ссылку посторонним. Вопросы доступности и возвратов рассматриваются поддержкой.\n\n"
        f"Контакт: @{escape(container.settings.support_username)}"
    )


@router.message(Command("gift"))
async def gift_command(message: Message, container: AppContainer) -> None:
    if message.from_user:
        await container.users.register(
            telegram_id=message.from_user.id,
            username=message.from_user.username,
            full_name=message.from_user.full_name,
        )
    async with container.sessions() as session:
        plans = list(await PlanRepository(session).active())
    if not plans:
        await message.answer("Тарифы временно недоступны.")
        return
    await message.answer(
        f"<b>{container.emoji.html('gift')} Подарить Velmora</b>\n\n"
        "Выбери срок — после оплаты появится персональная ссылка для получателя.",
        reply_markup=plans_keyboard(plans, container.emoji, purpose="gift"),
    )


@router.message(Command("bonus"))
async def bonus_command(message: Message, container: AppContainer) -> None:
    if not message.from_user:
        return
    user = await container.users.register(
        telegram_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )
    if not container.settings.referral_enabled or user.referral_code is None:
        await message.answer("Реферальная программа сейчас отключена.")
        return
    stats = await container.referrals.stats(message.from_user.id)
    await message.answer(
        f"<b>{container.emoji.html('gift')} Бонусы Velmora</b>\n\n"
        f"Приглашено: <b>{stats.invited}</b> · Наград: <b>{stats.rewarded}</b>\n"
        f"За первую оплату друга: <b>+{stats.reward_days} дней</b>.\n\n"
        f"<code>{escape(stats.link)}</code>",
        reply_markup=referral_keyboard(stats.link),
    )


@router.callback_query(NavCallback.filter(F.page == "home"))
async def navigate_home(callback: CallbackQuery, container: AppContainer) -> None:
    if isinstance(callback.message, Message):
        await render_home(callback.message, container, edit=True)
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "plans"))
async def show_plans(callback: CallbackQuery, container: AppContainer) -> None:
    async with container.sessions() as session:
        plans = list(await PlanRepository(session).active())
    if not plans:
        await callback.answer("Тарифы временно недоступны", show_alert=True)
        return
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            plans_text(plans, container.emoji),
            reply_markup=plans_keyboard(plans, container.emoji),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "account"))
async def show_account(callback: CallbackQuery, container: AppContainer) -> None:
    dashboard = await container.subscriptions.dashboard_for_telegram_user(callback.from_user.id)
    if dashboard is None:
        await callback.answer("Подписка не найдена", show_alert=True)
        return
    wallet = await container.payments.wallet_view(callback.from_user.id)
    access = dashboard.access
    traffic_limit = "безлимит" if access.traffic_limit_gb == 0 else f"{access.traffic_limit_gb} ГБ"
    lines = [
        f"<b>{container.emoji.html('shield')} Мой Velmora</b>",
        "",
        f"Активна до: <b>{access.expires_at:%d.%m.%Y}</b>",
        f"Устройства: <b>{len(dashboard.devices)} / {access.device_limit}</b>",
        f"Трафик: <b>{format_bytes(dashboard.used_traffic_bytes)} / {traffic_limit}</b>",
        f"Баланс: <b>{wallet.balance_minor / 100:g} ₽</b>",
        f"Автопродление: <b>{'включено' if wallet.auto_renew_enabled else 'выключено'}</b>",
    ]
    if dashboard.online_at:
        lines.append(f"Последняя активность: <b>{dashboard.online_at:%d.%m %H:%M}</b>")
    if dashboard.devices:
        lines.extend(["", "<b>Подключённые устройства</b>"])
        lines.extend(f"• {escape(item.label)}" for item in dashboard.devices[:5])
    lines.extend(
        [
            "",
            "<b>Ссылка для подключения</b>",
            f"<code>{escape(access.subscription_url)}</code>",
            "Коснись ссылки, чтобы скопировать её.",
        ]
    )
    if not dashboard.live_data_available:
        lines.extend(["", "🟡 Live-статистика панели временно недоступна."])
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            "\n".join(lines),
            reply_markup=account_keyboard(
                access.subscription_url,
                auto_renew_enabled=wallet.auto_renew_enabled,
                marketing_opt_in=wallet.marketing_opt_in,
                device_management_enabled=container.settings.device_management_enabled,
                device_count=len(dashboard.devices),
            ),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "wallet"))
async def show_wallet(callback: CallbackQuery, container: AppContainer) -> None:
    wallet = await container.payments.wallet_view(callback.from_user.id)
    lines = [
        f"<b>{container.emoji.html('card')} Баланс Velmora</b>",
        "",
        f"Доступно: <b>{wallet.balance_minor / 100:g} ₽</b>",
        f"Кэшбэк: <b>{container.settings.wallet_cashback_percent}%</b> с оплат картой/СБП",
        f"Автопродление: <b>{'ON' if wallet.auto_renew_enabled else 'OFF'}</b>",
        f"Новости и акции: <b>{'ON' if wallet.marketing_opt_in else 'OFF'}</b>",
    ]
    if wallet.auto_renew_plan_title:
        lines.append(f"Тариф автопродления: <b>{escape(wallet.auto_renew_plan_title)}</b>")
    if wallet.history:
        lines.extend(["", "<b>Последние операции</b>"])
        for amount, description, created_at in wallet.history:
            sign = "+" if amount > 0 else ""
            lines.append(
                f"<code>{created_at:%d.%m}</code> · {sign}{amount / 100:g} ₽ · "
                f"{escape(description)}"
            )
    if wallet.recent_topups:
        lines.extend(
            [
                "",
                "<b>Последние счета</b>",
                "Откройте нужную транзакцию кнопкой ниже, чтобы проверить её статус.",
            ]
        )
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            "\n".join(lines),
            reply_markup=wallet_keyboard(
                settings=container.settings,
                auto_renew_enabled=wallet.auto_renew_enabled,
                recent_topups=wallet.recent_topups,
                emoji=container.emoji,
            ),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "topup"))
async def show_topup_amounts(
    callback: CallbackQuery,
    container: AppContainer,
    state: FSMContext,
) -> None:
    if not container.settings.wallet_enabled or not container.settings.platega_enabled:
        await callback.answer("Пополнение сейчас недоступно", show_alert=True)
        return
    await state.clear()
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            f"<b>{container.emoji.html('card')} Пополнение баланса</b>\n\n"
            "<b>Шаг 1 из 3 · Выберите сумму</b>\n\n"
            f"Минимум: <b>{container.settings.wallet_min_topup_rub} ₽</b> · "
            f"максимум: <b>{container.settings.wallet_max_topup_rub:g} ₽</b>.\n"
            "Можно выбрать готовый вариант или ввести свою сумму.",
            reply_markup=topup_amounts_keyboard(container.settings),
        )
    await callback.answer()


@router.message(WalletTopupState.custom_amount)
async def custom_topup_amount(
    message: Message,
    container: AppContainer,
    state: FSMContext,
) -> None:
    if not message.text or not message.from_user:
        return
    try:
        amount_minor = parse_topup_amount(message.text)
    except ValueError as exc:
        await message.answer(escape(str(exc)), reply_markup=custom_topup_cancel_keyboard())
        return
    minimum = container.settings.wallet_min_topup_rub * 100
    maximum = container.settings.wallet_max_topup_rub * 100
    if not minimum <= amount_minor <= maximum:
        await message.answer(
            f"Введите сумму от {minimum / 100:g} до {maximum / 100:g} ₽.",
            reply_markup=custom_topup_cancel_keyboard(),
        )
        return
    await state.clear()
    await message.answer(
        f"<b>{container.emoji.html('card')} Пополнение баланса</b>\n\n"
        "<b>Шаг 2 из 3 · Способ оплаты</b>\n\n"
        f"Сумма: <b>{amount_minor / 100:g} ₽</b>\n"
        "Выберите удобный способ:",
        reply_markup=topup_methods_keyboard(
            amount_minor,
            settings=container.settings,
            emoji=container.emoji,
        ),
    )


@router.callback_query(WalletCallback.filter())
async def wallet_action(
    callback: CallbackQuery,
    callback_data: WalletCallback,
    container: AppContainer,
    state: FSMContext,
) -> None:
    action = callback_data.action
    if action == "custom":
        await state.set_state(WalletTopupState.custom_amount)
        if isinstance(callback.message, Message):
            await safe_edit(
                callback.message,
                f"<b>{container.emoji.html('card')} Своя сумма</b>\n\n"
                f"Отправьте сумму одним сообщением — от "
                f"<b>{container.settings.wallet_min_topup_rub} ₽</b> до "
                f"<b>{container.settings.wallet_max_topup_rub:g} ₽</b>.\n\n"
                "Например: <code>750</code>",
                reply_markup=custom_topup_cancel_keyboard(),
            )
        await callback.answer()
        return

    if action == "amount":
        try:
            amount_minor = int(callback_data.value)
        except ValueError:
            await callback.answer("Некорректная сумма", show_alert=True)
            return
        minimum = container.settings.wallet_min_topup_rub * 100
        maximum = container.settings.wallet_max_topup_rub * 100
        if not minimum <= amount_minor <= maximum:
            await callback.answer("Сумма вне разрешённого диапазона", show_alert=True)
            return
        if isinstance(callback.message, Message):
            await safe_edit(
                callback.message,
                f"<b>{container.emoji.html('card')} Пополнение баланса</b>\n\n"
                "<b>Шаг 2 из 3 · Способ оплаты</b>\n\n"
                f"Сумма: <b>{amount_minor / 100:g} ₽</b>\n"
                "Выберите удобный способ:",
                reply_markup=topup_methods_keyboard(
                    amount_minor,
                    settings=container.settings,
                    emoji=container.emoji,
                ),
            )
        await callback.answer()
        return

    methods = {
        "pay_sbp": (
            container.settings.platega_sbp_enabled,
            container.settings.platega_sbp_method,
            "СБП",
        ),
        "pay_card": (
            container.settings.platega_card_enabled,
            container.settings.platega_card_method,
            "Банковская карта",
        ),
        "pay_crypto": (
            container.settings.platega_crypto_enabled,
            container.settings.platega_crypto_method,
            "Криптовалюта",
        ),
    }
    if action in methods:
        enabled, method_id, method_label = methods[action]
        if not enabled or not container.settings.platega_enabled:
            await callback.answer("Этот способ оплаты отключён", show_alert=True)
            return
        try:
            amount_minor = int(callback_data.value)
        except ValueError:
            await callback.answer("Некорректная сумма", show_alert=True)
            return
        minimum = container.settings.wallet_min_topup_rub * 100
        maximum = container.settings.wallet_max_topup_rub * 100
        if not minimum <= amount_minor <= maximum:
            await callback.answer("Сумма вне разрешённого диапазона", show_alert=True)
            return
        state_data = await state.get_data()
        cart_plan_id: UUID | None = None
        raw_cart_plan_id = state_data.get("smart_topup_plan_id")
        if isinstance(raw_cart_plan_id, str):
            try:
                cart_plan_id = UUID(raw_cart_plan_id)
            except ValueError:
                cart_plan_id = None
        raw_cart_promo = state_data.get("smart_topup_promo_code")
        cart_promo = raw_cart_promo if isinstance(raw_cart_promo, str) and raw_cart_promo else None
        raw_cart_title = state_data.get("smart_topup_title")
        cart_title = raw_cart_title if isinstance(raw_cart_title, str) else None
        await callback.answer("Создаю защищённый счёт…")
        try:
            payment = await container.payments.create_platega_topup_checkout(
                telegram_id=callback.from_user.id,
                plan_id=cart_plan_id,
                amount_minor=amount_minor,
                promo_code=cart_promo,
                payment_method=method_id,
                method_label=method_label,
            )
            view = await container.payments.checkout_view(callback.from_user.id, payment.id)
        except Exception:
            log.exception("wallet_topup_creation_failed", telegram_id=callback.from_user.id)
            if isinstance(callback.message, Message):
                await safe_edit(
                    callback.message,
                    "Не удалось создать счёт этим способом. Попробуйте другой вариант.",
                    reply_markup=topup_methods_keyboard(
                        amount_minor,
                        settings=container.settings,
                        emoji=container.emoji,
                    ),
                )
            return
        await state.clear()
        if isinstance(callback.message, Message):
            await render_transaction(
                callback.message,
                container,
                view,
                notice=(
                    f"После оплаты тариф «{cart_title}» активируется автоматически."
                    if cart_plan_id is not None and cart_title
                    else None
                ),
            )
        return

    try:
        payment_id = UUID(callback_data.value)
    except ValueError:
        await callback.answer("Транзакция не найдена", show_alert=True)
        return
    try:
        if action == "show":
            view = await container.payments.checkout_view(callback.from_user.id, payment_id)
        elif action == "check":
            view = await container.payments.check_payment(callback.from_user.id, payment_id)
        elif action == "cancel_confirm":
            view = await container.payments.checkout_view(callback.from_user.id, payment_id)
            if view.status != PaymentStatus.PENDING:
                await callback.answer("Транзакция уже завершена", show_alert=True)
                return
            if isinstance(callback.message, Message):
                await safe_edit(
                    callback.message,
                    "<b>Отменить транзакцию?</b>\n\n"
                    f"Сумма: <b>{view.amount_minor / 100:g} ₽</b>\n"
                    f"ID: <code>{view.payment_id}</code>\n\n"
                    "Ссылка оплаты будет скрыта. Если деньги уже отправлены, сначала нажмите "
                    "«Вернуться к оплате» и проверьте платёж.",
                    reply_markup=transaction_cancel_confirm_keyboard(str(view.payment_id)),
                )
            await callback.answer()
            return
        elif action == "cancel":
            view = await container.payments.cancel_payment(callback.from_user.id, payment_id)
        else:
            await callback.answer("Неизвестное действие", show_alert=True)
            return
    except PaymentValidationError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    except Exception:
        log.exception("wallet_transaction_action_failed", action=action)
        await callback.answer("Не удалось обновить транзакцию", show_alert=True)
        return

    notice = None
    if action == "check" and view.status == PaymentStatus.PENDING:
        notice = "Платёж пока не найден. Если вы только что оплатили, подождите несколько секунд."
    elif view.status == PaymentStatus.FULFILLED:
        notice = "Готово — средства зачислены на баланс."
    elif view.status == PaymentStatus.CANCELED:
        notice = "Транзакция отменена. Средства с баланса не списывались."
    if isinstance(callback.message, Message):
        await render_transaction(callback.message, container, view, notice=notice)
    await callback.answer(
        "Баланс пополнен" if view.status == PaymentStatus.FULFILLED else "Обновлено"
    )


@router.callback_query(NavCallback.filter(F.page == "autorenew_toggle"))
async def toggle_auto_renew(callback: CallbackQuery, container: AppContainer) -> None:
    current = await container.payments.wallet_view(callback.from_user.id)
    try:
        await container.payments.set_auto_renew(
            callback.from_user.id,
            enabled=not current.auto_renew_enabled,
        )
    except PaymentValidationError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer("Настройка сохранена")
    if isinstance(callback.message, Message):
        dashboard = await container.subscriptions.dashboard_for_telegram_user(callback.from_user.id)
        if dashboard:
            wallet = await container.payments.wallet_view(callback.from_user.id)
            await safe_edit(
                callback.message,
                "<b>Автопродление обновлено</b>\n\n"
                f"Статус: <b>{'включено' if wallet.auto_renew_enabled else 'выключено'}</b>\n"
                f"Баланс: <b>{wallet.balance_minor / 100:g} ₽</b>",
                reply_markup=account_keyboard(
                    dashboard.access.subscription_url,
                    auto_renew_enabled=wallet.auto_renew_enabled,
                    marketing_opt_in=wallet.marketing_opt_in,
                    device_management_enabled=container.settings.device_management_enabled,
                    device_count=len(dashboard.devices),
                ),
            )


@router.callback_query(NavCallback.filter(F.page == "marketing_toggle"))
async def toggle_marketing(callback: CallbackQuery, container: AppContainer) -> None:
    enabled = await container.users.toggle_marketing(callback.from_user.id)
    await callback.answer("Новости включены" if enabled else "Новости выключены")
    if isinstance(callback.message, Message):
        dashboard = await container.subscriptions.dashboard_for_telegram_user(callback.from_user.id)
        wallet = await container.payments.wallet_view(callback.from_user.id)
        if dashboard:
            await safe_edit(
                callback.message,
                "<b>Настройка уведомлений сохранена</b>\n\n"
                f"Новости и акции: <b>{'включены' if enabled else 'выключены'}</b>.\n"
                "Сервисные сообщения об оплатах и окончании подписки останутся включены.",
                reply_markup=account_keyboard(
                    dashboard.access.subscription_url,
                    auto_renew_enabled=wallet.auto_renew_enabled,
                    marketing_opt_in=wallet.marketing_opt_in,
                    device_management_enabled=container.settings.device_management_enabled,
                    device_count=len(dashboard.devices),
                ),
            )


@router.callback_query(NavCallback.filter(F.page == "devices"))
async def show_devices(callback: CallbackQuery, container: AppContainer) -> None:
    if not container.settings.device_management_enabled:
        await callback.answer("Управление устройствами отключено", show_alert=True)
        return
    if isinstance(callback.message, Message):
        await render_devices(callback.message, container, telegram_id=callback.from_user.id)
    await callback.answer()


@router.callback_query(DeviceCallback.filter())
async def manage_device(
    callback: CallbackQuery,
    callback_data: DeviceCallback,
    container: AppContainer,
) -> None:
    if not container.settings.device_management_enabled:
        await callback.answer("Управление устройствами отключено", show_alert=True)
        return
    dashboard = await container.subscriptions.dashboard_for_telegram_user(callback.from_user.id)
    if dashboard is None or not dashboard.live_data_available:
        await callback.answer("Список устройств временно недоступен", show_alert=True)
        return
    device = next(
        (item for item in dashboard.devices if item.key == callback_data.device_key),
        None,
    )
    if device is None:
        await callback.answer("Устройство уже удалено или список изменился", show_alert=True)
        return
    if callback_data.action == "confirm":
        if isinstance(callback.message, Message):
            await safe_edit(
                callback.message,
                "<b>Удалить это устройство?</b>\n\n"
                f"{escape(device.label)}\n\n"
                "Только выбранное устройство потеряет доступ. Остальные подключения сохранятся.",
                reply_markup=device_delete_confirm_keyboard(device.key),
            )
        await callback.answer()
        return
    if callback_data.action != "delete":
        await callback.answer("Неизвестное действие", show_alert=True)
        return
    try:
        label = await container.subscriptions.delete_device(callback.from_user.id, device.key)
    except Exception:
        log.exception("device_delete_failed", telegram_id=callback.from_user.id)
        await callback.answer("Не удалось удалить устройство", show_alert=True)
        return
    await callback.answer(f"Удалено: {label}", show_alert=True)
    if isinstance(callback.message, Message):
        await render_devices(callback.message, container, telegram_id=callback.from_user.id)


@router.callback_query(NavCallback.filter(F.page == "devices_reset_confirm"))
async def confirm_device_reset(callback: CallbackQuery, container: AppContainer) -> None:
    if not container.settings.device_management_enabled:
        await callback.answer("Управление устройствами отключено", show_alert=True)
        return
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            "<b>Сбросить устройства?</b>\n\n"
            "Текущие привязки будут удалены. После этого заново открой VPN-приложение.",
            reply_markup=devices_reset_keyboard(),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "devices_reset"))
async def reset_devices(callback: CallbackQuery, container: AppContainer) -> None:
    if not container.settings.device_management_enabled:
        await callback.answer("Управление устройствами отключено", show_alert=True)
        return
    try:
        count = await container.subscriptions.reset_devices(callback.from_user.id)
    except Exception:
        log.exception("device_reset_failed", telegram_id=callback.from_user.id)
        await callback.answer("Не удалось сбросить устройства", show_alert=True)
        return
    await callback.answer(f"Сброшено устройств: {count}", show_alert=True)
    if isinstance(callback.message, Message):
        await render_devices(callback.message, container, telegram_id=callback.from_user.id)


@router.callback_query(NavCallback.filter(F.page == "gifts"))
async def show_gift_plans(callback: CallbackQuery, container: AppContainer) -> None:
    async with container.sessions() as session:
        plans = list(await PlanRepository(session).active())
    if not plans:
        await callback.answer("Тарифы временно недоступны", show_alert=True)
        return
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            f"<b>{container.emoji.html('gift')} Подарить Velmora</b>\n\n"
            "После оплаты ты получишь персональную ссылку. Отправь её другу — "
            "он активирует VPN одним нажатием.",
            reply_markup=plans_keyboard(plans, container.emoji, purpose="gift"),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "referral"))
async def show_referral(callback: CallbackQuery, container: AppContainer) -> None:
    if not container.settings.referral_enabled:
        await callback.answer("Реферальная программа сейчас отключена", show_alert=True)
        return
    try:
        stats = await container.referrals.stats(callback.from_user.id)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            f"<b>{container.emoji.html('gift')} Бонусы Velmora</b>\n\n"
            f"Приглашено: <b>{stats.invited}</b>\n"
            f"Наград получено: <b>{stats.rewarded}</b>\n\n"
            f"За первую оплату друга ты получишь <b>{stats.reward_days} дней</b>.\n\n"
            f"Твоя ссылка:\n<code>{escape(stats.link)}</code>",
            reply_markup=referral_keyboard(stats.link),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "help"))
async def show_help(callback: CallbackQuery, container: AppContainer) -> None:
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            help_text(container.settings.support_username, container.emoji),
            reply_markup=back_home_keyboard(),
        )
    await callback.answer()


@router.callback_query(NavCallback.filter(F.page == "trial"))
async def activate_trial(callback: CallbackQuery, container: AppContainer) -> None:
    if not container.settings.trial_enabled:
        await callback.answer("Пробный период сейчас отключён", show_alert=True)
        return
    try:
        await container.subscriptions.grant_access(
            telegram_id=callback.from_user.id,
            days=container.settings.trial_days,
            device_limit=container.settings.trial_devices,
            traffic_limit_gb=container.settings.trial_traffic_gb,
            actor_telegram_id=callback.from_user.id,
            mark_trial_used=True,
        )
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    except Exception:
        log.exception("trial_activation_failed", telegram_id=callback.from_user.id)
        await callback.answer(
            "Не удалось выдать доступ. Поддержка уже может это проверить.", show_alert=True
        )
        return
    if isinstance(callback.message, Message):
        await render_home(callback.message, container, edit=True)
    await callback.answer("Пробный доступ активирован")


@router.callback_query(PlanCallback.filter())
async def choose_plan(
    callback: CallbackQuery,
    callback_data: PlanCallback,
    container: AppContainer,
    state: FSMContext,
) -> None:
    try:
        plan_id = UUID(callback_data.plan_id)
    except ValueError:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    async with container.sessions() as session:
        plan = await PlanRepository(session).by_id(plan_id)
    if plan is None or not plan.is_active:
        await callback.answer("Тариф больше недоступен", show_alert=True)
        return
    try:
        purpose = PaymentPurpose(callback_data.purpose)
    except ValueError:
        await callback.answer("Тип покупки не поддерживается", show_alert=True)
        return
    wallet = await container.payments.wallet_view(callback.from_user.id)
    await state.clear()
    await state.update_data(plan_id=str(plan.id), purpose=purpose.value)
    traffic = "безлимит" if plan.traffic_limit_gb == 0 else f"{plan.traffic_limit_gb} ГБ"
    text = (
        f"<b>{container.emoji.html('crown')} {escape(plan.title)}</b>\n\n"
        f"Срок: <b>{plan.duration_days} дней</b>\n"
        f"Устройств: <b>{plan.device_limit}</b>\n"
        f"Трафик: <b>{traffic}</b>\n\n"
        + (
            "После оплаты получишь ссылку для подарка.\n\n"
            if purpose == PaymentPurpose.GIFT
            else ""
        )
        + "Выбери удобный способ оплаты:"
    )
    if isinstance(callback.message, Message):
        await safe_edit(
            callback.message,
            text,
            reply_markup=payment_keyboard(
                plan,
                settings=container.settings,
                emoji=container.emoji,
                purpose=purpose.value,
                balance_minor=wallet.balance_minor,
            ),
        )
    await callback.answer()


@router.callback_query(PromoCallback.filter())
async def request_promo(
    callback: CallbackQuery,
    callback_data: PromoCallback,
    state: FSMContext,
) -> None:
    await state.set_state(CheckoutState.promo)
    await state.update_data(plan_id=callback_data.plan_id, purpose="subscription")
    if isinstance(callback.message, Message):
        await callback.message.answer("Отправь промокод одним сообщением. /cancel — отмена")
    await callback.answer()


@router.message(CheckoutState.promo)
async def apply_promo(
    message: Message,
    state: FSMContext,
    container: AppContainer,
) -> None:
    if not message.text or not message.from_user:
        return
    if message.text == "/cancel":
        await state.clear()
        await message.answer("Промокод не применён.", reply_markup=back_home_keyboard())
        return
    data = await state.get_data()
    try:
        plan_id = UUID(str(data["plan_id"]))
        quote = await container.promotions.preview(
            telegram_id=message.from_user.id,
            plan_id=plan_id,
            code=message.text,
        )
    except (KeyError, ValueError, PromoValidationError) as exc:
        await message.answer(escape(str(exc) or "Промокод не подходит"))
        return
    async with container.sessions() as session:
        plan = await PlanRepository(session).by_id(plan_id)
    if plan is None:
        await state.clear()
        await message.answer("Тариф больше недоступен.")
        return
    wallet = await container.payments.wallet_view(message.from_user.id)
    await state.set_state(None)
    await state.update_data(plan_id=str(plan.id), purpose="subscription", promo_code=quote.code)
    bonus = f" и +{quote.bonus_days} дней" if quote.bonus_days else ""
    await message.answer(
        f"<b>Промокод {escape(quote.code)} применён</b>{bonus}.\n\nВыбери способ оплаты:",
        reply_markup=payment_keyboard(
            plan,
            settings=container.settings,
            emoji=container.emoji,
            rub_amount_minor=quote.effective_rub_minor,
            xtr_amount=quote.effective_xtr,
            promo_code=quote.code,
            balance_minor=wallet.balance_minor,
        ),
    )


@router.callback_query(PayCallback.filter())
async def create_payment(
    callback: CallbackQuery,
    callback_data: PayCallback,
    container: AppContainer,
    state: FSMContext,
) -> None:
    try:
        plan_id = UUID(callback_data.plan_id)
    except ValueError:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    async with container.sessions() as session:
        plan = await PlanRepository(session).by_id(plan_id)
    if plan is None or not plan.is_active:
        await callback.answer("Тариф больше недоступен", show_alert=True)
        return
    try:
        purpose = PaymentPurpose(callback_data.purpose)
    except ValueError:
        await callback.answer("Тип покупки не поддерживается", show_alert=True)
        return
    checkout_data = await state.get_data()
    promo_code = None
    if purpose == PaymentPurpose.SUBSCRIPTION and checkout_data.get("plan_id") == str(plan_id):
        promo_code = checkout_data.get("promo_code")

    if callback_data.provider == "wallet" and purpose == PaymentPurpose.SUBSCRIPTION:
        try:
            outcome = await container.payments.purchase_with_balance(
                telegram_id=callback.from_user.id,
                plan_id=plan_id,
                promo_code=str(promo_code) if promo_code else None,
            )
        except InsufficientBalance as exc:
            if not container.settings.platega_enabled:
                await callback.answer(
                    f"Не хватает {exc.missing_minor / 100:g} ₽. Выберите другой способ оплаты.",
                    show_alert=True,
                )
                return
            topup_amount = max(
                exc.missing_minor,
                container.settings.wallet_min_topup_rub * 100,
            )
            if topup_amount > container.settings.wallet_max_topup_rub * 100:
                await callback.answer(
                    "Нужная доплата выше лимита кошелька. Выберите прямую оплату тарифа.",
                    show_alert=True,
                )
                return
            await state.update_data(
                smart_topup_plan_id=str(plan_id),
                smart_topup_promo_code=str(promo_code) if promo_code else "",
                smart_topup_title=plan.title,
            )
            if isinstance(callback.message, Message):
                await safe_edit(
                    callback.message,
                    f"<b>{container.emoji.html('card')} Умная доплата</b>\n\n"
                    "<b>Шаг 2 из 3 · Способ оплаты</b>\n\n"
                    f"Для тарифа «{escape(plan.title)}» не хватает "
                    f"<b>{exc.missing_minor / 100:g} ₽</b>.\n"
                    f"Счёт: <b>{topup_amount / 100:g} ₽</b>. После оплаты тариф "
                    "активируется автоматически.\n\n"
                    "Выберите удобный способ:",
                    reply_markup=topup_methods_keyboard(
                        topup_amount,
                        settings=container.settings,
                        emoji=container.emoji,
                    ),
                )
            await callback.answer("Выберите способ доплаты")
            return
        except PaymentValidationError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await state.clear()
        await callback.answer("Оплачено с баланса")
        if isinstance(callback.message, Message):
            access = await container.subscriptions.view_for_telegram_user(callback.from_user.id)
            if outcome.access_ready and access:
                await safe_edit(
                    callback.message,
                    f"<b>{container.emoji.html('bolt')} Оплачено с баланса</b>\n\n"
                    f"VPN действует до <b>{access.expires_at:%d.%m.%Y}</b>.\n\n"
                    "<b>Ссылка для подключения</b>\n"
                    f"<code>{escape(access.subscription_url)}</code>\n\n"
                    "Коснись ссылки, чтобы скопировать её.",
                    reply_markup=home_keyboard(
                        access=access,
                        trial_available=False,
                        referral_enabled=container.settings.referral_enabled,
                        wallet_enabled=container.settings.wallet_enabled,
                        emoji=container.emoji,
                    ),
                )
        return

    if callback_data.provider == "stars":
        try:
            payment = await container.payments.create_stars_payment(
                telegram_id=callback.from_user.id,
                plan_id=plan_id,
                purpose=purpose,
                promo_code=str(promo_code) if promo_code else None,
            )
            await container.bot.send_invoice(
                chat_id=callback.from_user.id,
                title=f"Velmora VPN — {plan.title}",
                description=(
                    f"Подарок на {plan.duration_days} дней"
                    if purpose == PaymentPurpose.GIFT
                    else f"Доступ на {plan.duration_days} дней, {plan.device_limit} устройства"
                ),
                payload=container.payments.invoice_payload(payment.id),
                currency="XTR",
                prices=[LabeledPrice(label=plan.title, amount=payment.amount_minor)],
                provider_token="",
            )
        except Exception:
            log.exception("stars_invoice_failed", telegram_id=callback.from_user.id)
            await callback.answer("Не удалось создать счёт", show_alert=True)
            return
        await state.clear()
        await callback.answer("Счёт отправлен")
        return

    platega_methods = {
        "platega": (True, container.settings.platega_payment_method, "Карта / СБП"),
        "sbp": (
            container.settings.platega_sbp_enabled,
            container.settings.platega_sbp_method,
            "СБП",
        ),
        "card": (
            container.settings.platega_card_enabled,
            container.settings.platega_card_method,
            "Банковская карта",
        ),
        "crypto": (
            container.settings.platega_crypto_enabled,
            container.settings.platega_crypto_method,
            "Криптовалюта",
        ),
    }
    if callback_data.provider in platega_methods:
        method_enabled, method_id, method_label = platega_methods[callback_data.provider]
        if not method_enabled:
            await callback.answer("Этот способ оплаты отключён", show_alert=True)
            return
        await callback.answer("Создаю защищённую ссылку…")
        try:
            payment = await container.payments.create_platega_checkout(
                telegram_id=callback.from_user.id,
                plan_id=plan_id,
                purpose=purpose,
                promo_code=str(promo_code) if promo_code else None,
                payment_method=method_id,
                method_label=method_label,
            )
        except Exception:
            log.exception("platega_checkout_failed", telegram_id=callback.from_user.id)
            if isinstance(callback.message, Message):
                await safe_edit(
                    callback.message,
                    "Не удалось создать оплату. Попробуй ещё раз или выбери Telegram Stars.",
                    reply_markup=back_home_keyboard(),
                )
            return
        await state.clear()
        if isinstance(callback.message, Message) and payment.checkout_url:
            await safe_edit(
                callback.message,
                f"<b>{container.emoji.html('card')} Счёт готов</b>\n\n"
                f"{escape(plan.title)} · {payment.amount_minor / 100:g} ₽\n"
                f"Способ: <b>{escape(method_label)}</b>\n"
                + (
                    "После оплаты здесь появится подарочная ссылка."
                    if purpose == PaymentPurpose.GIFT
                    else "После оплаты доступ появится автоматически."
                ),
                reply_markup=payment_link_keyboard(payment.checkout_url),
            )
        return

    await callback.answer("Способ оплаты не поддерживается", show_alert=True)


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, container: AppContainer) -> None:
    valid = await container.payments.validate_stars_precheckout(
        payload=query.invoice_payload,
        currency=query.currency,
        total_amount=query.total_amount,
    )
    await query.answer(ok=valid, error_message=None if valid else "Счёт устарел. Создайте новый.")


@router.message(F.successful_payment)
async def stars_paid(message: Message, container: AppContainer) -> None:
    payment = message.successful_payment
    if payment is None:
        return
    try:
        outcome = await container.payments.confirm_stars(
            payload=payment.invoice_payload,
            currency=payment.currency,
            total_amount=payment.total_amount,
            telegram_payment_charge_id=payment.telegram_payment_charge_id,
            provider_payment_charge_id=payment.provider_payment_charge_id,
        )
    except (PaymentValidationError, ValueError):
        log.exception(
            "stars_confirmation_invalid",
            telegram_id=message.from_user.id if message.from_user else 0,
        )
        await message.answer("Платёж получен, но требует проверки. Напишите в поддержку.")
        return
    if outcome.purpose == PaymentPurpose.GIFT and outcome.gift_link:
        await message.answer(
            f"<b>{container.emoji.html('gift')} Подарок готов</b>\n\n"
            "Отправь эту ссылку получателю:\n"
            f"<code>{escape(outcome.gift_link)}</code>",
            reply_markup=referral_keyboard(outcome.gift_link),
        )
        return
    access = await container.subscriptions.view_for_telegram_user(message.chat.id)
    if access and access.is_active:
        await message.answer(
            f"<b>{container.emoji.html('bolt')} Доступ активирован</b>\n\n"
            f"Подписка действует до <b>{access.expires_at:%d.%m.%Y}</b>.\n\n"
            "<b>Ссылка для подключения</b>\n"
            f"<code>{escape(access.subscription_url)}</code>\n\n"
            "Коснись ссылки, чтобы скопировать её.",
            reply_markup=home_keyboard(
                access=access,
                trial_available=False,
                referral_enabled=container.settings.referral_enabled,
                wallet_enabled=container.settings.wallet_enabled,
                emoji=container.emoji,
            ),
            parse_mode=ParseMode.HTML,
        )
    else:
        await message.answer(
            "Оплата получена. Доступ готовится — обычно это занимает меньше минуты."
        )


async def safe_edit(
    message: Message, text: str, *, reply_markup: InlineKeyboardMarkup | None
) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise
