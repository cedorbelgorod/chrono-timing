# -*- coding: utf-8 -*-
"""Штрафы: страница соревнования, добавление/правка/удаление и справочник причин."""
from datetime import datetime

from flask import flash, redirect, render_template, request, session, url_for

from chrono.db import _get_competition, get_db
from chrono.manual_helpers import _log_timing
from chrono.penalties import (
    add_reason, delete_reason, ensure_penalties_table, penalties_for_races,
    penalty_reasons, rename_reason,
)


def _can_edit():
    """Править/удалять штрафы может только администратор (главный секретарь)."""
    return session.get('role') == 'admin'


def _race_info(conn, rid):
    return conn.execute(
        'SELECT r.*, p.number, p.full_name, c.name AS category_name '
        'FROM races r JOIN participants p ON p.id = r.participant_id '
        'LEFT JOIN categories c ON c.id = p.category_id WHERE r.id = ?', (rid,)).fetchone()


def penalties_page():
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        ensure_penalties_table(conn)
        heats = conn.execute(
            "SELECT * FROM heats WHERE competition_id = ? AND status IN ('running','finished') "
            "ORDER BY (status = 'running') DESC, heat_number DESC", (cid,)).fetchall()
        heat_id = request.args.get('heat', type=int)
        if not heat_id and heats:
            heat_id = heats[0]['id']
        heat = None
        races = []
        pen_map = {}
        if heat_id:
            heat = conn.execute('SELECT * FROM heats WHERE id = ? AND competition_id = ?',
                                (heat_id, cid)).fetchone()
            if heat:
                races = conn.execute(
                    'SELECT r.*, p.number, p.full_name, c.name AS category_name '
                    'FROM races r JOIN participants p ON p.id = r.participant_id '
                    'LEFT JOIN categories c ON c.id = p.category_id '
                    'WHERE r.heat_id = ? ORDER BY p.number', (heat_id,)).fetchall()
                pen_map = penalties_for_races(conn, [r['id'] for r in races])
        reasons = penalty_reasons()
        edit_pen = None
        edit_id = request.args.get('edit', type=int)
        if edit_id:
            edit_pen = conn.execute('SELECT * FROM penalties WHERE id = ?', (edit_id,)).fetchone()
        return render_template('penalties.html', competition=comp, heats=heats, heat=heat,
                               races=races, pen_map=pen_map, reasons=reasons,
                               edit_pen=edit_pen, can_edit=_can_edit(),
                               prefill_race=request.args.get('race', type=int))
    finally:
        conn.close()


def _read_form():
    typ = (request.form.get('type') or 'time').strip()
    if typ not in ('time', 'dsq'):
        typ = 'time'
    try:
        value = int(request.form.get('value_seconds') or 0)
    except (TypeError, ValueError):
        value = 0
    if typ == 'time':
        value = max(1, min(3600, value))
    else:
        value = 0
    reason_id = request.form.get('reason_id', type=int) or None
    note = (request.form.get('note') or '').strip()[:200]
    return typ, value, reason_id, note


def _reason_name(reason_id):
    if not reason_id:
        return ''
    for reason in penalty_reasons():
        if reason['id'] == reason_id:
            return reason['name']
    return ''


def _penalty_detail(typ, value, reason_id, note):
    parts = ['DSQ' if typ == 'dsq' else f'+{value} с']
    name = _reason_name(reason_id)
    if name:
        parts.append(name)
    if note:
        parts.append(note)
    return ' · '.join(parts)


def penalty_add():
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        ensure_penalties_table(conn)
        rid = request.form.get('race_id', type=int)
        race = _race_info(conn, rid) if rid else None
        if not race or race['competition_id'] != cid:
            flash('Участник не найден', 'error')
            return redirect(url_for('penalties_page'))
        typ, value, reason_id, note = _read_form()
        judge = session.get('user')
        with conn:
            conn.execute(
                'INSERT INTO penalties (competition_id, race_id, type, value_seconds, reason_id, '
                'note, judge_login, judge_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (cid, rid, typ, value, reason_id, note, judge, session.get('user_id'),
                 datetime.now().isoformat()))
            _log_timing(conn, 'manual', 'penalty_add', True, competition_id=cid,
                        heat_id=race['heat_id'], race_id=rid,
                        participant_id=race['participant_id'], number=race['number'],
                        full_name=race['full_name'], user_login=judge,
                        detail=_penalty_detail(typ, value, reason_id, note))
        flash('Штраф добавлен', 'success')
        return redirect(url_for('penalties_page', heat=race['heat_id'], race=rid))
    finally:
        conn.close()


def penalty_edit(pid):
    if not _can_edit():
        flash('Править штрафы может только главный секретарь (админ)', 'error')
        return redirect(url_for('penalties_page'))
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        ensure_penalties_table(conn)
        old = conn.execute('SELECT * FROM penalties WHERE id = ?', (pid,)).fetchone()
        if not old or old['competition_id'] != cid:
            flash('Штраф не найден', 'error')
            return redirect(url_for('penalties_page'))
        race = _race_info(conn, old['race_id'])
        typ, value, reason_id, note = _read_form()
        judge = session.get('user')
        with conn:
            conn.execute(
                'UPDATE penalties SET type = ?, value_seconds = ?, reason_id = ?, note = ?, '
                'updated_at = ? WHERE id = ?',
                (typ, value, reason_id, note, datetime.now().isoformat(), pid))
            _log_timing(conn, 'manual', 'penalty_edit', True, competition_id=cid,
                        heat_id=race['heat_id'] if race else None, race_id=old['race_id'],
                        participant_id=race['participant_id'] if race else None,
                        number=race['number'] if race else None,
                        full_name=race['full_name'] if race else None,
                        user_login=judge,
                        detail='было: ' + _penalty_detail(old['type'], old['value_seconds'],
                                                          old['reason_id'], old['note'])
                               + '; стало: ' + _penalty_detail(typ, value, reason_id, note))
        flash('Штраф изменён', 'success')
        if race:
            return redirect(url_for('penalties_page', heat=race['heat_id']))
        return redirect(url_for('penalties_page'))
    finally:
        conn.close()


def penalty_delete(pid):
    if not _can_edit():
        flash('Удалять штрафы может только главный секретарь (админ)', 'error')
        return redirect(url_for('penalties_page'))
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        ensure_penalties_table(conn)
        old = conn.execute('SELECT * FROM penalties WHERE id = ?', (pid,)).fetchone()
        if not old or old['competition_id'] != cid:
            flash('Штраф не найден', 'error')
            return redirect(url_for('penalties_page'))
        race = _race_info(conn, old['race_id'])
        judge = session.get('user')
        with conn:
            conn.execute('DELETE FROM penalties WHERE id = ?', (pid,))
            _log_timing(conn, 'manual', 'penalty_delete', True, competition_id=cid,
                        heat_id=race['heat_id'] if race else None, race_id=old['race_id'],
                        participant_id=race['participant_id'] if race else None,
                        number=race['number'] if race else None,
                        full_name=race['full_name'] if race else None,
                        user_login=judge,
                        detail='удалён: ' + _penalty_detail(old['type'], old['value_seconds'],
                                                            old['reason_id'], old['note']))
        flash('Штраф удалён', 'success')
        if race:
            return redirect(url_for('penalties_page', heat=race['heat_id']))
        return redirect(url_for('penalties_page'))
    finally:
        conn.close()


def penalty_reasons_page():
    return render_template('penalty_reasons.html', reasons=penalty_reasons(),
                           can_edit=_can_edit())


def penalty_reason_add():
    if not _can_edit():
        flash('Справочник причин меняет только админ', 'error')
        return redirect(url_for('penalty_reasons_page'))
    if add_reason(request.form.get('name')):
        flash('Причина добавлена', 'success')
    else:
        flash('Введите название причины', 'error')
    return redirect(url_for('penalty_reasons_page'))


def penalty_reason_rename(rid):
    if not _can_edit():
        flash('Справочник причин меняет только админ', 'error')
        return redirect(url_for('penalty_reasons_page'))
    if rename_reason(rid, request.form.get('name')):
        flash('Причина переименована', 'success')
    else:
        flash('Не удалось переименовать (пусто или дубль)', 'error')
    return redirect(url_for('penalty_reasons_page'))


def penalty_reason_delete(rid):
    if not _can_edit():
        flash('Справочник причин меняет только админ', 'error')
        return redirect(url_for('penalty_reasons_page'))
    delete_reason(rid)
    flash('Причина удалена', 'success')
    return redirect(url_for('penalty_reasons_page'))


RULES = [
    ('/penalties', 'penalties_page', penalties_page, ['GET']),
    ('/penalties/add', 'penalty_add', penalty_add, ['POST']),
    ('/penalties/<int:pid>/edit', 'penalty_edit', penalty_edit, ['POST']),
    ('/penalties/<int:pid>/delete', 'penalty_delete', penalty_delete, ['POST']),
    ('/penalties/reasons', 'penalty_reasons_page', penalty_reasons_page, ['GET']),
    ('/penalties/reasons/add', 'penalty_reason_add', penalty_reason_add, ['POST']),
    ('/penalties/reasons/<int:rid>/rename', 'penalty_reason_rename', penalty_reason_rename, ['POST']),
    ('/penalties/reasons/<int:rid>/delete', 'penalty_reason_delete', penalty_reason_delete, ['POST']),
]
