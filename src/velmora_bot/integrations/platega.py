from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx

from velmora_bot.domain import Checkout
from velmora_bot.security import constant_time_equal


class PlategaError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class VerifiedTransaction:
    transaction_id: str
    status: str
    amount_minor: int
    currency: str
    raw: dict[str, Any]


class PlategaClient:
    def __init__(
        self,
        *,
        base_url: str,
        merchant_id: str,
        secret: str,
        payment_method: int,
        success_url: str,
        failed_url: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._merchant_id = merchant_id
        self._secret = secret
        self._payment_method = payment_method
        self._success_url = success_url
        self._failed_url = failed_url
        self._headers = {
            "X-MerchantId": merchant_id,
            "X-Secret": secret,
            "Accept": "application/json",
        }
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=self._headers,
            timeout=httpx.Timeout(20),
            trust_env=False,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def authenticate_callback(self, merchant_id: str, secret: str) -> bool:
        return constant_time_equal(self._merchant_id, merchant_id) and constant_time_equal(
            self._secret, secret
        )

    async def create_checkout(
        self,
        *,
        payment_id: UUID,
        telegram_id: int,
        telegram_username: str | None,
        amount_minor: int,
        currency: str,
        description: str,
        payment_method: int | None = None,
    ) -> Checkout:
        amount = Decimal(amount_minor) / Decimal(100)
        numeric_amount: int | float = int(amount) if amount == int(amount) else float(amount)
        body = {
            "paymentMethod": payment_method or self._payment_method,
            "paymentDetails": {"amount": numeric_amount, "currency": currency},
            "description": description,
            "return": self._success_url,
            "failedUrl": self._failed_url,
            "payload": str(payment_id),
            "metadata": {
                "userId": str(telegram_id),
                "userName": f"@{telegram_username}" if telegram_username else str(telegram_id),
            },
        }
        data = await self._request("POST", "/transaction/process", json=body)
        transaction_id = str(data.get("transactionId") or "")
        redirect = str(data.get("redirect") or "")
        if not transaction_id or not redirect:
            raise PlategaError("Platega response has no transactionId/redirect")
        return Checkout(
            provider_payment_id=transaction_id,
            url=redirect,
            expires_in_seconds=self._parse_expires_in(data.get("expiresIn")),
        )

    async def verify_transaction(
        self,
        transaction_id: str,
        *,
        expected_amount_minor: int,
        expected_currency: str,
    ) -> VerifiedTransaction:
        data = await self._request("GET", f"/transaction/{transaction_id}")
        details = data.get("paymentDetails") or {}
        if not isinstance(details, dict):
            raise PlategaError("Platega paymentDetails is invalid")
        amount_minor = int(Decimal(str(details.get("amount", 0))) * 100)
        currency = str(details.get("currency", "")).upper()
        if amount_minor != expected_amount_minor or currency != expected_currency.upper():
            raise PlategaError("Platega amount or currency mismatch")
        return VerifiedTransaction(
            transaction_id=transaction_id,
            status=str(data.get("status", "")).upper(),
            amount_minor=amount_minor,
            currency=currency,
            raw=data,
        )

    @staticmethod
    def _parse_expires_in(value: object) -> int:
        if not isinstance(value, str):
            return 900
        try:
            hours, minutes, seconds = (int(part) for part in value.split(":"))
        except (TypeError, ValueError):
            return 900
        total = hours * 3600 + minutes * 60 + seconds
        return max(60, min(total, 86_400))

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
            raise PlategaError(f"Platega {method} {path} failed") from exc
        if not isinstance(payload, dict):
            raise PlategaError("Platega returned an unexpected response")
        return payload
