from __future__ import annotations

from html import escape

from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.db.models import Plan
from velmora_bot.domain import utcnow
from velmora_bot.services.subscriptions import AccessView


def home_text(
    *,
    first_name: str,
    access: AccessView | None,
    emoji: EmojiCatalog,
) -> str:
    greeting = f"<b>{emoji.html('shield')} Velmora VPN</b>\n\nПривет, {escape(first_name)}."
    if access and access.is_active:
        days = max(0, (access.expires_at.date() - utcnow().date()).days)
        traffic = "безлимит" if access.traffic_limit_gb == 0 else f"{access.traffic_limit_gb} ГБ"
        return (
            f"{greeting}\n\n"
            f"<b>VPN работает</b> {emoji.html('bolt')}\n"
            f"До: <b>{access.expires_at:%d.%m.%Y}</b> · ещё {days} дн.\n"
            f"Устройств: <b>{access.device_limit}</b> · Трафик: <b>{traffic}</b>\n\n"
            "<b>Ссылка для подключения</b>\n"
            f"<code>{escape(access.subscription_url)}</code>\n\n"
            "Коснись моноширинной ссылки, чтобы скопировать её, либо используй кнопку ниже."
        )
    if access:
        return (
            f"{greeting}\n\n"
            "<b>Срок подписки закончился.</b>\n"
            "Выбери тариф — прежняя ссылка снова заработает сразу после оплаты."
        )
    return (
        f"{greeting}\n\n"
        "Быстрое подключение без ручных конфигов. Одна ссылка работает на телефоне, "
        "компьютере и планшете.\n\n"
        f"{emoji.html('bolt')} Первый запуск занимает около минуты."
    )


def plans_text(plans: list[Plan], emoji: EmojiCatalog) -> str:
    lines = [f"<b>{emoji.html('crown')} Выбери тариф</b>", ""]
    for plan in plans:
        lines.append(
            f"<b>{escape(plan.title)}</b> — {plan.price_rub_minor // 100} ₽\n"
            f"{plan.duration_days} дней · {plan.device_limit} устройства"
        )
    lines.extend(["", "Срок суммируется с действующей подпиской."])
    return "\n\n".join(lines)


def help_text(support_username: str, emoji: EmojiCatalog) -> str:
    return (
        f"<b>{emoji.html('help')} Помощь</b>\n\n"
        "Если VPN не подключается:\n"
        "1. Обнови подписку в приложении.\n"
        "2. Переключи сервер.\n"
        "3. Перезапусти приложение.\n\n"
        f"Не помогло? Напиши @{escape(support_username)} — ответит человек."
    )
