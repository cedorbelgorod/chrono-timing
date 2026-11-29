#!/usr/bin/env bash
# Обновление серверной части «Хронометраж» (Linux/Docker) с hrono.cedor.ru.
# Использование: bash update.sh [каталог_установки]
set -euo pipefail

DIR="${1:-/opt/chrono}"
MANIFEST="${CHRONO_UPDATE_URL:-https://hrono.cedor.ru/releases/latest.json}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if [ ! -d "$DIR" ]; then
    echo "Каталог $DIR не найден — сначала выполните install.sh" >&2
    exit 1
fi

echo "Проверяю $MANIFEST ..."
curl -fsSL "$MANIFEST" -o "$TMP/latest.json"
read -r VERSION URL SHA < <(python3 - "$TMP/latest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding='utf-8'))
d = m['docker']
print(m.get('version', ''), d['url'], d.get('sha256', ''))
PY
)
[ -n "$URL" ] || { echo "В манифесте нет ссылки на Docker-пакет" >&2; exit 1; }
echo "Доступная версия: $VERSION"

echo "Скачиваю $URL ..."
curl -fsSL "$URL" -o "$TMP/chrono.tar.gz"
if [ -n "$SHA" ]; then
    echo "$SHA  $TMP/chrono.tar.gz" | sha256sum -c -
fi

# сохраняем локальную конфигурацию, чтобы обновление её не перезаписало
[ -f "$DIR/docker-compose.yml" ] && cp "$DIR/docker-compose.yml" "$TMP/compose.yml"
[ -f "$DIR/.env" ] && cp "$DIR/.env" "$TMP/env"

tar -xzf "$TMP/chrono.tar.gz" -C "$DIR"

[ -f "$TMP/compose.yml" ] && cp "$TMP/compose.yml" "$DIR/docker-compose.yml"
[ -f "$TMP/env" ] && cp "$TMP/env" "$DIR/.env"

cd "$DIR"
docker compose up -d --build
echo "Готово. Версия $VERSION установлена, данные сохранены."
