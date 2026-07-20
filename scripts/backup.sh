#!/bin/sh
set -eu

umask 077
backup_dir="${1:-./backups}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
destination="${backup_dir}/velmora-${timestamp}.dump"

mkdir -p "$backup_dir"
docker compose exec -T postgres pg_dump \
  --username velmora \
  --dbname velmora \
  --format=custom \
  --no-owner \
  --no-acl >"$destination"

if [ ! -s "$destination" ]; then
  echo "Backup is empty: $destination" >&2
  exit 1
fi

docker compose exec -T postgres pg_restore --list <"$destination" >/dev/null
echo "$destination"
