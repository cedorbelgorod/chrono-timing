# -*- coding: utf-8 -*-
"""Круги соревнования: параметры трассы, общие для категорий."""
from flask import flash, jsonify, redirect, render_template, request, url_for

from chrono import triathlon
from chrono.db import get_db


def _lap_sports_form():
    """Виды спорта круга из формы (чекбоксы) → 'run,bike'."""
    raw = request.form.getlist('sports')
    if not raw and request.form.get('sports'):
        raw = request.form.get('sports')
    return triathlon.normalize_lap_sports(raw)


def _lap_in_stages(conn, lap_id):
    """Используется ли круг в этапах дистанций (или legacy-шаблоне)."""
    row = conn.execute(
        'SELECT COUNT(*) FROM distance_stages WHERE lap_type_id = ?', (lap_id,)).fetchone()
    used = row[0] if row else 0
    legacy = conn.execute(
        'SELECT COUNT(*) FROM comp_stages WHERE lap_type_id = ?', (lap_id,)).fetchone()
    return used + (legacy[0] if legacy else 0)


def _sync_categories(conn, lap):
    conn.execute(
        'UPDATE categories SET lap_length = ?, hd = ?, ms = ?, ts = ? WHERE lap_type_id = ?',
        (lap['length_km'], lap['hd'], lap['ms'], lap['ts'], lap['id']))


def laps_list(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        if request.method == 'POST':
            action = (request.form.get('action') or '').strip()
            name = (request.form.get('name') or '').strip()
            fields = {
                'length_km': (request.form.get('length_km') or '').strip() or None,
                'sports': _lap_sports_form(),
                'hd': (request.form.get('hd') or '').strip() or None,
                'ms': (request.form.get('ms') or '').strip() or None,
                'ts': (request.form.get('ts') or '').strip() or None,
            }
            if action == 'delete':
                lap_id = request.form.get('lap_id', type=int)
                used = conn.execute(
                    'SELECT COUNT(*) FROM categories WHERE lap_type_id = ?', (lap_id,)).fetchone()[0]
                if used:
                    flash('Нельзя удалить круг: он выбран в категориях', 'error')
                elif _lap_in_stages(conn, lap_id):
                    flash('Нельзя удалить круг: он используется в этапах', 'error')
                else:
                    with conn:
                        conn.execute('DELETE FROM lap_types WHERE id = ? AND competition_id = ?',
                                     (lap_id, cid))
                    flash('Круг удалён', 'success')
                return redirect(url_for('laps_list', cid=cid))
            if not name:
                flash('Введите название круга', 'error')
                return redirect(url_for('laps_list', cid=cid))
            try:
                with conn:
                    if action == 'update':
                        lap_id = request.form.get('lap_id', type=int)
                        conn.execute(
                            'UPDATE lap_types SET name = ?, length_km = ?, sports = ?, '
                            'hd = ?, ms = ?, ts = ? WHERE id = ? AND competition_id = ?',
                            (name, fields['length_km'], fields['sports'], fields['hd'],
                             fields['ms'], fields['ts'], lap_id, cid))
                        lap = conn.execute('SELECT * FROM lap_types WHERE id = ?', (lap_id,)).fetchone()
                        if lap:
                            _sync_categories(conn, lap)
                        flash('Круг сохранён', 'success')
                    else:
                        order = conn.execute(
                            'SELECT COALESCE(MAX(sort_order), 0) + 1 FROM lap_types '
                            'WHERE competition_id = ?', (cid,)).fetchone()[0]
                        conn.execute(
                            'INSERT INTO lap_types (competition_id, name, length_km, sports, '
                            'hd, ms, ts, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                            (cid, name, fields['length_km'], fields['sports'], fields['hd'],
                             fields['ms'], fields['ts'], order))
                        flash('Круг добавлен', 'success')
            except Exception as exc:  # noqa: BLE001 — показываем причину
                flash(f'Не удалось сохранить круг: {exc}', 'error')
            return redirect(url_for('laps_list', cid=cid))

        laps = conn.execute(
            'SELECT lt.*, COUNT(c.id) AS used FROM lap_types lt '
            'LEFT JOIN categories c ON c.lap_type_id = lt.id '
            'WHERE lt.competition_id = ? GROUP BY lt.id ORDER BY lt.sort_order, lt.id',
            (cid,)).fetchall()
        return render_template('laps.html', competition=comp, laps=laps)
    finally:
        conn.close()


def laps_row_save(cid):
    """Автосохранение одной строки круга."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
        lap_id = request.form.get('lap_id', type=int)
        lap = conn.execute('SELECT * FROM lap_types WHERE id = ? AND competition_id = ?',
                           (lap_id, cid)).fetchone()
        if not lap:
            return jsonify({'ok': False, 'error': 'Круг не найден'}), 404
        name = (request.form.get('name') or '').strip()
        if not name:
            return jsonify({'ok': False, 'error': 'Введите название круга'})
        fields = {
            'length_km': (request.form.get('length_km') or '').strip() or None,
            'sports': _lap_sports_form(),
            'hd': (request.form.get('hd') or '').strip() or None,
            'ms': (request.form.get('ms') or '').strip() or None,
            'ts': (request.form.get('ts') or '').strip() or None,
        }
        with conn:
            conn.execute(
                'UPDATE lap_types SET name = ?, length_km = ?, sports = ?, '
                'hd = ?, ms = ?, ts = ? WHERE id = ? AND competition_id = ?',
                (name, fields['length_km'], fields['sports'], fields['hd'], fields['ms'],
                 fields['ts'], lap_id, cid))
            lap = conn.execute('SELECT * FROM lap_types WHERE id = ?', (lap_id,)).fetchone()
            _sync_categories(conn, lap)
        used = conn.execute(
            'SELECT COUNT(*) FROM categories WHERE lap_type_id = ?', (lap_id,)).fetchone()[0]
        return jsonify({'ok': True, 'used': used})
    finally:
        conn.close()


def laps_delete(cid, lap_id):
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        lap = conn.execute('SELECT * FROM lap_types WHERE id = ? AND competition_id = ?',
                           (lap_id, cid)).fetchone() if comp else None
        if not lap:
            flash('Круг не найден', 'error')
            return redirect(url_for('laps_list', cid=cid))
        used = conn.execute(
            'SELECT COUNT(*) FROM categories WHERE lap_type_id = ?', (lap_id,)).fetchone()[0]
        if used:
            flash('Нельзя удалить круг: он выбран в категориях', 'error')
        elif _lap_in_stages(conn, lap_id):
            flash('Нельзя удалить круг: он используется в этапах', 'error')
        else:
            with conn:
                conn.execute('DELETE FROM lap_types WHERE id = ? AND competition_id = ?', (lap_id, cid))
            flash('Круг удалён', 'success')
        return redirect(url_for('laps_list', cid=cid))
    finally:
        conn.close()


RULES = [
    ('/competitions/<int:cid>/laps', 'laps_list', laps_list, ['GET', 'POST']),
    ('/competitions/<int:cid>/laps/row', 'laps_row_save', laps_row_save, ['POST']),
    ('/competitions/<int:cid>/laps/<int:lap_id>/delete', 'laps_delete', laps_delete, ['POST']),
]
