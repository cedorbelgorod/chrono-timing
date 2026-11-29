#!/usr/bin/env bash
# Резервная копия баз «Хронометраж» через SQLite backup API.
# Cron (пример): 30 3 * * * root /opt/chrono/tools/backup-data.sh
set -euo pipefail

DATA="${CHRONO_DATA_DIR:-/opt/chrono-data}"
DEST="${1:-$DATA/backups}"
STAMP="$(date +%F_%H%M)"
OUT="$DEST/$STAMP"

mkdir -p "$OUT"
find "$DATA" -maxdepth 2 -type f -name '*.db' -print0 | while IFS= read -r -d '' db; do
    name="$(basename "$db")"
    python3 - "$db" "$OUT/$name" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
con = sqlite3.connect(src)
try:
    bak = sqlite3.connect(dst)
    try:
        with bak:
            con.backup(bak)
    finally:
        bak.close()
finally:
    con.close()
PY
done

# храним 30 дней
find "$DEST" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} + 2>/dev/null || true
echo "$(date '+%F %T') backup: $OUT ($(find "$OUT" -type f | wc -l) files)"
