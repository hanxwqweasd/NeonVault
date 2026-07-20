from __future__ import annotations

import asyncio
from html import escape
from inspect import isawaitable
from typing import TYPE_CHECKING
from uuid import UUID

from aiogram import Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import text

from velmora_bot.bot.callbacks import AdminCallback, AdminPlanCallback, AdminUserCallback
from velmora_bot.bot.keyboards import (
    admin_health_keyboard,
    admin_keyboard,
    admin_plan_keyboard,
    admin_plans_keyboard,
    admin_user_keyboard,
    broadcast_confirm_keyboard,
    broadcast_segments_keyboard,
)
from velmora_bot.db.models import Plan, User
from velmora_bot.db.repositories import (
    AnalyticsRepository,
    AuditRepository,
    PaymentRepository,
    PlanRepository,
    UserRepository,
)
from velmora_bot.services.payments import PaymentValidationError
from velmora_bot.services.promotions import PromoValidationError

if TYPE_CHECKING:
    from velmora_bot.container import AppContainer

router = Router(name="admin")


class AdminState(StatesGroup):
    search_user = State()
    broadcast = State()
    broadcast_confirm = State()


def is_admin(telegram_id: int, container: AppContainer) -> bool:
    return telegram_id in container.settings.admin_ids


def admin_user_text(user: User) -> str:
    subscription = user.subscription
    status = "нет подписки"
    if subscription:
        status = f"до {subscription.expires_at:%d.%m.%Y}"
    return (
        f"<b>{escape(user.full_name)}</b>\n"
        f"ID: <code>{user.telegram_id}</code>\n"
        f"Username: @{escape(user.username or '—')}\n"
        f"Подписка: {status}\n"
        f"Баланс: <b>{user.balance_minor / 100:g} ₽</b>\n"
        f"Автопродление: {'да' if user.auto_renew_enabled else 'нет'}\n"
        f"Блокировка: {'да' if user.is_blocked else 'нет'}"
    )


def admin_plan_text(plan: Plan) -> str:
    traffic = "безлимит" if plan.traffic_limit_gb == 0 else f"{plan.traffic_limit_gb} ГБ"
    return (
        f"<b>⚙️ {escape(plan.title)}</b>\n\n"
        f"Статус: <b>{'включён' if plan.is_active else 'выключен'}</b>\n"
        f"Цена: <b>{plan.price_rub_minor / 100:g} ₽</b> · <b>{plan.price_xtr} ⭐</b>\n"
        f"Срок: <b>{plan.duration_days} дней</b>\n"
        f"Устройств: <b>{plan.device_limit}</b> · Трафик: <b>{traffic}</b>\n\n"
        "Цену и доступность можно менять кнопками без перезапуска бота."
    )


async def refresh_admin_user_card(
    callback: CallbackQuery,
    *,
    telegram_id: int,
    container: AppContainer,
) -> None:
    if not isinstance(callback.message, Message):
        return
    async with container.sessions() as session:
        user = await UserRepository(session).by_telegram_id(telegram_id)
    if user is None:
        await callback.message.edit_text("Пользователь больше не найден.")
        return
    await callback.message.edit_text(
        admin_user_text(user),
        reply_markup=admin_user_keyboard(user),
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("admin"))
async def admin_home(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    await message.answer(
        "<b>Velmora Control</b>\n\nПродажи, пользователи и состояние системы — без лишних меню.",
        reply_markup=admin_keyboard(),
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("emoji"))
async def inspect_custom_emoji(message: Message, container: AppContainer) -> None:
    """Show custom emoji IDs from a replied message to simplify branding setup."""
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    source = message.reply_to_message
    if source is None:
        await message.answer("Ответь командой /emoji на сообщение с premium emoji.")
        return
    entities = [*(source.entities or []), *(source.caption_entities or [])]
    found = [entity.custom_emoji_id for entity in entities if entity.custom_emoji_id]
    if not found:
        await message.answer("В сообщении нет custom emoji.")
        return
    unique = list(dict.fromkeys(found))
    await message.answer(
        "<b>Custom emoji ID</b>\n\n" + "\n".join(f"<code>{escape(item)}</code>" for item in unique),
        parse_mode=ParseMode.HTML,
    )


@router.callback_query(AdminCallback.filter())
async def admin_navigation(
    callback: CallbackQuery,
    callback_data: AdminCallback,
    state: FSMContext,
    container: AppContainer,
) -> None:
    if not is_admin(callback.from_user.id, container):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    page = callback_data.page
    if page == "home":
        await state.clear()
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "<b>Velmora Control</b>", reply_markup=admin_keyboard()
            )
    elif page == "stats":
        async with container.sessions() as session:
            stats = await AnalyticsRepository(session).snapshot()
        revenue = stats["revenue_rub_minor"] / 100
        text_value = (
            "<b>📊 Аналитика</b>\n\n"
            f"Пользователей: <b>{stats['users']}</b>\n"
            f"Активных подписок: <b>{stats['active_subscriptions']}</b>\n"
            f"Успешных оплат: <b>{stats['fulfilled_payments']}</b>\n"
            f"Выручка RUB: <b>{revenue:,.0f} ₽</b>\n\n"
            f"Ожидают оплаты (24ч): <b>{stats['awaiting_payment']}</b>\n"
            f"Ожидают выдачи: <b>{stats['awaiting_fulfillment']}</b>\n\n"
            f"Промокодов применено: <b>{stats['promo_uses']}</b>\n"
            f"Подарков активировано: <b>{stats['redeemed_gifts']}</b>\n"
            f"Реферальных наград: <b>{stats['referral_rewards']}</b>"
            f"\nБаланс пользователей: <b>{stats['wallet_liability_minor'] / 100:g} ₽</b>"
        )
        if isinstance(callback.message, Message):
            await callback.message.edit_text(text_value, reply_markup=admin_keyboard())
    elif page == "payments":
        async with container.sessions() as session:
            payments = await PaymentRepository(session).latest(limit=10)
        lines = ["<b>💳 Последние платежи</b>", ""]
        for payment in payments:
            amount = (
                f"{payment.amount_minor / 100:.0f} ₽"
                if payment.currency == "RUB"
                else f"{payment.amount_minor} XTR"
            )
            lines.append(
                f"<code>{str(payment.id)[:8]}</code> · {amount} · {payment.status.value}"
                f" · {payment.purpose.value}\n"
                f"{escape(payment.user.full_name)} · "
                f"{escape(payment.plan.title) if payment.plan else 'Пополнение баланса'}"
            )
        if len(lines) == 2:
            lines.append("Платежей пока нет.")
        if isinstance(callback.message, Message):
            await callback.message.edit_text("\n\n".join(lines), reply_markup=admin_keyboard())
    elif page == "plans":
        async with container.sessions() as session:
            plans = list(await PlanRepository(session).all())
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "<b>⚙️ Управление тарифами</b>\n\n"
                "Выберите тариф. Цены и доступность меняются сразу.",
                reply_markup=admin_plans_keyboard(plans),
            )
    elif page == "search":
        await state.set_state(AdminState.search_user)
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "Отправь Telegram ID или @username пользователя.\n\n/cancel — отмена"
            )
    elif page == "broadcast":
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "<b>Выбери аудиторию рассылки</b>\n\n"
                "Сообщение получат только незаблокированные пользователи, разрешившие новости.",
                reply_markup=broadcast_segments_keyboard(),
            )
    elif page in {
        "broadcast_all",
        "broadcast_active",
        "broadcast_expired",
        "broadcast_trial",
        "broadcast_new",
        "broadcast_wallet",
    }:
        segment = page.removeprefix("broadcast_")
        await state.set_state(AdminState.broadcast)
        await state.update_data(segment=segment)
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "Отправь одно сообщение для рассылки. Форматирование и медиа сохранятся.\n\n"
                "/cancel — отмена"
            )
    elif page == "broadcast_send":
        data = await state.get_data()
        source_chat_id = data.get("source_chat_id")
        source_message_id = data.get("source_message_id")
        raw_segment = data.get("segment")
        if (
            await state.get_state() != AdminState.broadcast_confirm.state
            or not isinstance(source_chat_id, int)
            or not isinstance(source_message_id, int)
            or not isinstance(raw_segment, str)
            or not isinstance(callback.message, Message)
        ):
            await callback.answer("Черновик рассылки устарел", show_alert=True)
            return
        await state.clear()
        await callback.answer("Рассылка запущена")
        await _run_broadcast(
            progress=callback.message,
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
            segment=raw_segment,
            container=container,
        )
        return
    elif page == "broadcast_cancel":
        await state.clear()
        if isinstance(callback.message, Message):
            await callback.message.edit_text("Рассылка отменена.", reply_markup=admin_keyboard())
    elif page == "health":
        database_ok = redis_ok = False
        try:
            async with container.sessions() as session:
                await session.execute(text("SELECT 1"))
            database_ok = True
        except Exception:
            database_ok = False
        if container.redis is not None:
            try:
                redis_result = container.redis.ping()
                redis_ok = (
                    bool(await redis_result) if isawaitable(redis_result) else bool(redis_result)
                )
            except Exception:
                redis_ok = False
        remnawave_ok = await container.remnawave.health()
        maintenance = await container.maintenance.view()

        def marker(ok: bool) -> str:
            return "🟢" if ok else "🔴"

        if redis_ok:
            redis_line = "🟢 Redis"
        elif container.settings.redis_required:
            redis_line = "🔴 Redis — обязателен, но недоступен"
        else:
            redis_line = "🟡 Redis — локальный резервный режим"
        fsm_label = "Redis" if container.fsm_storage_backend == "redis" else "память процесса"
        health_text = (
            "<b>🩺 Состояние системы</b>\n\n"
            f"{marker(database_ok)} PostgreSQL\n"
            f"{redis_line}\n"
            f"{'🟢' if container.fsm_storage_backend == 'redis' else '🟡'} FSM: {fsm_label}\n"
            f"{marker(remnawave_ok)} Remnawave\n"
            f"{'🟡' if maintenance.enabled else '🟢'} Техработы: "
            f"{'включены' if maintenance.enabled else 'выключены'}\n"
            f"{marker(True)} Telegram worker"
        )
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                health_text,
                reply_markup=admin_health_keyboard(maintenance_enabled=maintenance.enabled),
            )
    elif page == "maintenance_toggle":
        maintenance = await container.maintenance.toggle(actor_telegram_id=callback.from_user.id)
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "<b>Режим техработ обновлён</b>\n\n"
                f"Статус: <b>{'включён' if maintenance.enabled else 'выключен'}</b>\n"
                "Администраторы и подтверждения уже созданных оплат продолжают работать.",
                reply_markup=admin_health_keyboard(maintenance_enabled=maintenance.enabled),
            )
    elif page == "growth":
        promos = await container.promotions.list_codes()
        lines = ["<b>🎁 Инструменты роста</b>", ""]
        if promos:
            for promo in promos[:10]:
                state_label = "on" if promo.is_active else "off"
                limit = "∞" if promo.max_uses is None else str(promo.max_uses)
                lines.append(
                    f"<code>{escape(promo.code)}</code> · {promo.discount_percent}% "
                    f"· +{promo.bonus_days} дн. · {limit} · {state_label}"
                )
        else:
            lines.append("Промокодов пока нет.")
        lines.extend(
            [
                "",
                "<b>Команды</b>",
                "/promo CODE % DAYS LIMIT [LIFETIME]",
                "/promoff CODE · /promos",
                "/setprice SLUG RUB STARS",
                "/setplan SLUG on|off",
            ]
        )
        if isinstance(callback.message, Message):
            await callback.message.edit_text("\n".join(lines), reply_markup=admin_keyboard())
    elif page == "audit":
        async with container.sessions() as session:
            events = await AuditRepository(session).latest(limit=15)
        lines = ["<b>📋 Последние действия</b>", ""]
        for event in events:
            actor = str(event.actor_telegram_id) if event.actor_telegram_id else "system"
            lines.append(
                f"<code>{event.created_at:%d.%m %H:%M}</code> · "
                f"{escape(event.action)}\n{actor} → {escape(event.target_type)}:"
                f"{escape(event.target_id[:16])}"
            )
        if not events:
            lines.append("Журнал пока пуст.")
        if isinstance(callback.message, Message):
            await callback.message.edit_text("\n\n".join(lines), reply_markup=admin_keyboard())
    await callback.answer()


@router.callback_query(AdminPlanCallback.filter())
async def admin_plan_action(
    callback: CallbackQuery,
    callback_data: AdminPlanCallback,
    container: AppContainer,
) -> None:
    if not is_admin(callback.from_user.id, container):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    try:
        plan_id = UUID(callback_data.plan_id)
    except ValueError:
        await callback.answer("Тариф не найден", show_alert=True)
        return

    allowed_actions = {"open", "rub_down", "rub_up", "stars_down", "stars_up", "toggle"}
    if callback_data.action not in allowed_actions:
        await callback.answer("Неизвестное действие", show_alert=True)
        return

    async with container.sessions() as session, session.begin():
        plan = await PlanRepository(session).by_id(plan_id)
        if plan is None:
            await callback.answer("Тариф не найден", show_alert=True)
            return
        if callback_data.action == "rub_down":
            plan.price_rub_minor = max(100, plan.price_rub_minor - 1_000)
        elif callback_data.action == "rub_up":
            plan.price_rub_minor += 1_000
        elif callback_data.action == "stars_down":
            plan.price_xtr = max(1, plan.price_xtr - 10)
        elif callback_data.action == "stars_up":
            plan.price_xtr += 10
        elif callback_data.action == "toggle":
            plan.is_active = not plan.is_active
        if callback_data.action != "open":
            await AuditRepository(session).add(
                action="plan.button_updated",
                target_type="plan",
                target_id=str(plan.id),
                actor_telegram_id=callback.from_user.id,
                details={
                    "action": callback_data.action,
                    "price_rub_minor": plan.price_rub_minor,
                    "price_xtr": plan.price_xtr,
                    "active": plan.is_active,
                },
            )
        plan_text = admin_plan_text(plan)
        plan_keyboard = admin_plan_keyboard(plan)

    if isinstance(callback.message, Message):
        await callback.message.edit_text(plan_text, reply_markup=plan_keyboard)
    await callback.answer("Сохранено" if callback_data.action != "open" else "")


@router.message(Command("promo"))
async def create_promo(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split()
    if len(parts) not in {5, 6}:
        await message.answer("Формат: /promo CODE % DAYS LIMIT [LIFETIME_DAYS]")
        return
    try:
        discount = int(parts[2])
        bonus_days = int(parts[3])
        raw_limit = int(parts[4])
        lifetime = int(parts[5]) if len(parts) == 6 else None
        promo = await container.promotions.create(
            code=parts[1],
            discount_percent=discount,
            bonus_days=bonus_days,
            max_uses=raw_limit or None,
            lifetime_days=lifetime,
            actor_telegram_id=message.from_user.id,
        )
    except (ValueError, PromoValidationError) as exc:
        await message.answer(f"Не удалось создать: {escape(str(exc))}")
        return
    await message.answer(
        f"Промокод <code>{escape(promo.code)}</code> создан.",
        reply_markup=admin_keyboard(),
    )


@router.message(Command("promos"))
async def list_promos(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    promos = await container.promotions.list_codes()
    if not promos:
        await message.answer("Промокодов пока нет.")
        return
    lines = ["<b>Промокоды</b>"]
    for promo in promos:
        lines.append(
            f"<code>{escape(promo.code)}</code> · {promo.discount_percent}% · "
            f"+{promo.bonus_days} дн. · {'on' if promo.is_active else 'off'}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("promoff"))
async def deactivate_promo(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Формат: /promoff CODE")
        return
    changed = await container.promotions.deactivate(
        code=parts[1], actor_telegram_id=message.from_user.id
    )
    await message.answer("Промокод выключен." if changed else "Промокод не найден.")


@router.message(Command("setprice"))
async def set_plan_price(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split()
    if len(parts) != 4:
        await message.answer("Формат: /setprice SLUG RUB STARS")
        return
    try:
        rub = int(parts[2])
        stars = int(parts[3])
        if rub < 1 or stars < 1:
            raise ValueError("Цена должна быть положительной")
    except ValueError as exc:
        await message.answer(escape(str(exc)))
        return
    async with container.sessions() as session, session.begin():
        plan = await PlanRepository(session).by_slug(parts[1])
        if plan is None:
            await message.answer("Тариф не найден.")
            return
        plan.price_rub_minor = rub * 100
        plan.price_xtr = stars
        await AuditRepository(session).add(
            action="plan.price_updated",
            target_type="plan",
            target_id=str(plan.id),
            actor_telegram_id=message.from_user.id,
            details={"rub": rub, "stars": stars},
        )
    await message.answer(f"Цена тарифа {escape(parts[1])} обновлена.")


@router.message(Command("setplan"))
async def set_plan_state(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or parts[2].lower() not in {"on", "off"}:
        await message.answer("Формат: /setplan SLUG on|off")
        return
    async with container.sessions() as session, session.begin():
        plan = await PlanRepository(session).by_slug(parts[1])
        if plan is None:
            await message.answer("Тариф не найден.")
            return
        plan.is_active = parts[2].lower() == "on"
        await AuditRepository(session).add(
            action="plan.state_updated",
            target_type="plan",
            target_id=str(plan.id),
            actor_telegram_id=message.from_user.id,
            details={"active": plan.is_active},
        )
    await message.answer("Тариф включён." if plan.is_active else "Тариф выключен.")


@router.message(Command("reconcile"))
async def reconcile_payments(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    progress = await message.answer("Проверяю незавершённые платежи Platega…")
    confirmed = await container.payments.reconcile_pending_platega(
        limit=100,
        force=True,
        lookback_days=30,
    )
    fulfilled = await container.payments.retry_pending_fulfillment()
    await progress.edit_text(
        "Проверка завершена.\n\n"
        f"Найдено подтверждённых оплат: <b>{confirmed}</b>\n"
        f"Выдано подписок/подарков: <b>{fulfilled}</b>",
        reply_markup=admin_keyboard(),
    )


@router.message(Command("payment"))
async def payment_details(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split(maxsplit=1)
    try:
        payment_id = UUID(parts[1])
    except (IndexError, ValueError):
        await message.answer("Формат: /payment UUID")
        return
    async with container.sessions() as session:
        payment = await PaymentRepository(session).by_id(payment_id)
    if payment is None:
        await message.answer("Платёж не найден.")
        return
    provider_id = escape(payment.provider_payment_id or "—")
    amount = (
        f"{payment.amount_minor / 100:g} ₽"
        if payment.currency == "RUB"
        else f"{payment.amount_minor} XTR"
    )
    await message.answer(
        "<b>Карточка платежа</b>\n\n"
        f"ID: <code>{payment.id}</code>\n"
        f"Провайдер: <b>{payment.provider.value}</b>\n"
        f"Provider ID: <code>{provider_id}</code>\n"
        f"Статус: <b>{payment.status.value}</b>\n"
        f"Назначение: <b>{payment.purpose.value}</b>\n"
        f"Сумма: <b>{amount}</b>\n"
        f"Пользователь: <code>{payment.user.telegram_id}</code>\n"
        f"Тариф: <b>{escape(payment.plan.title) if payment.plan else 'Пополнение баланса'}</b>\n"
        f"Создан: <b>{payment.created_at:%d.%m.%Y %H:%M}</b>"
    )


@router.message(Command("balance"))
async def adjust_user_balance(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 3:
        await message.answer("Формат: /balance TELEGRAM_ID +RUB|-RUB [причина]")
        return
    try:
        telegram_id = int(parts[1])
        amount_minor = int(parts[2]) * 100
    except ValueError:
        await message.answer("Telegram ID и сумма должны быть целыми числами.")
        return
    try:
        wallet = await container.payments.adjust_balance(
            telegram_id=telegram_id,
            amount_minor=amount_minor,
            actor_telegram_id=message.from_user.id,
            reason=parts[3] if len(parts) == 4 else "Корректировка администратора",
        )
    except PaymentValidationError as exc:
        await message.answer(escape(str(exc)))
        return
    await message.answer(
        f"Баланс пользователя <code>{telegram_id}</code>: <b>{wallet.balance_minor / 100:g} ₽</b>"
    )


@router.message(Command("cancel"))
async def cancel_admin_state(message: Message, state: FSMContext, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        raise SkipHandler
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=admin_keyboard())


@router.message(AdminState.search_user)
async def search_user(message: Message, state: FSMContext, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container) or not message.text:
        return
    async with container.sessions() as session:
        users = list(await UserRepository(session).search(message.text, limit=5))
    await state.clear()
    if not users:
        await message.answer("Ничего не найдено.", reply_markup=admin_keyboard())
        return
    for user in users:
        await message.answer(
            admin_user_text(user),
            reply_markup=admin_user_keyboard(user),
            parse_mode=ParseMode.HTML,
        )


@router.callback_query(AdminUserCallback.filter())
async def admin_user_action(
    callback: CallbackQuery,
    callback_data: AdminUserCallback,
    container: AppContainer,
) -> None:
    if not is_admin(callback.from_user.id, container):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    grant_days = {"grant7": 7, "grant30": 30, "grant90": 90}
    if callback_data.action in grant_days:
        async with container.sessions() as session:
            current = await UserRepository(session).by_telegram_id(callback_data.telegram_id)
        if current is None:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        device_limit = current.subscription.device_limit if current.subscription else 3
        traffic_limit_gb = current.subscription.traffic_limit_gb if current.subscription else 0
        try:
            await container.subscriptions.grant_access(
                telegram_id=callback_data.telegram_id,
                days=grant_days[callback_data.action],
                device_limit=device_limit,
                traffic_limit_gb=traffic_limit_gb,
                actor_telegram_id=callback.from_user.id,
            )
        except Exception:
            await callback.answer("Не удалось выдать доступ", show_alert=True)
            return
        await refresh_admin_user_card(
            callback,
            telegram_id=callback_data.telegram_id,
            container=container,
        )
        await callback.answer(
            f"Добавлено {grant_days[callback_data.action]} дней",
            show_alert=True,
        )
    elif callback_data.action in {"balance_plus_100", "balance_minus_100"}:
        amount_minor = 10_000 if callback_data.action == "balance_plus_100" else -10_000
        try:
            await container.payments.adjust_balance(
                telegram_id=callback_data.telegram_id,
                amount_minor=amount_minor,
                actor_telegram_id=callback.from_user.id,
                reason="Быстрая корректировка из карточки пользователя",
            )
        except PaymentValidationError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await refresh_admin_user_card(
            callback,
            telegram_id=callback_data.telegram_id,
            container=container,
        )
        await callback.answer("Баланс обновлён", show_alert=True)
    elif callback_data.action in {"block", "unblock"}:
        await container.users.set_blocked(
            telegram_id=callback_data.telegram_id,
            blocked=callback_data.action == "block",
            actor_telegram_id=callback.from_user.id,
        )
        await refresh_admin_user_card(
            callback,
            telegram_id=callback_data.telegram_id,
            container=container,
        )
        await callback.answer("Готово", show_alert=True)
    else:
        await callback.answer("Неизвестное действие", show_alert=True)


@router.message(AdminState.broadcast)
async def broadcast(message: Message, state: FSMContext, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    data = await state.get_data()
    segment = str(data.get("segment", "all"))
    await state.set_state(AdminState.broadcast_confirm)
    await state.update_data(
        source_chat_id=message.chat.id,
        source_message_id=message.message_id,
        segment=segment,
    )
    segment_labels = {
        "all": "все",
        "active": "активные подписки",
        "expired": "истёкшие подписки",
        "trial": "использовали trial без покупки",
        "new": "новые за 7 дней",
        "wallet": "пользователи с балансом",
    }
    await message.answer(
        "<b>Проверь сообщение выше.</b>\n\n"
        f"Сегмент: <b>{segment_labels.get(segment, segment)}</b>.",
        reply_markup=broadcast_confirm_keyboard(),
    )


@router.message(AdminState.broadcast_confirm)
async def wait_for_broadcast_confirmation(message: Message, container: AppContainer) -> None:
    if not message.from_user or not is_admin(message.from_user.id, container):
        return
    await message.answer("Подтверди или отмени рассылку кнопками под предпросмотром.")


async def _run_broadcast(
    *,
    progress: Message,
    source_chat_id: int,
    source_message_id: int,
    segment: str,
    container: AppContainer,
) -> None:
    await progress.edit_text("Рассылка началась…")
    delivered = failed = offset = 0
    batch_size = 100
    while True:
        async with container.sessions() as session:
            recipients = await UserRepository(session).telegram_ids_for_segment(
                segment, offset=offset, limit=batch_size
            )
        if not recipients:
            break
        for telegram_id in recipients:
            try:
                await container.bot.copy_message(
                    chat_id=telegram_id,
                    from_chat_id=source_chat_id,
                    message_id=source_message_id,
                )
                delivered += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.04)
        offset += len(recipients)
    await progress.edit_text(
        f"Рассылка завершена.\n\nДоставлено: {delivered}\nОшибок: {failed}",
        reply_markup=admin_keyboard(),
    )
