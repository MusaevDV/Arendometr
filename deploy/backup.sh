#!/usr/bin/env bash
# Ежедневный бэкап PostgreSQL и media «Арендометра».
# Запуск: deploy/backup.sh (обычно из cron на сервере).
set -euo pipefail
umask 077

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/home/deploy/backups/arendometr}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
cd "$APP_DIR"

# shellcheck disable=SC1091
set -a; . ./.env; set +a

mkdir -p "$BACKUP_DIR"
ts="$(date -u +%Y%m%dT%H%M%SZ)"

echo "==> backup db $ts"
docker compose -f docker-compose.prod.yml --env-file .env exec -T db \
    pg_dump --no-owner --clean --if-exists -U "$POSTGRES_USER" "$POSTGRES_DB" \
    | gzip -9 > "$BACKUP_DIR/db-$ts.sql.gz"

echo "==> backup media $ts"
docker compose -f docker-compose.prod.yml --env-file .env exec -T web \
    tar -C /app/media -czf - . > "$BACKUP_DIR/media-$ts.tar.gz"

echo "==> retention ${RETENTION_DAYS}d"
find "$BACKUP_DIR" -type f \( -name 'db-*.sql.gz' -o -name 'media-*.tar.gz' \) \
    -mtime "+$RETENTION_DAYS" -print -delete

ls -lh "$BACKUP_DIR" | tail -10
