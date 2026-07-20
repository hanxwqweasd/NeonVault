from datetime import UTC, datetime
from uuid import uuid4

from velmora_bot.domain import (
    calculate_target_expiry,
    merge_entitlement,
    parse_invoice_payload,
    plan_invoice_payload,
)


def test_expiry_starts_from_current_subscription() -> None:
    now = datetime(2026, 7, 1, tzinfo=UTC)
    current = datetime(2026, 7, 20, tzinfo=UTC)

    result = calculate_target_expiry(current, 30, now=now)

    assert result == datetime(2026, 8, 19, tzinfo=UTC)


def test_expiry_starts_from_now_when_subscription_expired() -> None:
    now = datetime(2026, 7, 19, tzinfo=UTC)
    expired = datetime(2026, 7, 1, tzinfo=UTC)

    result = calculate_target_expiry(expired, 30, now=now)

    assert result == datetime(2026, 8, 18, tzinfo=UTC)


def test_invoice_payload_round_trip() -> None:
    payment_id = uuid4()
    assert parse_invoice_payload(plan_invoice_payload(payment_id)) == payment_id


def test_entitlement_merge_never_shortens_or_downgrades_access() -> None:
    current = datetime(2026, 9, 1, tzinfo=UTC)
    target = datetime(2026, 8, 1, tzinfo=UTC)

    result = merge_entitlement(
        target_expires_at=target,
        target_device_limit=3,
        target_traffic_limit_gb=50,
        current_expires_at=current,
        current_device_limit=5,
        current_traffic_limit_gb=0,
    )

    assert result.expires_at == current
    assert result.device_limit == 5
    assert result.traffic_limit_gb == 0
