# -*- coding: utf-8 -*-
"""Источники и автоматическая установка обновлений.

Источник выбирается только из белого списка. Пакет скачивается,
проверяется по SHA-256 и распаковывается во временный каталог.
Для source-установки замена кода выполняется отдельным скриптом,
чтобы не убить текущий HTTP-запрос.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from chrono.db import DATA_DIR
from chrono.version import VERSION

SOURCES = {
    'hrono.cedor.ru': 'https://hrono.cedor.ru',
    'test.hrono.cedor.ru': 'https://test.hrono.cedor.ru',
}
DEFAULT_SOURCE = 'hrono.cedor.ru'
CONFIG_PATH = os.path.join(DATA_DIR, 'update_source.json')
ROOT = Path(__file__).resolve().parents[1]


def version_key(value: str):
    parts = []
    for part in str(value or '').replace('-', '.').split('.'):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str = VERSION) -> bool:
    return bool(latest) and version_key(latest) > version_key(current)


def get_source() -> str:
    try:
        with open(CONFIG_PATH, encoding='utf-8') as fh:
            value = (json.load(fh).get('source') or '').strip()
        if value in SOURCES:
            return value
    except (OSError, ValueError):
        pass
    return DEFAULT_SOURCE


def set_source(source: str) -> str:
    if source not in SOURCES:
        raise ValueError('Неизвестный сервер обновлений')
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONFIG_PATH, 'w', encoding='utf-8') as fh:
        json.dump({'source': source}, fh, ensure_ascii=False, indent=2)
    return source


def _base(source: str | None = None) -> str:
    source = source or get_source()
    if source not in SOURCES:
        raise ValueError('Неизвестный сервер обновлений')
    return SOURCES[source].rstrip('/')


def manifest_url(source: str | None = None) -> str:
    return _base(source) + '/releases/latest.json'


def fetch_manifest(source: str | None = None) -> dict:
    url = manifest_url(source)
    req = urllib.request.Request(url, headers={'User-Agent': f'chrono/{VERSION}'})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    if not isinstance(data, dict) or not data.get('version'):
        raise ValueError('Некорректный манифест обновлений')
    # Манифест может ссылаться на production-хост. Для выбранного test-сервера
    # пакеты должны скачиваться с test, иначе кнопка получает 404.
    base = _base(source)
    base_parts = urllib.parse.urlsplit(base)
    known_hosts = {urllib.parse.urlsplit(v).netloc for v in SOURCES.values()}
    for key in ('windows', 'docker'):
        item = data.get(key)
        if not isinstance(item, dict) or not item.get('url'):
            continue
        parts = urllib.parse.urlsplit(item['url'])
        if parts.netloc in known_hosts and parts.netloc != base_parts.netloc:
            item['url'] = urllib.parse.urlunsplit(
                (base_parts.scheme, base_parts.netloc, parts.path, parts.query, parts.fragment))
    return data


def _fetch_bytes(url: str, timeout=120) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': f'chrono/{VERSION}'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _safe_extract(zip_path: str, target: str) -> None:
    root = os.path.abspath(target)
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            dest = os.path.abspath(os.path.join(root, name))
            if dest != root and not dest.startswith(root + os.sep):
                raise ValueError('Недопустимый путь в архиве обновления')
        zf.extractall(root)


def _write_source_updater(package_dir: str, version: str) -> str:
    """Атомарная замена кода после ответа HTTP; при сбое — откат."""
    script = f'''#!/bin/bash
set -e
sleep 1
SRC={package_dir!r}
ROOT={str(ROOT)!r}
NEW="$ROOT/.chrono-update-$$"
BACKUP="$ROOT/.chrono-backup-$$"
mkdir -p "$NEW" "$BACKUP"
for d in chrono templates static docs tools tests; do
  [ -d "$SRC/$d" ] && cp -a "$SRC/$d" "$NEW/$d"
done
for f in app.py update.sh update.ps1; do
  [ -f "$SRC/$f" ] && cp -a "$SRC/$f" "$NEW/$f"
done
# весь новый код уже подготовлен; теперь короткая замена
for d in chrono templates static docs tools tests; do
  [ -d "$NEW/$d" ] || continue
  [ -e "$ROOT/$d" ] && cp -a "$ROOT/$d" "$BACKUP/$d"
  rm -rf "$ROOT/$d"
  mv "$NEW/$d" "$ROOT/$d"
done
for f in app.py update.sh update.ps1; do
  [ -f "$NEW/$f" ] || continue
  [ -f "$ROOT/$f" ] && cp -a "$ROOT/$f" "$BACKUP/$f"
  cp -a "$NEW/$f" "$ROOT/$f"
done
DATA={str(DATA_DIR)!r}
restart_service() {{
  if command -v systemctl >/dev/null 2>&1; then
    systemctl restart chrono.service 2>/dev/null && return 0
    sudo -n systemctl restart chrono.service 2>/dev/null && return 0
  fi
  # Pi/systemd от непривилегированного пользователя: graceful reload gunicorn (SIGHUP),
  # иначе код заменится, но сервис останется на старой версии до ручной перезагрузки.
  pkill -HUP -f gunicorn 2>/dev/null && return 0
  return 1
}}
served_version() {{
  curl -fsS --max-time 3 http://127.0.0.1:5000/api/update/check 2>/dev/null \
    | python3 -c 'import sys,json;print(json.load(sys.stdin).get("current",""))' 2>/dev/null
}}
restart_service || true
ok=0; alive=0
for i in $(seq 1 20); do
  sleep 1
  cur=$(served_version || true)
  [ -n "$cur" ] && alive=1
  if [ "$cur" = "{version}" ]; then ok=1; break; fi
done
if [ "$ok" != "1" ] && [ "$alive" = "1" ]; then
  restart_service || true
  sleep 3
  cur=$(served_version || true)
  [ "$cur" = "{version}" ] && ok=1
fi
mkdir -p "$DATA"
if [ "$ok" = "1" ]; then
  printf '{{"ok": true, "version": "{version}", "restarted": true, "message": "Обновлено до {version}; сервис перезапущен"}}\n' > "$DATA/update-result.json"
elif [ "$alive" = "1" ]; then
  printf '{{"ok": false, "version": "{version}", "restarted": false, "message": "Код обновлён до {version}, но сервис не перезапустился автоматически — перезапустите службу вручную"}}\n' > "$DATA/update-result.json"
else
  echo "health check failed; rollback" | tee -a /tmp/chrono-update.log
  for d in chrono templates static docs tools tests; do
    [ -d "$BACKUP/$d" ] || continue
    rm -rf "$ROOT/$d"
    cp -a "$BACKUP/$d" "$ROOT/$d"
  done
  for f in app.py update.sh update.ps1; do
    [ -f "$BACKUP/$f" ] || continue
    cp -a "$BACKUP/$f" "$ROOT/$f"
  done
  restart_service || true
  printf '{{"ok": false, "version": "{version}", "restarted": false, "message": "Сервис не поднялся после обновления; выполнен откат"}}\n' > "$DATA/update-result.json"
  rm -rf "$NEW" "$BACKUP" "$SRC"
  exit 1
fi
rm -rf "$NEW" "$BACKUP" "$SRC"
echo "updated to {version}" > /tmp/chrono-update-result.log
'''
    fd, path = tempfile.mkstemp(prefix='chrono-update-', suffix='.sh')
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(script)
    os.chmod(path, 0o700)
    return path


def _write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def queue_docker_update(source: str | None = None) -> dict:
    """Скачать Docker-пакет и передать его host-агенту через volume /data."""
    source = source or get_source()
    manifest = fetch_manifest(source)
    latest = str(manifest.get('version') or '')
    if not is_newer(latest, VERSION):
        return {'ok': True, 'current': VERSION, 'latest': latest,
                'message': 'Установлена актуальная версия'}
    package = manifest.get('docker') or {}
    if not package.get('url'):
        raise ValueError('В манифесте нет Docker-пакета')
    data = _fetch_bytes(package['url'])
    expected = (package.get('sha256') or '').lower()
    actual = hashlib.sha256(data).hexdigest()
    if expected and actual != expected:
        raise ValueError('SHA-256 Docker-пакета не совпал')
    os.makedirs(DATA_DIR, exist_ok=True)
    pkg_path = os.path.join(DATA_DIR, 'update-package.tar.gz')
    with open(pkg_path, 'wb') as fh:
        fh.write(data)
    request = {
        'version': latest,
        'source': source,
        'sha256': actual,
        'created': __import__('datetime').datetime.now().isoformat(timespec='seconds'),
    }
    try:
        os.remove(os.path.join(DATA_DIR, 'update-result.json'))
    except OSError:
        pass
    _write_json(os.path.join(DATA_DIR, 'update-request.json'), request)
    return {'ok': True, 'queued': True, 'current': VERSION, 'latest': latest,
            'message': f'Обновление {latest} передано Docker-агенту хоста'}


def docker_update_status() -> dict:
    path = os.path.join(DATA_DIR, 'update-result.json')
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {'ok': False, 'pending': True, 'message': 'Ожидаю Docker-агент'}


def install(source: str | None = None) -> dict:
    """Скачать, проверить и запустить установку. Возвращает статус."""
    source = source or get_source()
    manifest = fetch_manifest(source)
    latest = str(manifest.get('version') or '')
    if not is_newer(latest, VERSION):
        return {'ok': True, 'current': VERSION, 'latest': latest,
                'message': 'Установлена актуальная версия'}
    if os.path.exists('/.dockerenv') or os.environ.get('CHRONO_UPDATE_MODE') == 'docker':
        return queue_docker_update(source)
    # Для source-установки используем ZIP с кодом; Docker-режим — отдельный сценарий.
    package = manifest.get('windows') or {}
    if not package.get('url'):
        raise ValueError('В манифесте нет пакета для обновления')
    data = _fetch_bytes(package['url'])
    expected = (package.get('sha256') or '').lower()
    actual = hashlib.sha256(data).hexdigest()
    if expected and actual != expected:
        raise ValueError('SHA-256 пакета не совпал')
    tmp = tempfile.mkdtemp(prefix='chrono-update-')
    zip_path = os.path.join(tmp, 'update.zip')
    with open(zip_path, 'wb') as fh:
        fh.write(data)
    _safe_extract(zip_path, tmp)
    if not os.path.isdir(os.path.join(tmp, 'chrono')):
        raise ValueError('В пакете нет каталога chrono')
    script = _write_source_updater(tmp, latest)
    with open('/tmp/chrono-update.log', 'ab') as log:
        subprocess.Popen(['/bin/bash', script], stdout=log, stderr=log,
                         start_new_session=True, close_fds=True)
    return {'ok': True, 'current': VERSION, 'latest': latest,
            'message': f'Обновление {latest} запущено; приложение перезапустится',
            'mode': 'source'}
