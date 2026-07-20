from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from velmora_bot.integrations.remnawave import RemnawaveClient


@pytest.mark.asyncio
async def test_get_user_by_username_uses_official_endpoint() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/users/by-username/vm_42"
        assert request.headers["Authorization"] == "Bearer token"
        return httpx.Response(
            200,
            json={
                "response": {
                    "uuid": "user-uuid",
                    "subscriptionUrl": "https://sub.example/user",
                    "expireAt": "2026-09-01T00:00:00Z",
                }
            },
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://panel.example.com"
    )
    client = RemnawaveClient(
        base_url="https://panel.example.com",
        token="token",
        internal_squad_uuid="squad",
        client=http,
    )

    user = await client.get_user_by_username("vm_42")

    assert user is not None
    assert user.uuid == "user-uuid"
    assert user.subscription_url == "https://sub.example/user"
    assert user.expires_at == datetime(2026, 9, 1, tzinfo=UTC)
    await http.aclose()


@pytest.mark.asyncio
async def test_get_user_by_username_returns_none_for_missing_user() -> None:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(404)),
        base_url="https://panel.example.com",
    )
    client = RemnawaveClient(
        base_url="https://panel.example.com",
        token="token",
        internal_squad_uuid="squad",
        client=http,
    )

    assert await client.get_user_by_username("missing") is None
    await http.aclose()


@pytest.mark.asyncio
async def test_usage_and_hwid_devices_use_current_remnawave_endpoints() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/users/user-uuid":
            return httpx.Response(
                200,
                json={
                    "response": {
                        "userTraffic": {
                            "usedTrafficBytes": 1_073_741_824,
                            "lifetimeUsedTrafficBytes": 2_147_483_648,
                            "onlineAt": "2026-07-20T10:00:00Z",
                        }
                    }
                },
            )
        if request.url.path == "/api/hwid/devices/user-uuid":
            return httpx.Response(
                200,
                json={
                    "response": {
                        "total": 1,
                        "devices": [
                            {
                                "hwid": "device-hwid",
                                "platform": "iOS",
                                "deviceModel": "iPhone",
                                "createdAt": "2026-07-19T08:00:00Z",
                            }
                        ],
                    }
                },
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://panel.example.com"
    )
    client = RemnawaveClient(
        base_url="https://panel.example.com",
        token="token",
        internal_squad_uuid="squad",
        client=http,
    )

    usage = await client.get_usage("user-uuid")
    devices = await client.get_devices("user-uuid")

    assert usage.used_traffic_bytes == 1_073_741_824
    assert usage.online_at == datetime(2026, 7, 20, 10, tzinfo=UTC)
    assert devices[0].platform == "iOS"
    assert devices[0].device_model == "iPhone"
    await http.aclose()


@pytest.mark.asyncio
async def test_delete_all_devices_requires_post_body() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/hwid/devices/delete-all"
        assert request.content == b'{"userUuid":"user-uuid"}'
        return httpx.Response(200, json={"response": {"total": 0, "devices": []}})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://panel.example.com"
    )
    client = RemnawaveClient(
        base_url="https://panel.example.com",
        token="token",
        internal_squad_uuid="squad",
        client=http,
    )

    await client.delete_all_devices("user-uuid")
    await http.aclose()


@pytest.mark.asyncio
async def test_delete_one_device_uses_official_hwid_contract() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/hwid/devices/delete"
        assert request.content == b'{"userUuid":"user-uuid","hwid":"device-hwid"}'
        return httpx.Response(200, json={"response": {"total": 0, "devices": []}})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://panel.example.com"
    )
    client = RemnawaveClient(
        base_url="https://panel.example.com",
        token="token",
        internal_squad_uuid="squad",
        client=http,
    )

    await client.delete_device("user-uuid", "device-hwid")
    await http.aclose()
