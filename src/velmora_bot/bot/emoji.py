from __future__ import annotations

from dataclasses import dataclass
from html import escape

from aiogram.types import InlineKeyboardButton

from velmora_bot.config import Settings


@dataclass(frozen=True, slots=True)
class EmojiSpec:
    fallback: str
    custom_id: str = ""


class EmojiCatalog:
    def __init__(self, settings: Settings) -> None:
        premium = settings.bot_owner_has_premium
        self._items = {
            "shield": EmojiSpec("🛡", settings.emoji_shield_id if premium else ""),
            "bolt": EmojiSpec("⚡", settings.emoji_bolt_id if premium else ""),
            "crown": EmojiSpec("💎", settings.emoji_crown_id if premium else ""),
            "card": EmojiSpec("💳", settings.emoji_card_id if premium else ""),
            "help": EmojiSpec("💬", settings.emoji_help_id if premium else ""),
            "gift": EmojiSpec("🎁", settings.emoji_gift_id if premium else ""),
            "globe": EmojiSpec("🌍", settings.emoji_globe_id if premium else ""),
        }

    def html(self, key: str) -> str:
        item = self._items[key]
        if item.custom_id:
            return f'<tg-emoji emoji-id="{escape(item.custom_id)}">{item.fallback}</tg-emoji>'
        return item.fallback

    def button(
        self,
        *,
        key: str,
        text: str,
        callback_data: str | None = None,
        url: str | None = None,
        style: str | None = None,
    ) -> InlineKeyboardButton:
        item = self._items[key]
        label = text if item.custom_id else f"{item.fallback} {text}"
        return InlineKeyboardButton(
            text=label,
            callback_data=callback_data,
            url=url,
            icon_custom_emoji_id=item.custom_id or None,
            style=style,
        )
