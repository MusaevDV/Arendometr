#!/usr/bin/env bash
# Обновление приложения на сервере: сборка, миграции, перезапуск, healthcheck.
# Код на сервер доставляется rsync-ом или git pull-ом, затем запускается этот скрипт.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"

PORT="${APP_PORT:-8020}"
if [ -f .env ]; then
    # shellcheck disable=SC1091
    set -a; . ./.env; set +a
    PORT="${APP_PORT:-$PORT}"
fi

echo "==> arendometr deploy $(date -Is)"
docker compose -f docker-compose.prod.yml --env-file .env up -d --build --remove-orphans

echo "==> ждём /healthz/ на 127.0.0.1:${PORT}"
for _ in $(seq 1 60); do
    # Именно 200: 301 от SSL-редиректа не должен считаться успехом, иначе
    # Docker healthcheck контейнера web будет помечать его unhealthy.
    code="$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/healthz/" 2>/dev/null || true)"
    if [ "$code" = "200" ]; then
        echo "==> OK: http://127.0.0.1:${PORT}/healthz/"
        docker compose -f docker-compose.prod.yml --env-file .env ps
        exit 0
    fi
    sleep 3
done

echo "!!! healthcheck не прошёл" >&2
docker compose -f docker-compose.prod.yml --env-file .env ps >&2 || true
docker compose -f docker-compose.prod.yml --env-file .env logs --tail=80 web >&2 || true
exit 1
