#!/usr/bin/env bash
# Автодеплой «Арендометра» на сервере.
#
# Запускается systemd-таймером arendometr-autodeploy.timer раз в минуту.
# Если в origin/main появился новый коммит, рабочее дерево сбрасывается на
# него и запускается deploy/deploy.sh (сборка, миграции, перезапуск,
# ожидание /healthz/). .env и Docker-тома не затрагиваются.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRANCH="${DEPLOY_BRANCH:-main}"
LOCK_FILE="/tmp/arendometr-autodeploy.lock"

cd "$APP_DIR"
export GIT_TERMINAL_PROMPT=0

# Если деплой уже идёт, второй запуск пропускаем.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "Деплой уже выполняется — пропускаю"
    exit 0
fi

git fetch --quiet --prune origin "+refs/heads/${BRANCH}:refs/remotes/origin/${BRANCH}"

remote="$(git rev-parse "refs/remotes/origin/${BRANCH}")"
local="$(git rev-parse HEAD)"

if [ "$local" = "$remote" ]; then
    exit 0
fi

echo "==> Автодеплой $(date -Is): ${local:0:7} → ${remote:0:7}"
git log --oneline --no-decorate "${local}..${remote}" | sed 's/^/    /'
git reset --hard --quiet "$remote"
./deploy/deploy.sh
