from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from velmora_bot.bot.callbacks import (
    AdminCallback,
    AdminPlanCallback,
    AdminUserCallback,
    DeviceCallback,
    NavCallback,
    PayCallback,
    PlanCallback,
    PromoCallback,
    WalletCallback,
)
from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.config import Settings
from velmora_bot.db.models import Plan, User
from velmora_bot.domain import PaymentStatus
from velmora_bot.services.payments import WalletTopupShortcut
from velmora_bot.services.subscriptions import AccessView, DeviceView


def subscription_copy_button(subscription_url: str) -> InlineKeyboardButton:
    if len(subscription_url) <= 256:
        return InlineKeyboardButton(
            text="Скопировать ссылку",
            copy_text=CopyTextButton(text=subscription_url),
            style="primary",
        )
    return InlineKeyboardButton(
        text="Показать ссылку",
        callback_data=NavCallback(page="account").pack(),
        style="primary",
    )


def home_keyboard(
    *,
    access: AccessView | None,
    trial_available: bool,
    referral_enabled: bool,
    wallet_enabled: bool,
    emoji: EmojiCatalog,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if access and access.is_active:
        rows.append(
            [
                emoji.button(
                    key="bolt",
                    text="Подключить VPN",
                    url=access.subscription_url,
                    style="success",
                )
            ]
        )
        rows.append([subscription_copy_button(access.subscription_url)])
        rows.append(
            [
                emoji.button(
                    key="shield",
                    text="Мой VPN",
                    callback_data=NavCallback(page="account").pack(),
                    style="primary",
                ),
                emoji.button(
                    key="card",
                    text="Продлить",
                    callback_data=NavCallback(page="plans").pack(),
                ),
            ]
        )
    else:
        rows.append(
            [
                emoji.button(
                    key="bolt",
                    text="Подключить VPN",
                    callback_data=NavCallback(page="plans").pack(),
                    style="success",
                )
            ]
        )
        secondary: list[InlineKeyboardButton] = []
        if trial_available:
            secondary.append(
                emoji.button(
                    key="gift",
                    text="Попробовать",
                    callback_data=NavCallback(page="trial").pack(),
                    style="primary",
                )
            )
        secondary.append(
            emoji.button(
                key="help",
                text="Помощь",
                callback_data=NavCallback(page="help").pack(),
            )
        )
        rows.append(secondary)
    utility: list[InlineKeyboardButton] = []
    if wallet_enabled:
        utility.append(
            emoji.button(
                key="card",
                text="Баланс",
                callback_data=NavCallback(page="wallet").pack(),
            )
        )
    if referral_enabled:
        utility.append(
            emoji.button(
                key="gift",
                text="Бонусы",
                callback_data=NavCallback(page="referral").pack(),
            )
        )
    if utility:
        rows.append(utility)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def plans_keyboard(
    plans: Sequence[Plan],
    emoji: EmojiCatalog,
    *,
    purpose: str = "subscription",
) -> InlineKeyboardMarkup:
    rows = [
        [
            emoji.button(
                key="crown",
                text=f"{plan.title} · {plan.price_rub_minor // 100} ₽",
                callback_data=PlanCallback(plan_id=str(plan.id), purpose=purpose).pack(),
                style="primary" if index == 1 else None,
            )
        ]
        for index, plan in enumerate(plans)
    ]
    if purpose == "subscription":
        rows.append(
            [
                emoji.button(
                    key="gift",
                    text="Подарить VPN",
                    callback_data=NavCallback(page="gifts").pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ Назад",
                callback_data=NavCallback(page="plans" if purpose == "gift" else "home").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def payment_keyboard(
    plan: Plan,
    *,
    settings: Settings,
    emoji: EmojiCatalog,
    purpose: str = "subscription",
    rub_amount_minor: int | None = None,
    xtr_amount: int | None = None,
    promo_code: str | None = None,
    balance_minor: int = 0,
) -> InlineKeyboardMarkup:
    rub_amount = rub_amount_minor if rub_amount_minor is not None else plan.price_rub_minor
    stars_amount = xtr_amount if xtr_amount is not None else plan.price_xtr
    rows: list[list[InlineKeyboardButton]] = []
    if settings.wallet_enabled and purpose == "subscription":
        rows.append(
            [
                emoji.button(
                    key="shield",
                    text=f"Баланс · {balance_minor / 100:g} ₽",
                    callback_data=PayCallback(
                        provider="wallet", plan_id=str(plan.id), purpose=purpose
                    ).pack(),
                    style="success" if balance_minor >= rub_amount else None,
                )
            ]
        )
    if settings.platega_enabled and settings.platega_sbp_enabled:
        rows.append(
            [
                emoji.button(
                    key="bolt",
                    text=f"СБП · {rub_amount / 100:g} ₽",
                    callback_data=PayCallback(
                        provider="sbp", plan_id=str(plan.id), purpose=purpose
                    ).pack(),
                    style="success",
                )
            ]
        )
    if settings.platega_enabled and settings.platega_card_enabled:
        rows.append(
            [
                emoji.button(
                    key="card",
                    text=f"Карта · {rub_amount / 100:g} ₽",
                    callback_data=PayCallback(
                        provider="card", plan_id=str(plan.id), purpose=purpose
                    ).pack(),
                    style="primary",
                )
            ]
        )
    if settings.platega_enabled and settings.platega_crypto_enabled:
        rows.append(
            [
                emoji.button(
                    key="crown",
                    text=f"Криптовалюта · {rub_amount / 100:g} ₽",
                    callback_data=PayCallback(
                        provider="crypto", plan_id=str(plan.id), purpose=purpose
                    ).pack(),
                )
            ]
        )
    if settings.stars_enabled:
        rows.append(
            [
                emoji.button(
                    key="crown",
                    text=f"Telegram Stars · {stars_amount} ⭐",
                    callback_data=PayCallback(
                        provider="stars", plan_id=str(plan.id), purpose=purpose
                    ).pack(),
                    style="primary",
                )
            ]
        )
    if purpose == "subscription":
        rows.append(
            [
                emoji.button(
                    key="gift",
                    text=f"Промокод{f' · {promo_code}' if promo_code else ''}",
                    callback_data=PromoCallback(plan_id=str(plan.id)).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ К тарифам",
                callback_data=NavCallback(page="gifts" if purpose == "gift" else "plans").pack(),
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def payment_link_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Оплатить безопасно", url=url, style="success")],
            [
                InlineKeyboardButton(
                    text="‹ На главную", callback_data=NavCallback(page="home").pack()
                )
            ],
        ]
    )


def subscription_link_keyboard(subscription_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подключить VPN",
                    url=subscription_url,
                    style="success",
                )
            ],
            [subscription_copy_button(subscription_url)],
            [
                InlineKeyboardButton(
                    text="Открыть кабинет",
                    callback_data=NavCallback(page="account").pack(),
                )
            ],
        ]
    )


def back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="‹ На главную", callback_data=NavCallback(page="home").pack()
                )
            ]
        ]
    )


def referral_keyboard(link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Поделиться ссылкой",
                    url=f"https://t.me/share/url?url={link}",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ На главную", callback_data=NavCallback(page="home").pack()
                )
            ],
        ]
    )


def account_keyboard(
    subscription_url: str,
    *,
    auto_renew_enabled: bool,
    marketing_opt_in: bool,
    device_management_enabled: bool,
    device_count: int = 0,
) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Подключить VPN", url=subscription_url, style="success")],
        [subscription_copy_button(subscription_url)],
        [
            InlineKeyboardButton(
                text="Продлить", callback_data=NavCallback(page="plans").pack(), style="primary"
            ),
            InlineKeyboardButton(
                text=f"Автопродление: {'ON' if auto_renew_enabled else 'OFF'}",
                callback_data=NavCallback(page="autorenew_toggle").pack(),
            ),
        ],
    ]
    if device_management_enabled:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Обновить данные",
                    callback_data=NavCallback(page="account").pack(),
                ),
                InlineKeyboardButton(
                    text=f"Устройства · {device_count}",
                    callback_data=NavCallback(page="devices").pack(),
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Обновить данные",
                    callback_data=NavCallback(page="account").pack(),
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="История баланса", callback_data=NavCallback(page="wallet").pack()
                ),
                InlineKeyboardButton(
                    text=f"Новости: {'ON' if marketing_opt_in else 'OFF'}",
                    callback_data=NavCallback(page="marketing_toggle").pack(),
                ),
            ],
            [
                InlineKeyboardButton(text="Помощь", callback_data=NavCallback(page="help").pack()),
                InlineKeyboardButton(
                    text="‹ На главную", callback_data=NavCallback(page="home").pack()
                ),
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wallet_keyboard(
    *,
    settings: Settings,
    auto_renew_enabled: bool,
    recent_topups: Sequence[WalletTopupShortcut],
    emoji: EmojiCatalog,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if settings.wallet_enabled and settings.platega_enabled:
        rows.append(
            [
                emoji.button(
                    key="card",
                    text="Пополнить баланс",
                    callback_data=NavCallback(page="topup").pack(),
                    style="success",
                )
            ]
        )
    status_labels = {
        PaymentStatus.PENDING: "ожидает",
        PaymentStatus.PAID: "обработка",
        PaymentStatus.FULFILLED: "зачислено",
        PaymentStatus.FAILED: "ошибка",
        PaymentStatus.CANCELED: "отменено",
        PaymentStatus.CHARGEBACK: "возврат",
    }
    for item in recent_topups:
        rows.append(
            [
                InlineKeyboardButton(
                    text=(
                        f"{item.amount_minor / 100:g} ₽ · "
                        f"{item.method_label[:18]} · {status_labels[item.status]}"
                    ),
                    callback_data=WalletCallback(action="show", value=str(item.payment_id)).pack(),
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=f"Автопродление: {'ON' if auto_renew_enabled else 'OFF'}",
                    callback_data=NavCallback(page="autorenew_toggle").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ На главную", callback_data=NavCallback(page="home").pack()
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_amounts_keyboard(settings: Settings) -> InlineKeyboardMarkup:
    quick_amounts = [
        amount
        for amount in (100, 300, 500, 1_000, 2_000, 5_000)
        if settings.wallet_min_topup_rub <= amount <= settings.wallet_max_topup_rub
    ]
    rows = [
        [
            InlineKeyboardButton(
                text=f"{amount} ₽",
                callback_data=WalletCallback(action="amount", value=str(amount * 100)).pack(),
                style="primary" if amount in {500, 1_000} else None,
            )
            for amount in quick_amounts[index : index + 2]
        ]
        for index in range(0, len(quick_amounts), 2)
    ]
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="Ввести свою сумму",
                    callback_data=WalletCallback(action="custom", value="0").pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ К балансу", callback_data=NavCallback(page="wallet").pack()
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_methods_keyboard(
    amount_minor: int,
    *,
    settings: Settings,
    emoji: EmojiCatalog,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if settings.platega_sbp_enabled:
        rows.append(
            [
                emoji.button(
                    key="bolt",
                    text="СБП",
                    callback_data=WalletCallback(action="pay_sbp", value=str(amount_minor)).pack(),
                    style="success",
                )
            ]
        )
    if settings.platega_card_enabled:
        rows.append(
            [
                emoji.button(
                    key="card",
                    text="Банковская карта",
                    callback_data=WalletCallback(action="pay_card", value=str(amount_minor)).pack(),
                    style="primary",
                )
            ]
        )
    if settings.platega_crypto_enabled:
        rows.append(
            [
                emoji.button(
                    key="crown",
                    text="Криптовалюта",
                    callback_data=WalletCallback(
                        action="pay_crypto", value=str(amount_minor)
                    ).pack(),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ Изменить сумму", callback_data=NavCallback(page="topup").pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def custom_topup_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Отмена", callback_data=NavCallback(page="topup").pack())]
        ]
    )


def transaction_keyboard(
    *,
    payment_id: str,
    checkout_url: str | None,
    pending: bool,
    payable: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if payable and checkout_url:
        rows.append(
            [InlineKeyboardButton(text="Перейти к оплате", url=checkout_url, style="success")]
        )
    if pending:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Проверить оплату",
                    callback_data=WalletCallback(action="check", value=payment_id).pack(),
                    style="primary",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="Отменить транзакцию",
                    callback_data=WalletCallback(action="cancel_confirm", value=payment_id).pack(),
                    style="danger",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="‹ К балансу", callback_data=NavCallback(page="wallet").pack())]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def transaction_cancel_confirm_keyboard(payment_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Да, отменить",
                    callback_data=WalletCallback(action="cancel", value=payment_id).pack(),
                    style="danger",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Вернуться к оплате",
                    callback_data=WalletCallback(action="show", value=payment_id).pack(),
                )
            ],
        ]
    )


def devices_reset_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Сбросить все устройства",
                    callback_data=NavCallback(page="devices_reset").pack(),
                    style="danger",
                )
            ],
            [InlineKeyboardButton(text="Отмена", callback_data=NavCallback(page="account").pack())],
        ]
    )


def devices_keyboard(devices: Sequence[DeviceView]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=f"Удалить · {device.label[:32]}",
                callback_data=DeviceCallback(action="confirm", device_key=device.key).pack(),
                style="danger",
            )
        ]
        for device in devices
    ]
    if devices:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Сбросить все устройства",
                    callback_data=NavCallback(page="devices_reset_confirm").pack(),
                    style="danger",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ В личный кабинет", callback_data=NavCallback(page="account").pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def device_delete_confirm_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Да, удалить устройство",
                    callback_data=DeviceCallback(action="delete", device_key=key).pack(),
                    style="danger",
                )
            ],
            [InlineKeyboardButton(text="Отмена", callback_data=NavCallback(page="devices").pack())],
        ]
    )


def broadcast_segments_keyboard() -> InlineKeyboardMarkup:
    labels = (
        ("all", "Все"),
        ("active", "Активные"),
        ("expired", "Истёкшие"),
        ("trial", "Только пробовали"),
        ("new", "Новые 7 дней"),
        ("wallet", "Есть баланс"),
    )
    rows = [
        [
            InlineKeyboardButton(
                text=label,
                callback_data=AdminCallback(page=f"broadcast_{segment}").pack(),
            )
        ]
        for segment, label in labels
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ Админ-панель", callback_data=AdminCallback(page="home").pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_health_keyboard(*, maintenance_enabled: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=("Выключить техработы" if maintenance_enabled else "Включить техработы"),
                    callback_data=AdminCallback(page="maintenance_toggle").pack(),
                    style="danger" if not maintenance_enabled else "success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ Админ-панель", callback_data=AdminCallback(page="home").pack()
                )
            ],
        ]
    )


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📊 Аналитика", callback_data=AdminCallback(page="stats").pack()
                ),
                InlineKeyboardButton(
                    text="🔎 Пользователь", callback_data=AdminCallback(page="search").pack()
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💳 Платежи", callback_data=AdminCallback(page="payments").pack()
                ),
                InlineKeyboardButton(
                    text="📣 Рассылка", callback_data=AdminCallback(page="broadcast").pack()
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎁 Рост", callback_data=AdminCallback(page="growth").pack()
                ),
                InlineKeyboardButton(
                    text="📋 Аудит", callback_data=AdminCallback(page="audit").pack()
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚙️ Тарифы", callback_data=AdminCallback(page="plans").pack()
                ),
                InlineKeyboardButton(
                    text="🩺 Система", callback_data=AdminCallback(page="health").pack()
                ),
            ],
        ]
    )


def admin_user_keyboard(user: User) -> InlineKeyboardMarkup:
    block_action = "unblock" if user.is_blocked else "block"
    block_label = "Разблокировать" if user.is_blocked else "Заблокировать"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="+7 дней",
                    callback_data=AdminUserCallback(
                        action="grant7", telegram_id=user.telegram_id
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="+30 дней",
                    callback_data=AdminUserCallback(
                        action="grant30", telegram_id=user.telegram_id
                    ).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="+90 дней",
                    callback_data=AdminUserCallback(
                        action="grant90", telegram_id=user.telegram_id
                    ).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="+100 ₽",
                    callback_data=AdminUserCallback(
                        action="balance_plus_100", telegram_id=user.telegram_id
                    ).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="−100 ₽",
                    callback_data=AdminUserCallback(
                        action="balance_minus_100", telegram_id=user.telegram_id
                    ).pack(),
                    style="danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=block_label,
                    callback_data=AdminUserCallback(
                        action=block_action, telegram_id=user.telegram_id
                    ).pack(),
                    style="danger" if not user.is_blocked else "primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="‹ Админ-панель", callback_data=AdminCallback(page="home").pack()
                )
            ],
        ]
    )


def admin_plans_keyboard(plans: Sequence[Plan]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=(
                    f"{'🟢' if plan.is_active else '⚪️'} {plan.title} · "
                    f"{plan.price_rub_minor / 100:g} ₽ · {plan.price_xtr} ⭐"
                ),
                callback_data=AdminPlanCallback(action="open", plan_id=str(plan.id)).pack(),
            )
        ]
        for plan in plans
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ Админ-панель", callback_data=AdminCallback(page="home").pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_plan_keyboard(plan: Plan) -> InlineKeyboardMarkup:
    plan_id = str(plan.id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="−10 ₽",
                    callback_data=AdminPlanCallback(action="rub_down", plan_id=plan_id).pack(),
                ),
                InlineKeyboardButton(
                    text="+10 ₽",
                    callback_data=AdminPlanCallback(action="rub_up", plan_id=plan_id).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="−10 ⭐",
                    callback_data=AdminPlanCallback(action="stars_down", plan_id=plan_id).pack(),
                ),
                InlineKeyboardButton(
                    text="+10 ⭐",
                    callback_data=AdminPlanCallback(action="stars_up", plan_id=plan_id).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Выключить тариф" if plan.is_active else "Включить тариф",
                    callback_data=AdminPlanCallback(action="toggle", plan_id=plan_id).pack(),
                    style="danger" if plan.is_active else "success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="‹ Ко всем тарифам", callback_data=AdminCallback(page="plans").pack()
                )
            ],
        ]
    )


def broadcast_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Запустить рассылку",
                    callback_data=AdminCallback(page="broadcast_send").pack(),
                    style="danger",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=AdminCallback(page="broadcast_cancel").pack(),
                )
            ],
        ]
    )
