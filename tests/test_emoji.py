from cryptography.fernet import Fernet

from velmora_bot.bot.emoji import EmojiCatalog
from velmora_bot.config import Settings


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "bot_token": "123456:token",
        "telegram_webhook_secret": "safe_webhook_secret_123",
        "encryption_key": Fernet.generate_key().decode(),
        "remnawave_base_url": "https://panel.example.com",
        "remnawave_api_token": "token",
        "remnawave_internal_squad_uuid": "00000000-0000-0000-0000-000000000000",
    }
    values.update(overrides)
    return Settings(**values)


def test_regular_emoji_fallback() -> None:
    catalog = EmojiCatalog(settings())
    button = catalog.button(key="bolt", text="Подключить", callback_data="x")
    assert button.text == "⚡ Подключить"
    assert button.icon_custom_emoji_id is None


def test_premium_emoji_in_message_and_button() -> None:
    catalog = EmojiCatalog(
        settings(bot_owner_has_premium=True, emoji_bolt_id="5368324170671202286")
    )
    button = catalog.button(key="bolt", text="Подключить", callback_data="x")
    assert button.text == "Подключить"
    assert button.icon_custom_emoji_id == "5368324170671202286"
    assert 'emoji-id="5368324170671202286"' in catalog.html("bolt")
