from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from velmora_bot.http_utils import limited_json


def make_request(body: bytes, *, declared_length: int | None = None) -> Request:
    headers = []
    if declared_length is not None:
        headers.append((b"content-length", str(declared_length).encode()))
    delivered = False

    async def receive() -> dict[str, object]:
        nonlocal delivered
        if delivered:
            return {"type": "http.request", "body": b"", "more_body": False}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/webhook",
            "headers": headers,
        },
        receive,
    )


@pytest.mark.asyncio
async def test_limited_json_parses_small_payload() -> None:
    request = make_request(b'{"id": "tx-1"}', declared_length=14)

    assert await limited_json(request, max_bytes=128) == {"id": "tx-1"}


@pytest.mark.asyncio
async def test_limited_json_rejects_oversized_declared_body() -> None:
    request = make_request(b"{}", declared_length=129)

    with pytest.raises(HTTPException) as error:
        await limited_json(request, max_bytes=128)

    assert error.value.status_code == 413
