from __future__ import annotations

from typing import Any

import orjson
from fastapi import HTTPException, Request, status


async def limited_json(request: Request, *, max_bytes: int) -> Any:
    raw_length = request.headers.get("content-length")
    if raw_length:
        try:
            if int(raw_length) > max_bytes:
                raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST) from exc
    body = await request.body()
    if len(body) > max_bytes:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE)
    try:
        return orjson.loads(body)
    except orjson.JSONDecodeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST) from exc
