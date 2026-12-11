# -*- coding: utf-8 -*-
"""Пакеты установки, выбор источника и автоматическая проверка обновлений."""
import json
import os
import urllib.request

from flask import current_app, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from chrono.auth import _require_admin
from chrono import updater
from chrono.version import BUILD_DATE, VERSION

DEFAULT_UPDATE_URL = updater.manifest_url(updater.DEFAULT_SOURCE)
SOURCES = tuple(updater.SOURCES)


def _releases_dir():
    return os.path.join(current_app.static_folder, 'releases')


def _local_manifest_path():
    return os.path.join(_releases_dir(), 'latest.json')


def _latest_manifest(source=None, local=False):
    """Локальный манифест (для /downloads) или удалённый с выбранного сервера."""
    if local:
        path = _local_manifest_path()
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as f:
                    return json.load(f), None
            except (OSError, ValueError) as exc:
                return None, f'Не удалось прочитать локальный манифест: {exc}'
    try:
        return updater.fetch_manifest(source), None
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        return None, f'Сервер обновлений недоступен: {exc}'


def downloads_page():
    manifest, error = _latest_manifest(local=True)
    return render_template('downloads.html', manifest=manifest, error=error,
                           current_version=VERSION, build_date=BUILD_DATE)


def _update_allowed():
    """Страница обновления доступна администратору соревнования или manage-сессии."""
    return bool(session.get('manage') or session.get('role') == 'admin')


def update_page():
    if not _update_allowed():
        return redirect(url_for('index'))
    return render_template('update.html', current_version=VERSION, build_date=BUILD_DATE,
                           sources=SOURCES, selected_source=updater.get_source())


def update_check():
    requested = request.args.get('source')
    source = (requested or updater.get_source()).strip()
    if source not in updater.SOURCES:
        return jsonify({'ok': False, 'error': 'Неизвестный сервер обновлений'}), 400
    # Без явного source сохраняем прежнее поведение: локальный манифест,
    # если он есть. Явный выбор в UI всегда идёт на выбранный сервер.
    manifest, error = _latest_manifest(source, local=not requested)
    latest = (manifest or {}).get('version')
    return jsonify({
        'ok': error is None,
        'error': error,
        'current': VERSION,
        'source': source,
        'latest': latest,
        'update_available': updater.is_newer(latest, VERSION),
        'manifest': manifest,
    })


def update_source_save():
    if not _update_allowed():
        return jsonify({'ok': False, 'error': 'Доступ только для администратора'}), 403
    data = request.get_json(silent=True) or request.form
    source = (data.get('source') or '').strip()
    try:
        updater.set_source(source)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    return jsonify({'ok': True, 'source': updater.get_source()})


def update_apply():
    if not _update_allowed():
        return jsonify({'ok': False, 'error': 'Доступ только для администратора'}), 403
    data = request.get_json(silent=True) or request.form
    source = (data.get('source') or updater.get_source()).strip()
    if source not in updater.SOURCES:
        return jsonify({'ok': False, 'error': 'Неизвестный сервер обновлений'}), 400
    try:
        result = updater.install(source)
    except Exception as exc:  # noqa: BLE001 — ошибка установки должна быть видна
        return jsonify({'ok': False, 'error': str(exc)}), 500
    return jsonify(result)


def update_status():
    if not _update_allowed():
        return jsonify({'ok': False, 'error': 'Доступ только для администратора'}), 403
    return jsonify(updater.docker_update_status())


def release_file(filename):
    return send_from_directory(_releases_dir(), filename, as_attachment=True)


RULES = [
    ('/downloads', 'downloads_page', downloads_page, ['GET']),
    ('/update', 'update_page', update_page, ['GET']),
    ('/api/update/check', 'update_check', update_check, ['GET']),
    ('/api/update/source', 'update_source_save', update_source_save, ['POST']),
    ('/api/update/apply', 'update_apply', update_apply, ['POST']),
    ('/api/update/status', 'update_status', update_status, ['GET']),
    ('/releases/<path:filename>', 'release_file', release_file, ['GET']),
]
