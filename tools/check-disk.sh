#!/usr/bin/env bash
# Проверка свободного места; предупреждение в лог, если меньше порога.
set -euo pipefail

DATA="${CHRONO_DATA_DIR:-/opt/chrono-data}"
LIMIT_MB="${CHRONO_DISK_MIN_MB:-1024}"
AVAIL="$(df -Pm "$DATA" | awk 'NR==2 {print $4}')"
if [ -z "$AVAIL" ]; then
    echo "$(date '+%F %T') disk: не удалось определить свободное место для $DATA"
    exit 1
fi
if [ "$AVAIL" -lt "$LIMIT_MB" ]; then
    echo "$(date '+%F %T') WARNING: свободно ${AVAIL} МБ (< ${LIMIT_MB} МБ), $DATA"
    exit 1
fi
echo "$(date '+%F %T') disk OK: ${AVAIL} МБ свободно"
