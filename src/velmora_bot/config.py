from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    public_url: str = ""

    bot_token: SecretStr
    bot_username: str = "VelmoraVPNbot"
    bot_mode: Literal["polling", "webhook"] = "polling"
    telegram_webhook_secret: SecretStr = Field(min_length=16)
    bot_owner_has_premium: bool = False
    admin_ids: list[int] = Field(default_factory=list)
    support_username: str = "VelmoraVPN"
    news_channel_username: str = "VelmoraVPN"

    database_url: str = "postgresql+asyncpg://velmora:velmora@postgres:5432/velmora"
    redis_url: str = "redis://redis:6379/0"
    redis_required: bool = False
    encryption_key: SecretStr

    remnawave_base_url: str
    remnawave_api_token: SecretStr
    remnawave_internal_squad_uuid: str
    remnawave_timeout_seconds: float = 15.0

    stars_enabled: bool = True
    platega_enabled: bool = False
    platega_base_url: str = "https://app.platega.io"
    platega_merchant_id: SecretStr | None = None
    platega_secret: SecretStr | None = None
    platega_payment_method: int = 2
    platega_sbp_enabled: bool = True
    platega_sbp_method: int = Field(default=2, ge=1, le=99)
    platega_card_enabled: bool = True
    platega_card_method: int = Field(default=11, ge=1, le=99)
    platega_crypto_enabled: bool = True
    platega_crypto_method: int = Field(default=13, ge=1, le=99)
    payment_success_url: str = "https://t.me/VelmoraVPNbot"
    payment_failed_url: str = "https://t.me/VelmoraVPNbot"

    trial_enabled: bool = True
    trial_days: int = Field(default=3, ge=1, le=14)
    trial_devices: int = Field(default=1, ge=1, le=20)
    trial_traffic_gb: int = Field(default=10, ge=0, le=1024)

    referral_enabled: bool = True
    referral_reward_days: int = Field(default=7, ge=1, le=90)
    referral_device_limit: int = Field(default=3, ge=1, le=20)
    gift_link_lifetime_days: int = Field(default=90, ge=1, le=365)
    promo_reservation_minutes: int = Field(default=20, ge=5, le=120)
    subscription_reminders_enabled: bool = True
    payment_reconciliation_enabled: bool = True
    payment_reconciliation_interval_minutes: int = Field(default=5, ge=1, le=60)
    payment_reconciliation_lookback_days: int = Field(default=7, ge=1, le=30)
    wallet_enabled: bool = True
    wallet_cashback_percent: int = Field(default=5, ge=0, le=50)
    wallet_min_topup_rub: int = Field(default=100, ge=1, le=10_000)
    wallet_max_topup_rub: int = Field(default=100_000, ge=100, le=1_000_000)
    auto_renew_enabled: bool = True
    auto_renew_window_hours: int = Field(default=72, ge=1, le=168)
    device_management_enabled: bool = True
    maintenance_auto_enable: bool = True
    maintenance_failure_threshold: int = Field(default=3, ge=1, le=20)
    maintenance_message: str = (
        "Velmora временно обновляет инфраструктуру. Оплаты уже обработаны, попробуйте снова позже."
    )

    emoji_shield_id: str = ""
    emoji_bolt_id: str = ""
    emoji_crown_id: str = ""
    emoji_card_id: str = ""
    emoji_help_id: str = ""
    emoji_gift_id: str = ""
    emoji_globe_id: str = ""

    @field_validator("public_url", "remnawave_base_url", mode="after")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("bot_username", "support_username", "news_channel_username")
    @classmethod
    def strip_at(cls, value: str) -> str:
        normalized = value.removeprefix("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", normalized):
            raise ValueError("Telegram username must contain 5-32 letters, digits or underscores")
        return normalized

    @field_validator("bot_username")
    @classmethod
    def validate_bot_username(cls, value: str) -> str:
        if not value.lower().endswith("bot"):
            raise ValueError("BOT_USERNAME must end with 'bot'")
        return value

    @field_validator("telegram_webhook_secret")
    @classmethod
    def validate_webhook_secret(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        if not set(raw) <= allowed:
            raise ValueError("TELEGRAM_WEBHOOK_SECRET may contain only A-Z, a-z, 0-9, _ and -")
        return value

    @field_validator("encryption_key")
    @classmethod
    def validate_encryption_key(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value().encode())
        except (TypeError, ValueError) as exc:
            raise ValueError("ENCRYPTION_KEY must be a valid Fernet key") from exc
        return value

    @field_validator("database_url")
    @classmethod
    def normalize_database_driver(cls, value: str) -> str:
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+asyncpg://", 1)
        return value

    @model_validator(mode="after")
    def validate_production(self) -> Settings:
        if self.environment == "production":
            if self.bot_mode != "webhook":
                raise ValueError("BOT_MODE=webhook is required in production")
            if not self.public_url.startswith("https://"):
                raise ValueError("PUBLIC_URL must be HTTPS in production")
            if not self.admin_ids:
                raise ValueError("ADMIN_IDS must contain at least one Telegram ID")
        if self.platega_enabled and (not self.platega_merchant_id or not self.platega_secret):
            raise ValueError("PLATEGA_MERCHANT_ID and PLATEGA_SECRET are required")
        if self.platega_enabled and not any(
            (self.platega_sbp_enabled, self.platega_card_enabled, self.platega_crypto_enabled)
        ):
            raise ValueError("Enable at least one PLATEGA payment method")
        if self.wallet_min_topup_rub > self.wallet_max_topup_rub:
            raise ValueError("WALLET_MIN_TOPUP_RUB cannot exceed WALLET_MAX_TOPUP_RUB")
        if not self.stars_enabled and not self.platega_enabled:
            raise ValueError("At least one payment provider must be enabled")
        return self

    @property
    def telegram_webhook_url(self) -> str:
        secret = self.telegram_webhook_secret.get_secret_value()
        return f"{self.public_url}/webhooks/telegram/{secret}"

    @property
    def platega_webhook_url(self) -> str:
        return f"{self.public_url}/webhooks/platega"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
