#!/usr/bin/env bash
# Apply migrations, then start the server.  Usage: ./run.sh [port]
set -e
cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a
alembic upgrade head
exec uvicorn app.main:app --host 127.0.0.1 --port "${1:-8010}" --proxy-headers --forwarded-allow-ips="127.0.0.1"
