#!/usr/bin/env bash
# Автодеплой «Арендометра» на сервере.
#
# Запускается systemd-таймером arendometr-autodeploy.timer раз в минуту.
# Если в origin/main появился новый коммит, рабочее дерево сбрасывается на
# него и запускается deploy/deploy.sh (сборка, миграции, перезапуск,
# ожидание /healthz/). .env и Docker-тома не затрагиваются.
#
# Последний успешно выкаченный коммит хранится в STATE_DIR/last-success,
# неудачные попытки повторяются с нарастающей паузой (до раза в час).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRANCH="${DEPLOY_BRANCH:-main}"
STATE_DIR="${AUTODEPLOY_STATE_DIR:-${HOME:-/home/deploy}/.local/state/arendometr-autodeploy}"
LOCK_FILE="/tmp/arendometr-autodeploy.lock"
SUCCESS_FILE="$STATE_DIR/last-success"
FAILURE_FILE="$STATE_DIR/last-failure"

cd "$APP_DIR"
export GIT_TERMINAL_PROMPT=0
mkdir -p "$STATE_DIR"

# Если деплой уже идёт, второй запуск пропускаем.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "Деплой уже выполняется — пропускаю"
    exit 0
fi

git fetch --quiet --prune origin "+refs/heads/${BRANCH}:refs/remotes/origin/${BRANCH}"

remote="$(git rev-parse "refs/remotes/origin/${BRANCH}")"

if [ -f "$SUCCESS_FILE" ] && [ "$(cat "$SUCCESS_FILE")" = "$remote" ]; then
    exit 0
fi

# После неудачной попытки того же коммита ждём: 1, 2, 4, 8, 16, 32 минуты,
# затем не чаще раза в час.
failed_sha=""
failed_epoch=""
failed_count=0
if [ -f "$FAILURE_FILE" ]; then
    read -r failed_sha failed_epoch failed_count < "$FAILURE_FILE" || true
fi
if [ "$failed_sha" = "$remote" ]; then
    delay=60
    for ((attempt = 1; attempt < ${failed_count:-1}; attempt++)); do
        delay=$((delay * 2))
        if [ "$delay" -ge 3600 ]; then
            delay=3600
            break
        fi
    done
    if [ $(( $(date +%s) - ${failed_epoch:-0} )) -lt "$delay" ]; then
        exit 0
    fi
fi

current="$(git rev-parse HEAD)"
if [ "$current" != "$remote" ]; then
    echo "==> Автодеплой $(date -Is): ${current:0:7} → ${remote:0:7}"
    git log --oneline --no-decorate "${current}..${remote}" | sed 's/^/    /'
    git reset --hard --quiet "$remote"
fi

if ./deploy/deploy.sh; then
    printf '%s\n' "$remote" > "$SUCCESS_FILE"
    rm -f "$FAILURE_FILE"
else
    rc=$?
    if [ "$failed_sha" = "$remote" ]; then
        failed_count=$(( ${failed_count:-0} + 1 ))
    else
        failed_count=1
    fi
    printf '%s %s %s\n' "$remote" "$(date +%s)" "$failed_count" > "$FAILURE_FILE"
    echo "!!! Деплой коммита ${remote:0:7} не прошёл (попытка $failed_count), повторю позже" >&2
    exit "$rc"
fi
