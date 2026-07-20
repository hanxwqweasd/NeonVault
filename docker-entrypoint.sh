#!/bin/sh
set -eu

alembic upgrade head
exec uvicorn velmora_bot.app:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers --forwarded-allow-ips="*"

