from datetime import UTC, datetime, timedelta
from uuid import uuid4

from velmora_bot.bot.callbacks import (
    AdminPlanCallback,
    DeviceCallback,
    PayCallback,
    PlanCallback,
    WalletCallback,
)
from velmora_bot.bot.keyboards import subscription_copy_button
from velmora_bot.bot.texts import home_text
from velmora_bot.bot.user import format_bytes, parse_start_payload, parse_topup_amount
from velmora_bot.domain import SubscriptionStatus
from velmora_bot.security import hash_token, make_referral_code
from velmora_bot.services.promotions import PromoQuote
from velmora_bot.services.subscriptions import AccessView, device_key


class FakeEmoji:
    @staticmethod
    def html(_: str) -> str:
        return "🛡"


def test_referral_code_is_stable_and_user_specific() -> None:
    first = make_referral_code(123456, "secret")

    assert first == make_referral_code(123456, "secret")
    assert first != make_referral_code(654321, "secret")
    assert len(first) == 10


def test_gift_tokens_are_stored_as_hashes() -> None:
    assert hash_token("gift-token") != "gift-token"
    assert hash_token("gift-token") == hash_token("gift-token")


def test_start_payload_distinguishes_referral_and_gift() -> None:
    assert parse_start_payload("ref_ab12") == ("AB12", None)
    assert parse_start_payload("gift_safe-token") == (None, "safe-token")
    assert parse_start_payload("unknown") == (None, None)


def test_promo_quote_exposes_each_provider_discount() -> None:
    quote = PromoQuote(
        promo_code_id=uuid4(),
        code="WELCOME",
        original_rub_minor=15_000,
        effective_rub_minor=12_000,
        original_xtr=150,
        effective_xtr=120,
        bonus_days=5,
    )

    assert quote.rub_discount_minor == 3_000
    assert quote.xtr_discount == 30


def test_checkout_callbacks_fit_telegram_limit() -> None:
    plan_id = str(uuid4())

    assert len(PlanCallback(plan_id=plan_id, purpose="subscription").pack()) <= 64
    assert (
        len(PayCallback(provider="platega", plan_id=plan_id, purpose="subscription").pack()) <= 64
    )
    assert len(PayCallback(provider="wallet", plan_id=plan_id, purpose="subscription").pack()) <= 64
    for provider in ("sbp", "card", "crypto"):
        assert (
            len(PayCallback(provider=provider, plan_id=plan_id, purpose="subscription").pack())
            <= 64
        )
    assert len(WalletCallback(action="check", value=plan_id).pack()) <= 64
    assert len(DeviceCallback(action="delete", device_key=device_key("secret-hwid")).pack()) <= 64
    assert len(AdminPlanCallback(action="stars_down", plan_id=plan_id).pack()) <= 64


def test_traffic_formatter_is_compact() -> None:
    assert format_bytes(1024**3) == "1.00 ГБ"


def test_custom_topup_amount_accepts_commas_and_kopecks() -> None:
    assert parse_topup_amount(" 1 250,50 ") == 125_050


def test_custom_topup_amount_rejects_invalid_precision() -> None:
    try:
        parse_topup_amount("100.001")
    except ValueError as exc:
        assert "двух знаков" in str(exc)
    else:
        raise AssertionError("Invalid top-up precision was accepted")


def test_device_key_is_stable_and_does_not_expose_hwid() -> None:
    key = device_key("very-sensitive-device-hwid")

    assert key == device_key("very-sensitive-device-hwid")
    assert len(key) == 12
    assert "sensitive" not in key


def test_subscription_url_is_monospace_and_copyable() -> None:
    url = "https://sub.example/connect?token=a&client=telegram"
    access = AccessView(
        status=SubscriptionStatus.ACTIVE,
        expires_at=datetime.now(UTC) + timedelta(days=30),
        device_limit=3,
        traffic_limit_gb=0,
        subscription_url=url,
    )

    text = home_text(first_name="Felix", access=access, emoji=FakeEmoji())  # type: ignore[arg-type]
    button = subscription_copy_button(url)

    assert "<code>https://sub.example/connect?token=a&amp;client=telegram</code>" in text
    assert button.copy_text is not None
    assert button.copy_text.text == url
