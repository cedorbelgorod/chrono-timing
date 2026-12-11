# -*- coding: utf-8 -*-
"""API «Атохронометраж» и администрирование интеграции."""
import csv
import io
import json
import sqlite3
from datetime import datetime, timezone

from flask import (Response, flash, jsonify, redirect, render_template, request,
                   session, url_for)

from chrono.auth import _require_admin
from chrono.db import (_comp_db_path, _connect, _get_competition, _registry_find,
                       get_db)
from chrono.integration import (IntegrationError, authenticate, create_device, endpoint_url,
                                ensure_schema, issue_key, list_devices, list_events, list_keys,
                                normalize_number, record_event, revoke_key, update_device,
                                _parse_dt)
from chrono.version import VERSION


def _api_error(code, status):
    return jsonify({'ok': False, 'error': code}), status


def _integration_entry(slug):
    entry = _registry_find(slug)
    if not entry:
        return None, None
    path = _comp_db_path(entry)
    return entry, _connect(path)


def integration_detections(slug):
    """Приём пакета событий от удалённого оборудования."""
    entry, conn = _integration_entry(slug)
    if not entry or not conn:
        return _api_error('COMPETITION_NOT_FOUND', 404)
    try:
        ensure_schema(conn)
        comp = conn.execute('SELECT * FROM competitions ORDER BY id LIMIT 1').fetchone()
        if not comp:
            return _api_error('COMPETITION_NOT_FOUND', 404)
        auth = (request.headers.get('Authorization') or '').strip()
        if not auth.lower().startswith('bearer '):
            return _api_error('KEY_MISSING', 401)
        token = auth[7:].strip()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _api_error('INVALID_JSON', 422)
        device_serial = str(body.get('device_id') or '').strip()
        if not device_serial:
            return _api_error('INVALID_PAYLOAD', 422)
        events = body.get('events')
        if not isinstance(events, list) or not events:
            return _api_error('INVALID_PAYLOAD', 422)
        # Проверяем схему всего пакета до записи, чтобы 422 был атомарным.
        checked = []
        for item in events:
            if not isinstance(item, dict):
                return _api_error('INVALID_PAYLOAD', 422)
            event_id = str(item.get('event_id') or '').strip()
            if not event_id:
                return _api_error('INVALID_PAYLOAD', 422)
            number = normalize_number(item.get('number'))
            detected = _parse_dt(item.get('detected_at'))
            checked.append(dict(item, event_id=event_id, number=number, detected_at=detected))
        device = authenticate(conn, token, device_serial)
        for item in checked:
            record_event(conn, comp['id'], device, item)
        return jsonify({'ok': True, 'received': len(checked)}), 202
    except IntegrationError as exc:
        return _api_error(exc.code, exc.status)
    except sqlite3.Error:
        return _api_error('INTERNAL', 500)
    finally:
        conn.close()


def _entry_for_cid(cid):
    from chrono.db import _registry_load
    for entry in _registry_load().get('competitions', []):
        try:
            conn = _connect(_comp_db_path(entry))
            try:
                row = conn.execute('SELECT id FROM competitions ORDER BY id LIMIT 1').fetchone()
            finally:
                conn.close()
            if row and row['id'] == cid:
                return entry
        except Exception:
            continue
    return None


def _admin_page(cid):
    if not _require_admin():
        return None
    conn = get_db()
    try:
        ensure_schema(conn)
        comp = _get_competition(conn)
        if not comp or comp['id'] != cid:
            return None
        entry = _entry_for_cid(cid)
        checkpoint_rows = conn.execute(
            'SELECT id, name, sort_order FROM checkpoints WHERE competition_id = ? '
            'AND active = 1 ORDER BY sort_order, id', (cid,)).fetchall()
        devices = list_devices(conn, cid)
        keys = list_keys(conn, cid)
        status = request.args.get('status') or ''
        device_id = request.args.get('device', type=int)
        events = list_events(conn, cid, device_id=device_id, status=status, limit=100000)
        return comp, entry, checkpoint_rows, devices, keys, events, status, device_id
    finally:
        conn.close()


def integration_page(cid):
    data = _admin_page(cid)
    if not data:
        return redirect(url_for('index'))
    comp, entry, checkpoints, devices, keys, events, status, device_id = data
    new_key = session.pop('integration_new_key', None)
    return render_template('integration.html', competition=comp, entry=entry,
                           checkpoints=checkpoints, devices=devices, keys=keys,
                           events=events, status=status, device_id=device_id,
                           new_key=new_key,
                           endpoint=endpoint_url(entry['slug']) if entry else '',
                           api_base=endpoint_url(entry['slug']) if entry else '',
                           now_iso=datetime.now(timezone.utc).isoformat())


def integration_device_create(cid):
    if not _require_admin():
        return redirect(url_for('index'))
    conn = get_db()
    try:
        try:
            create_device(conn, cid, request.form.get('serial_number'),
                          request.form.get('name'), request.form.get('target_type', 'checkpoint'),
                          request.form.get('checkpoint_id', type=int))
            flash('Устройство добавлено', 'success')
        except IntegrationError as exc:
            flash(exc.message, 'error')
    finally:
        conn.close()
    return redirect(url_for('integration_page', cid=cid))


def integration_device_update(cid, did):
    if not _require_admin():
        return redirect(url_for('index'))
    conn = get_db()
    try:
        try:
            update_device(conn, cid, did, request.form.get('name'),
                          request.form.get('target_type', 'checkpoint'),
                          request.form.get('checkpoint_id', type=int),
                          active=1 if request.form.get('active') else 0)
            flash('Устройство сохранено', 'success')
        except IntegrationError as exc:
            flash(exc.message, 'error')
    finally:
        conn.close()
    return redirect(url_for('integration_page', cid=cid))


def integration_key_issue(cid):
    if not _require_admin():
        return redirect(url_for('index'))
    conn = get_db()
    try:
        try:
            device_id = request.form.get('device_id', type=int)
            token, expires = issue_key(conn, cid, device_id,
                                       session.get('user') or '')
            device = conn.execute('SELECT serial_number FROM integration_devices WHERE id = ?',
                                  (device_id,)).fetchone()
            session['integration_new_key'] = {
                'token': token, 'expires': expires.isoformat(),
                'serial_number': device['serial_number'] if device else '',
            }
            flash('Ключ выпущен. Скопируйте его сейчас — позже он не показывается.', 'success')
        except IntegrationError as exc:
            flash(exc.message, 'error')
    finally:
        conn.close()
    return redirect(url_for('integration_page', cid=cid))


def integration_key_revoke(cid, kid):
    if not _require_admin():
        return redirect(url_for('index'))
    conn = get_db()
    try:
        revoke_key(conn, cid, kid)
        flash('Ключ отозван', 'success')
    finally:
        conn.close()
    return redirect(url_for('integration_page', cid=cid))


def integration_export(cid):
    if not _require_admin():
        return redirect(url_for('index'))
    conn = get_db()
    try:
        rows = list_events(conn, cid, limit=100000)
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';')
        writer.writerow(['id', 'event_id', 'serial_number', 'number', 'detected_at',
                         'received_at', 'target', 'checkpoint', 'status', 'reason'])
        for row in rows:
            target = 'финиш' if row['target_type'] == 'finish' else 'отсечка'
            writer.writerow([row['id'], row['event_id'], row['serial_number'], row['number'],
                             row['detected_at'], row['received_at'], target,
                             row['checkpoint_name'] or '', row['status'], row['reason'] or ''])
        return Response('\ufeff' + out.getvalue(), mimetype='text/csv; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename=integration-{cid}.csv'})
    finally:
        conn.close()


RULES = [
    ('/api/integration/v1/competitions/<slug>/detections', 'integration_detections',
     integration_detections, ['POST']),
    ('/competitions/<int:cid>/integration', 'integration_page', integration_page, ['GET']),
    ('/competitions/<int:cid>/integration/devices', 'integration_device_create',
     integration_device_create, ['POST']),
    ('/competitions/<int:cid>/integration/devices/<int:did>', 'integration_device_update',
     integration_device_update, ['POST']),
    ('/competitions/<int:cid>/integration/keys', 'integration_key_issue',
     integration_key_issue, ['POST']),
    ('/competitions/<int:cid>/integration/keys/<int:kid>/revoke', 'integration_key_revoke',
     integration_key_revoke, ['POST']),
    ('/competitions/<int:cid>/integration/export.csv', 'integration_export',
     integration_export, ['GET']),
]
