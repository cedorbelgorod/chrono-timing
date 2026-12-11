#!/usr/bin/env bash
# Host-side агент обновления Docker-установки «Хронометраж».
# Приложение пишет /data/update-request.json и /data/update-package.tar.gz,
# агент пересобирает compose и пишет /data/update-result.json.
set -uo pipefail

APP_DIR="${APP_DIR:-/opt/chrono-test}"
DATA_DIR="${DATA_DIR:-/opt/chrono-test-data}"
LOG="${DATA_DIR}/update-agent.log"
REQ="${DATA_DIR}/update-request.json"
PKG="${DATA_DIR}/update-package.tar.gz"
RES="${DATA_DIR}/update-result.json"

mkdir -p "$DATA_DIR"
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

write_result() {
    python3 - "$RES" "$1" "$2" "${3:-}" <<'PY'
import json, sys
path, ok, message, version = sys.argv[1], sys.argv[2] == '1', sys.argv[3], sys.argv[4]
with open(path + '.tmp', 'w', encoding='utf-8') as f:
    json.dump({'ok': ok, 'pending': False, 'message': message, 'version': version}, f,
              ensure_ascii=False, indent=2)
import os
os.replace(path + '.tmp', path)
PY
}

log "agent started APP_DIR=$APP_DIR DATA_DIR=$DATA_DIR"
while true; do
    if [ -f "$REQ" ] && [ -f "$PKG" ]; then
        mv "$REQ" "$REQ.processing"
        VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("version", ""))' "$REQ.processing" 2>/dev/null || true)"
        log "request $VERSION"
        TMP="$(mktemp -d)"
        [ -f "$APP_DIR/docker-compose.yml" ] && cp "$APP_DIR/docker-compose.yml" "$TMP/compose.yml"
        [ -f "$APP_DIR/.env" ] && cp "$APP_DIR/.env" "$TMP/env"
        if tar -xzf "$PKG" -C "$APP_DIR" >> "$LOG" 2>&1; then
            [ -f "$TMP/compose.yml" ] && cp "$TMP/compose.yml" "$APP_DIR/docker-compose.yml"
            [ -f "$TMP/env" ] && cp "$TMP/env" "$APP_DIR/.env"
            if (cd "$APP_DIR" && docker compose up -d --build) >> "$LOG" 2>&1; then
                write_result 1 "Обновление установлено" "$VERSION"
                log "updated $VERSION"
            else
                write_result 0 "docker compose завершился с ошибкой" "$VERSION"
                log "compose failed $VERSION"
            fi
        else
            write_result 0 "Не удалось распаковать пакет" "$VERSION"
            log "extract failed $VERSION"
        fi
        rm -rf "$TMP" "$PKG" "$REQ.processing"
    fi
    sleep 2
done
