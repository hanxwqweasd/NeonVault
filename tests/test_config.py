import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from velmora_bot.config import Settings

BASE = {
    "bot_token": "123456:token",
    "telegram_webhook_secret": "safe_webhook_secret_123",
    "encryption_key": Fernet.generate_key().decode(),
    "remnawave_base_url": "https://panel.example.com/",
    "remnawave_api_token": "token",
    "remnawave_internal_squad_uuid": "00000000-0000-0000-0000-000000000000",
}


def test_remnawave_url_is_normalized() -> None:
    settings = Settings(**BASE)
    assert settings.remnawave_base_url == "https://panel.example.com"
    assert settings.redis_required is False
    assert settings.wallet_enabled is True
    assert settings.wallet_min_topup_rub == 100
    assert settings.wallet_max_topup_rub == 100_000
    assert settings.platega_sbp_method == 2
    assert settings.platega_card_method == 11
    assert settings.platega_crypto_method == 13
    assert settings.auto_renew_window_hours == 72
    assert settings.maintenance_failure_threshold == 3


def test_production_requires_https_webhook() -> None:
    with pytest.raises(ValidationError, match="PUBLIC_URL must be HTTPS"):
        Settings(
            **BASE,
            environment="production",
            bot_mode="webhook",
            public_url="http://bot.example.com",
            admin_ids=[1],
        )


def test_platega_requires_credentials() -> None:
    with pytest.raises(ValidationError, match="PLATEGA_MERCHANT_ID"):
        Settings(**BASE, platega_enabled=True)


def test_platega_requires_visible_payment_method() -> None:
    with pytest.raises(ValidationError, match="PLATEGA payment method"):
        Settings(
            **BASE,
            platega_enabled=True,
            platega_merchant_id="merchant",
            platega_secret="secret",
            platega_sbp_enabled=False,
            platega_card_enabled=False,
            platega_crypto_enabled=False,
        )


def test_at_least_one_payment_provider_is_required() -> None:
    with pytest.raises(ValidationError, match="At least one payment provider"):
        Settings(**BASE, stars_enabled=False, platega_enabled=False)


def test_topup_range_must_be_ordered() -> None:
    with pytest.raises(ValidationError, match="WALLET_MIN_TOPUP_RUB"):
        Settings(**BASE, wallet_min_topup_rub=1_000, wallet_max_topup_rub=500)
