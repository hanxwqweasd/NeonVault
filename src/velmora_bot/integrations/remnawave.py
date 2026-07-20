from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx


class RemnawaveError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RemnawaveUser:
    uuid: str
    subscription_url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class RemnawaveUsage:
    used_traffic_bytes: int
    lifetime_used_traffic_bytes: int
    online_at: datetime | None


@dataclass(frozen=True, slots=True)
class RemnawaveDevice:
    hwid: str
    platform: str | None
    device_model: str | None
    created_at: datetime | None


class RemnawaveClient:
    """Small anti-corruption layer around the Remnawave REST API.

    All wire-format assumptions stay in this module, so panel upgrades do not
    leak into payment or Telegram code.
    """

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        internal_squad_uuid: str,
        timeout_seconds: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._internal_squad_uuid = internal_squad_uuid
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=self._headers,
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=False,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def health(self) -> bool:
        try:
            response = await self._client.get("/api/users", params={"size": 1})
            return response.is_success
        except httpx.HTTPError:
            return False

    async def create_user(
        self,
        *,
        username: str,
        telegram_id: int,
        expires_at: datetime,
        traffic_limit_gb: int,
        device_limit: int,
    ) -> RemnawaveUser:
        body = {
            "username": username,
            "status": "ACTIVE",
            "trafficLimitBytes": traffic_limit_gb * 1024**3,
            "trafficLimitStrategy": "NO_RESET",
            "expireAt": expires_at.isoformat(),
            "telegramId": telegram_id,
            "hwidDeviceLimit": device_limit,
            "activeInternalSquads": [self._internal_squad_uuid],
        }
        data = await self._request("POST", "/api/users", json=body)
        return self._parse_user(data, fallback_expiry=expires_at)

    async def get_user_by_username(self, username: str) -> RemnawaveUser | None:
        """Recover a user after an ambiguous create timeout or worker restart."""
        path = f"/api/users/by-username/{quote(username, safe='')}"
        try:
            response = await self._client.get(path, headers=self._headers)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RemnawaveError(f"Remnawave GET {path} failed") from exc
        if not isinstance(payload, dict):
            raise RemnawaveError("Remnawave returned an unexpected response")
        data = payload.get("response", payload)
        if not isinstance(data, dict):
            raise RemnawaveError("Remnawave response wrapper is invalid")
        return self._parse_user(data, fallback_expiry=datetime.now(UTC))

    async def update_user(
        self,
        *,
        user_uuid: str,
        expires_at: datetime,
        traffic_limit_gb: int,
        device_limit: int,
    ) -> RemnawaveUser:
        body = {
            "uuid": user_uuid,
            "status": "ACTIVE",
            "expireAt": expires_at.isoformat(),
            "trafficLimitBytes": traffic_limit_gb * 1024**3,
            "trafficLimitStrategy": "NO_RESET",
            "hwidDeviceLimit": device_limit,
            "activeInternalSquads": [self._internal_squad_uuid],
        }
        data = await self._request("PATCH", "/api/users", json=body)
        return self._parse_user(data, fallback_expiry=expires_at)

    async def get_usage(self, user_uuid: str) -> RemnawaveUsage:
        data = await self._request("GET", f"/api/users/{quote(user_uuid, safe='')}")
        traffic = data.get("userTraffic", {})
        if not isinstance(traffic, dict):
            traffic = {}
        return RemnawaveUsage(
            used_traffic_bytes=int(traffic.get("usedTrafficBytes") or 0),
            lifetime_used_traffic_bytes=int(traffic.get("lifetimeUsedTrafficBytes") or 0),
            online_at=self._parse_datetime(traffic.get("onlineAt")),
        )

    async def get_devices(self, user_uuid: str) -> list[RemnawaveDevice]:
        data = await self._request("GET", f"/api/hwid/devices/{quote(user_uuid, safe='')}")
        raw_devices = data.get("devices", [])
        if not isinstance(raw_devices, list):
            return []
        devices: list[RemnawaveDevice] = []
        for item in raw_devices:
            if not isinstance(item, dict) or not item.get("hwid"):
                continue
            devices.append(
                RemnawaveDevice(
                    hwid=str(item["hwid"]),
                    platform=str(item["platform"]) if item.get("platform") else None,
                    device_model=(str(item["deviceModel"]) if item.get("deviceModel") else None),
                    created_at=self._parse_datetime(item.get("createdAt")),
                )
            )
        return devices

    async def delete_all_devices(self, user_uuid: str) -> None:
        await self._request(
            "POST",
            "/api/hwid/devices/delete-all",
            json={"userUuid": user_uuid},
        )

    async def delete_device(self, user_uuid: str, hwid: str) -> None:
        await self._request(
            "POST",
            "/api/hwid/devices/delete",
            json={"userUuid": user_uuid, "hwid": hwid},
        )

    async def disable_user(self, user_uuid: str) -> None:
        await self._request(
            "PATCH",
            "/api/users",
            json={"uuid": user_uuid, "status": "DISABLED"},
        )

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            extra_headers = kwargs.pop("headers", {})
            response = await self._client.request(
                method,
                path,
                headers={**self._headers, **extra_headers},
                **kwargs,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RemnawaveError(f"Remnawave {method} {path} failed") from exc
        if not isinstance(payload, dict):
            raise RemnawaveError("Remnawave returned an unexpected response")
        data = payload.get("response", payload)
        if not isinstance(data, dict):
            raise RemnawaveError("Remnawave response wrapper is invalid")
        return data

    @staticmethod
    def _parse_user(data: dict[str, Any], *, fallback_expiry: datetime) -> RemnawaveUser:
        user_uuid = str(data.get("uuid") or data.get("id") or "")
        subscription_url = str(
            data.get("subscriptionUrl")
            or data.get("subscription_url")
            or data.get("subscriptionLink")
            or ""
        )
        raw_expiry = data.get("expireAt") or data.get("expiresAt")
        expires_at = fallback_expiry
        if isinstance(raw_expiry, str):
            try:
                expires_at = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
            except ValueError:
                pass
        if not user_uuid or not subscription_url:
            raise RemnawaveError("Remnawave did not return uuid/subscriptionUrl")
        return RemnawaveUser(user_uuid, subscription_url, expires_at)

    @staticmethod
    def _parse_datetime(value: object) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
