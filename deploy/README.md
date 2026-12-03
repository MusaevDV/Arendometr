# Деплой «Арендометра» на VPS

Сервер: `72.56.38.107` (Ubuntu 24.04, host-nginx, Docker).
Приложение: `https://arendometr.patritex.ru` → nginx → `127.0.0.1:8020` → gunicorn.
Данные: PostgreSQL 17 в контейнере `db`, media — в volume `arendometr_media`.
Планировщик начислений и MAX-бот — отдельные контейнеры.

## Раскладка

```
/home/deploy/apps/arendometr/    код, .env, docker-compose.prod.yml
/etc/nginx/sites-enabled/arendometr.patritex.ru.conf
/etc/letsencrypt/live/arendometr.patritex.ru/
/home/deploy/backups/arendometr/ ежедневные дампы БД и media
```

## Что нужно один раз

1. **DNS**: A-запись `arendometr.patritex.ru → 72.56.38.107` (Timeweb).
   Проверка: `dig +short arendometr.patritex.ru`.
2. **Секреты** в `/home/deploy/apps/arendometr/.env` (шаблон —
   `deploy/env.production.example`). Файл должен быть `chmod 600`.
3. **Первичный HTTP-конфиг nginx**:
   ```bash
   cp deploy/nginx/arendometr.patritex.ru.http.conf \
      /etc/nginx/sites-available/arendometr.patritex.ru.conf
   ln -sf /etc/nginx/sites-available/arendometr.patritex.ru.conf \
      /etc/nginx/sites-enabled/arendometr.patritex.ru.conf
   nginx -t && systemctl reload nginx
   ```
4. **TLS** (после появления DNS):
   ```bash
   certbot certonly --webroot -w /var/www/html \
     -d arendometr.patritex.ru --non-interactive --agree-tos --keep-until-expiring
   cp deploy/nginx/arendometr.patritex.ru.conf \
      /etc/nginx/sites-available/arendometr.patritex.ru.conf
   nginx -t && systemctl reload nginx
   ```
   Автопродление уже включено системным `certbot.timer`.
5. **Включить HTTPS-флаги** в `.env` и перезапустить web:
   ```bash
   DJANGO_SECURE_SSL_REDIRECT=1
   DJANGO_SECURE_COOKIES=1
   DJANGO_SECURE_HSTS_SECONDS=31536000
   DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS=1
   docker compose -f docker-compose.prod.yml --env-file .env up -d web
   ```

## Обновление кода

С Mac:

```bash
rsync -avz --delete --exclude .git --exclude .venv --exclude .env \
  --exclude db.sqlite3 --exclude media --exclude staticfiles \
  ./ root@72.56.38.107:/home/deploy/apps/arendometr/
ssh root@72.56.38.107 /home/deploy/apps/arendometr/deploy/deploy.sh
```

`--delete` не трогает `.env`, БД и media: они исключены. Миграции выполняет
контейнер `web` при старте.

## Бэкапы

```bash
# разово
/home/deploy/apps/arendometr/deploy/backup.sh

# cron (файл /etc/cron.d/arendometr-backup)
30 0 * * * root /home/deploy/apps/arendometr/deploy/backup.sh >> /var/log/arendometr-backup.log 2>&1
```

Восстановление БД:

```bash
gunzip -c /home/deploy/backups/arendometr/db-YYYY....sql.gz \
  | docker compose -f docker-compose.prod.yml --env-file .env exec -T db \
      psql -U arendometr -d arendometr
```

Media:

```bash
docker compose -f docker-compose.prod.yml --env-file .env exec -T web \
  tar -C /app/media -xzf - < media-YYYY....tar.gz
```

## Диагностика

```bash
docker compose -f docker-compose.prod.yml --env-file .env ps
docker compose -f docker-compose.prod.yml --env-file .env logs -f web
docker compose -f docker-compose.prod.yml --env-file .env logs -f scheduler
docker compose -f docker-compose.prod.yml --env-file .env logs -f bot
curl -fsS https://arendometr.patritex.ru/healthz/
```
