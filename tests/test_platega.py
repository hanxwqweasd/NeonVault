from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from velmora_bot.integrations.platega import PlategaClient, PlategaError


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.asyncio
async def test_create_checkout_uses_current_platega_contract() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-MerchantId"] == "merchant"
        assert request.headers["X-Secret"] == "secret"
        body = json.loads(request.content)
        assert body["paymentDetails"] == {"amount": 150, "currency": "RUB"}
        assert body["metadata"]["userId"] == "42"
        return httpx.Response(
            200,
            json={"transactionId": "tx-1", "redirect": "https://pay.example/tx-1"},
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://app.platega.io"
    )
    client = PlategaClient(
        base_url="https://app.platega.io",
        merchant_id="merchant",
        secret="secret",
        payment_method=2,
        success_url="https://t.me/bot",
        failed_url="https://t.me/bot",
        client=http,
    )

    checkout = await client.create_checkout(
        payment_id=uuid4(),
        telegram_id=42,
        telegram_username="felix",
        amount_minor=15_000,
        currency="RUB",
        description="Velmora VPN",
    )

    assert checkout.provider_payment_id == "tx-1"
    assert checkout.url == "https://pay.example/tx-1"
    assert checkout.expires_in_seconds == 900
    await http.aclose()


@pytest.mark.asyncio
async def test_create_checkout_can_select_method_and_parse_expiry() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["paymentMethod"] == 13
        return httpx.Response(
            200,
            json={
                "transactionId": "tx-crypto",
                "redirect": "https://pay.example/crypto",
                "expiresIn": "00:20:30",
            },
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://app.platega.io"
    )
    client = PlategaClient(
        base_url="https://app.platega.io",
        merchant_id="merchant",
        secret="secret",
        payment_method=2,
        success_url="https://t.me/bot",
        failed_url="https://t.me/bot",
        client=http,
    )

    checkout = await client.create_checkout(
        payment_id=uuid4(),
        telegram_id=42,
        telegram_username=None,
        amount_minor=50_000,
        currency="RUB",
        description="Velmora Wallet",
        payment_method=13,
    )

    assert checkout.provider_payment_id == "tx-crypto"
    assert checkout.expires_in_seconds == 1_230
    await http.aclose()


@pytest.mark.asyncio
async def test_verify_transaction_rejects_amount_substitution() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "tx-1",
                "status": "CONFIRMED",
                "paymentDetails": {"amount": 1, "currency": "RUB"},
            },
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://app.platega.io"
    )
    client = PlategaClient(
        base_url="https://app.platega.io",
        merchant_id="merchant",
        secret="secret",
        payment_method=2,
        success_url="https://t.me/bot",
        failed_url="https://t.me/bot",
        client=http,
    )

    with pytest.raises(PlategaError, match="amount or currency mismatch"):
        await client.verify_transaction(
            "tx-1", expected_amount_minor=15_000, expected_currency="RUB"
        )
    await http.aclose()


def test_callback_authentication_is_exact() -> None:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
        base_url="https://app.platega.io",
    )
    client = PlategaClient(
        base_url="https://app.platega.io",
        merchant_id="merchant",
        secret="secret",
        payment_method=2,
        success_url="https://t.me/bot",
        failed_url="https://t.me/bot",
        client=http,
    )
    assert client.authenticate_callback("merchant", "secret")
    assert not client.authenticate_callback("merchant", "wrong")
