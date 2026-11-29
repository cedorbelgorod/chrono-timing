#!/usr/bin/env bash
# Установка серверной части «Хронометраж» (Linux/Docker) с hrono.cedor.ru.
# Использование: bash install.sh [каталог_установки]
set -euo pipefail

DIR="${1:-/opt/chrono}"
MANIFEST="${CHRONO_UPDATE_URL:-https://hrono.cedor.ru/releases/latest.json}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Каталог установки: $DIR"
mkdir -p "$DIR"
curl -fsSL "$MANIFEST" -o "$TMP/latest.json"

read -r URL SHA < <(python3 - "$TMP/latest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding='utf-8'))
d = m['docker']
print(d['url'], d.get('sha256', ''))
PY
)
[ -n "$URL" ] || { echo "В манифесте нет ссылки на Docker-пакет" >&2; exit 1; }

echo "Скачиваю $URL ..."
curl -fsSL "$URL" -o "$TMP/chrono.tar.gz"
if [ -n "$SHA" ]; then
    echo "$SHA  $TMP/chrono.tar.gz" | sha256sum -c -
fi

tar -xzf "$TMP/chrono.tar.gz" -C "$DIR"
if [ ! -f "$DIR/docker-compose.yml" ] && [ -f "$DIR/docker-compose.hrono.example.yml" ]; then
    cp "$DIR/docker-compose.hrono.example.yml" "$DIR/docker-compose.yml"
fi
if [ ! -f "$DIR/.env" ]; then
    SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    printf 'CHRONO_SECRET_KEY=%s\nCHRONO_USER=admin\nCHRONO_PASS=admin\n' "$SECRET" > "$DIR/.env"
    echo "Создан $DIR/.env — смените пароль администратора."
fi

cd "$DIR"
docker compose up -d --build
echo "Готово. Откройте http://127.0.0.1:5000"
