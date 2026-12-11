# -*- coding: utf-8 -*-
"""Публичные страницы: хаб соревнования, табло, протоколы, приложение."""

import os

from flask import (current_app, jsonify, make_response, redirect, render_template, request,
                   send_from_directory, url_for)

from chrono.db import (_comp_db_path, _connect, _ensure_registry, _get_competition, get_db)
from chrono.settings import (_reload_settings_cache_from_db)
from chrono.timing import (_heat_startlist_data)
from chrono.penalties import has_penalties
from chrono.results_helpers import (
    _paginate_details, get_cached_chart_data,
    _build_chart_data, _build_dashboard_heats, _finish_screen_data_response,
    _finish_screen_response, _hub_data, _prepare_results_data, _public_competition,
    _results_response,
)
from chrono.views.results import _results_export_response


def competitions_api():
    """Список соревнований для входа из приложения (без авторизации)."""
    reg = _ensure_registry()
    items = []
    for comp in reg.get('competitions', []):
        if comp.get('hidden'):
            continue
        items.append({
            'slug': comp.get('slug'),
            'name': comp.get('name') or comp.get('slug'),
            'format': comp.get('format') or 'mass',
        })
    return jsonify({'ok': True, 'competitions': items})


def app_page():
    """Страница скачивания Android-приложения."""
    return render_template('app_page.html')


def app_download():
    """Скачивание Android-приложения."""
    path = os.path.join(current_app.static_folder, 'chrono.apk')
    if not os.path.exists(path):
        return 'Приложение ещё не собрано', 404
    return send_from_directory(current_app.static_folder, 'chrono.apk', as_attachment=True,
                               download_name='Хронометраж.apk',
                               mimetype='application/vnd.android.package-archive')


def service_worker():
    response = send_from_directory('static', 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    return response


def health_page():
    return redirect(url_for('summary_page'))


def dashboard_page():
    conn = get_db()
    try:
        competition = _get_competition(conn)
        cid = competition['id']
        heats_data = _build_dashboard_heats(conn, cid)
        return render_template('dashboard.html', competition=competition, heats=heats_data)
    finally: conn.close()


def dashboard_data():
    cid = request.args.get('cid', type=int)
    if not cid: return '', 400
    conn = get_db()
    try:
        if not conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone(): return '', 404
        return render_template('_dashboard_heats.html', heats=_build_dashboard_heats(conn, cid))
    finally: conn.close()


def finish_screen():
    conn = get_db()
    try:
        return _finish_screen_response(conn)
    finally: conn.close()


def finish_screen_data():
    conn = get_db()
    try:
        cid = request.args.get('cid', type=int)
        if not cid:
            cid = _get_competition(conn)['id']
        return _finish_screen_data_response(conn, cid)
    finally: conn.close()


def public_hub(slug):
    entry = _public_competition(slug)
    if not entry:
        return render_template('public_hub.html', data=None, slug=slug), 404
    path = _comp_db_path(entry)
    conn = _connect(path)
    try:
        _reload_settings_cache_from_db(conn, path)
        data = _hub_data(conn, entry)
        if not data:
            return render_template('public_hub.html', data=None, slug=slug), 404
        return render_template('public_hub.html', data=data, slug=slug)
    finally:
        conn.close()


def public_results(slug):
    entry = _public_competition(slug)
    if not entry:
        return 'Соревнование не найдено', 404
    conn = _connect(_comp_db_path(entry))
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not comp:
            return 'Соревнование не найдено', 404
        return _results_response(conn, comp['id'],
                                 request.args.get('target', '').strip(),
                                 request.args.get('include_auto', '1') == '1',
                                 public_view=True, public_slug=slug)
    finally:
        conn.close()


def public_results_details(slug):
    """Публичное автообновление таблицы результатов (без авторизации)."""
    entry = _public_competition(slug)
    if not entry:
        return '', 404
    path = _comp_db_path(entry)
    conn = _connect(path)
    try:
        _reload_settings_cache_from_db(conn, path)
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not comp:
            return '', 404
        target = request.args.get('target', '').strip()
        include_auto = request.args.get('include_auto', '1') == '1'
        if not target:
            return '', 400
        _, _, _, details, info, _, _ = _prepare_results_data(conn, comp['id'], target, include_auto)
        try:
            page = max(1, request.args.get('page', 1, type=int) or 1)
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = int(request.args.get('per_page', '25'))
        except (TypeError, ValueError):
            per_page = 50
        per_page = 1000 if per_page >= 1000 else max(10, min(500, per_page))
        details, _, _, _ = _paginate_details(details, page, per_page)
        resp = make_response(render_template('_results_details.html', details=details,
                                             has_penalties=has_penalties(conn, comp['id'])))
        heat = (info or {}).get('heat') or {}
        if heat.get('status'):
            resp.headers['X-Heat-Status'] = heat['status']
        return resp
    finally:
        conn.close()


def public_results_chart(slug):
    """Публичный JSON для автообновления графика гонки."""
    entry = _public_competition(slug)
    if not entry:
        return jsonify({'categories': [], 'title': ''}), 404
    path = _comp_db_path(entry)
    conn = _connect(path)
    try:
        _reload_settings_cache_from_db(conn, path)
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        target = request.args.get('target', '').strip()
        include_auto = request.args.get('include_auto', '1') == '1'
        if not comp or not target:
            return jsonify({'categories': [], 'title': ''})
        return jsonify(get_cached_chart_data(conn, comp['id'], target, include_auto))
    finally:
        conn.close()


def public_results_export(slug):
    """Экспорт результатов в Excel с публичной страницы."""
    entry = _public_competition(slug)
    if not entry:
        return 'Соревнование не найдено', 404
    conn = _connect(_comp_db_path(entry))
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        target = request.args.get('target', '').strip()
        include_auto = request.args.get('include_auto', '1') == '1'
        if not comp or not target:
            return redirect(url_for('public_results', slug=slug))
        resp = _results_export_response(conn, comp['id'], target, include_auto)
        if resp is None:
            return redirect(url_for('public_results', slug=slug, target=target))
        return resp
    finally:
        conn.close()


def public_live(slug):
    entry = _public_competition(slug)
    if not entry:
        return 'Соревнование не найдено', 404
    path = _comp_db_path(entry)
    conn = _connect(path)
    try:
        _reload_settings_cache_from_db(conn, path)
        return _finish_screen_response(conn, url_for('public_live_data', slug=slug))
    finally:
        conn.close()


def public_live_data(slug):
    entry = _public_competition(slug)
    if not entry:
        return '', 404
    conn = _connect(_comp_db_path(entry))
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not comp:
            return '', 404
        return _finish_screen_data_response(conn, comp['id'])
    finally:
        conn.close()


def public_startlist(slug, hid):
    entry = _public_competition(slug)
    if not entry:
        return 'Соревнование не найдено', 404
    conn = _connect(_comp_db_path(entry))
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not h or not comp or h['competition_id'] != comp['id']:
            return 'Старт не найден', 404
        data = _heat_startlist_data(conn, h, comp)
        return render_template('startlist_public.html', data=data)
    finally:
        conn.close()


RULES = [
    ('/api/competitions', 'competitions_api', competitions_api, ['GET']),
  ('/app', 'app_page', app_page, ['GET']),
    ('/app.apk', 'app_download', app_download, ['GET']),
    ('/sw.js', 'service_worker', service_worker, ['GET']),
    ('/health', 'health_page', health_page, ['GET']),
    ('/dashboard', 'dashboard_page', dashboard_page, ['GET']),
    ('/dashboard/data', 'dashboard_data', dashboard_data, ['GET']),
    ('/finish-screen', 'finish_screen', finish_screen, ['GET']),
    ('/finish-screen/data', 'finish_screen_data', finish_screen_data, ['GET']),
    ('/p/<slug>', 'public_hub', public_hub, ['GET']),
    ('/p/<slug>/results', 'public_results', public_results, ['GET']),
    ('/p/<slug>/results/details', 'public_results_details', public_results_details, ['GET']),
    ('/p/<slug>/results/chart', 'public_results_chart', public_results_chart, ['GET']),
    ('/p/<slug>/results/export', 'public_results_export', public_results_export, ['GET']),
    ('/p/<slug>/live', 'public_live', public_live, ['GET']),
    ('/p/<slug>/live/data', 'public_live_data', public_live_data, ['GET']),
    ('/p/<slug>/sl/<int:hid>', 'public_startlist', public_startlist, ['GET']),
]
