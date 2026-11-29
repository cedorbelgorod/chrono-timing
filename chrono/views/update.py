# -*- coding: utf-8 -*-
"""Пакеты установки и проверка обновлений с hrono.cedor.ru."""
import json
import os
import urllib.request

from flask import current_app, jsonify, render_template, send_from_directory

from chrono.version import BUILD_DATE, VERSION

DEFAULT_UPDATE_URL = 'https://hrono.cedor.ru/releases/latest.json'


def _releases_dir():
    return os.path.join(current_app.static_folder, 'releases')


def _local_manifest_path():
    return os.path.join(_releases_dir(), 'latest.json')


def _latest_manifest():
    """Локальный манифест (на hrono) или удалённый (на установленных копиях)."""
    path = _local_manifest_path()
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as f:
                return json.load(f), None
        except (OSError, ValueError) as exc:
            return None, f'Не удалось прочитать локальный манифест: {exc}'
    url = os.environ.get('CHRONO_UPDATE_URL') or DEFAULT_UPDATE_URL
    try:
        with urllib.request.urlopen(url, timeout=6) as resp:
            return json.loads(resp.read().decode('utf-8')), None
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        return None, f'Сервер обновлений недоступен: {exc}'


def downloads_page():
    manifest, error = _latest_manifest()
    return render_template('downloads.html', manifest=manifest, error=error,
                           current_version=VERSION, build_date=BUILD_DATE)


def update_page():
    return render_template('update.html', current_version=VERSION, build_date=BUILD_DATE)


def update_check():
    manifest, error = _latest_manifest()
    latest = (manifest or {}).get('version')
    return jsonify({
        'ok': error is None,
        'error': error,
        'current': VERSION,
        'latest': latest,
        'update_available': bool(latest and latest != VERSION),
        'manifest': manifest,
    })


def release_file(filename):
    return send_from_directory(_releases_dir(), filename, as_attachment=True)


RULES = [
    ('/downloads', 'downloads_page', downloads_page, ['GET']),
    ('/update', 'update_page', update_page, ['GET']),
    ('/api/update/check', 'update_check', update_check, ['GET']),
    ('/releases/<path:filename>', 'release_file', release_file, ['GET']),
]
