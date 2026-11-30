# -*- coding: utf-8 -*-
"""Маршруты ручного хронометража и табло старта."""

import sqlite3
from datetime import datetime, timedelta

from flask import flash, jsonify, redirect, render_template, request, session, url_for

from chrono.db import (_db_key, _get_competition, get_db)
from chrono.settings import (_comp_format)
from chrono.timing import (
    _build_merged_laps, _manual_start_queue, _manual_start_state, _process_race_finish,
    _running_itt_heat, _start_heat, maybe_finish_heat,
)
from chrono.manual_helpers import (_finished_races, _get_manual_data, _log_timing, _push_manual_log)


def manual_page():
    conn = get_db()
    try:
        comp = _get_competition(conn)
        selected_cid = comp['id']
        race_fmt = _comp_format(comp)
        if race_fmt == 'itt' and (request.args.get('mode') or '').strip() == 'start':
            state = _manual_start_state(conn, selected_cid)
            return render_template('manual_start.html', competition=comp, state=state)
        competition, active_races = _get_manual_data(conn, selected_cid)
        finished_races = _finished_races(conn, selected_cid)
        # id соревнований в разных базах одинаковые — разделяем по слагу/пути базы
        comp_key = session.get('comp') or _db_key(conn)
        if competition:
            if session.get('manual_key') != comp_key:
                session.pop('manual_log', None)
                session.pop('manual_last', None)
                session.pop('last_action', None)
                session['manual_key'] = comp_key
            session.pop('manual_cid', None)
        else:
            session.pop('manual_log', None)
            session.pop('manual_last', None)
            session.pop('last_action', None)
            session.pop('manual_key', None)
            session.pop('manual_cid', None)
        return render_template('manual.html', competition=competition, active_races=active_races,
                               finished_races=finished_races,
                               last=session.get('manual_last'), log=session.get('manual_log', []),
                               race_format=race_fmt)
    finally: conn.close()


def manual_start_data():
    """JSON для табло раздельного старта."""
    cid = request.args.get('cid', type=int)
    conn = get_db()
    try:
        if not cid:
            comp = _get_competition(conn)
            cid = comp['id']
        return jsonify(_manual_start_state(conn, cid))
    finally:
        conn.close()


def manual_start_action():
    """СТАРТ / Пропустить / отмена старта на табло разделки."""
    cid = request.form.get('competition_id', type=int)
    action = (request.form.get('action') or '').strip()
    judge = session.get('user')
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone() if cid else None
        if not comp:
            return jsonify({'ok': False, 'message': 'Соревнование не найдено'}), 404
        if _comp_format(comp) != 'itt':
            return jsonify({'ok': False, 'message': 'Это соревнование не раздельного типа'}), 400
        heat = _running_itt_heat(conn, cid)
        if not heat and action in ('reorder', 'begin'):
            heat = conn.execute(
                "SELECT * FROM heats WHERE competition_id = ? AND status = 'pending' AND format = 'itt' "
                'ORDER BY heat_number ASC LIMIT 1', (cid,)).fetchone()
        if not heat:
            return jsonify({'ok': False, 'message': 'Нет запущенного старта'}), 400
        hid = heat['id']
        now = datetime.now()
        now_iso = now.isoformat()

        if action == 'reorder':
            pid = request.form.get('pid', type=int)
            direction = (request.form.get('direction') or '').strip()
            ids = [r['participant_id'] for r in _manual_start_queue(conn, hid)]
            if pid not in ids:
                return jsonify({'ok': False, 'message': 'Этот участник уже стартовал'})
            i = ids.index(pid)
            if direction == 'up' and i > 0:
                ids[i - 1], ids[i] = ids[i], ids[i - 1]
            elif direction == 'down' and i < len(ids) - 1:
                ids[i + 1], ids[i] = ids[i], ids[i + 1]
            elif direction == 'top':
                ids.insert(0, ids.pop(i))
            elif direction == 'bottom':
                ids.append(ids.pop(i))
            with conn:
                for pos, x in enumerate(ids, start=1):
                    conn.execute('UPDATE heat_participants SET sort_order = ? '
                                 'WHERE heat_id = ? AND participant_id = ?', (pos, hid, x))
            return jsonify({'ok': True, 'message': 'Порядок старта сохранён'})

        if action == 'begin':
            if heat['status'] != 'pending':
                return jsonify({'ok': False, 'message': 'Старт уже запущен'})
            active = _start_heat(conn, heat)
            if active is None:
                return jsonify({'ok': False, 'message': 'Некому стартовать: нет участников с номерами'})
            _log_timing(conn, 'manual', 'heat_start', True, competition_id=cid, heat_id=hid,
                        user_login=judge, detail=f'Старт №{heat["heat_number"]} запущен с табло')
            return jsonify({'ok': True, 'message': f'Старт №{heat["heat_number"]} запущен'})

        if heat['status'] != 'running':
            return jsonify({'ok': False,
                            'message': 'Старт ещё не запущен — сначала нажмите «Начать старт»'})

        if action == 'undo':
            last = conn.execute(
                'SELECT r.*, p.number, p.full_name FROM races r JOIN participants p ON p.id = r.participant_id '
                "WHERE r.heat_id = ? AND r.status = 'running' ORDER BY r.start_time DESC LIMIT 1", (hid,)).fetchone()
            if not last:
                return jsonify({'ok': False, 'message': 'Нет стартов для отмены'})
            marks = conn.execute('SELECT COUNT(*) FROM laps WHERE race_id = ?', (last['id'],)).fetchone()[0]
            marks += conn.execute('SELECT COUNT(*) FROM auto_laps WHERE race_id = ?', (last['id'],)).fetchone()[0]
            if marks:
                return jsonify({'ok': False, 'message': f'У №{last["number"]} уже есть отметки — сначала отмените финиш'})
            with conn:
                conn.execute('DELETE FROM races WHERE id = ?', (last['id'],))
                _log_timing(conn, 'manual', 'undo_start', True, competition_id=cid, heat_id=hid,
                            participant_id=last['participant_id'], number=last['number'],
                            full_name=last['full_name'], user_login=judge, detail='Старт отменён (разделка)')
            return jsonify({'ok': True, 'message': f'Старт отменён: №{last["number"]} {last["full_name"]}'})

        nxt = _manual_start_queue(conn, hid)
        nxt = nxt[0] if nxt else None
        if not nxt:
            return jsonify({'ok': False, 'message': 'Все участники старта уже стартовали или отмечены'})

        if action == 'skip':
            with conn:
                conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) '
                    "VALUES (?, ?, ?, ?, ?, ?, 'dns')",
                    (nxt['participant_id'], cid, hid, nxt['laps_total'] or 1, nxt['laps_total'] or 1, now_iso))
                conn.execute("UPDATE heat_participants SET status = 'dns' WHERE heat_id = ? AND participant_id = ?",
                             (hid, nxt['participant_id']))
                _log_timing(conn, 'manual', 'skip', True, competition_id=cid, heat_id=hid,
                            participant_id=nxt['participant_id'], number=nxt['number'],
                            full_name=nxt['full_name'], user_login=judge, detail='Пропуск (DNS) в разделке')
                maybe_finish_heat(conn, hid)
            return jsonify({'ok': True, 'message': f'Пропущен: №{nxt["number"]} {nxt["full_name"]}'})

        if action != 'start':
            return jsonify({'ok': False, 'message': 'Неизвестное действие'}), 400

        with conn:
            conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) '
                "VALUES (?, ?, ?, ?, ?, ?, 'running')",
                (nxt['participant_id'], cid, hid, nxt['laps_total'] or 1, nxt['laps_total'] or 1, now_iso))
            _log_timing(conn, 'manual', 'start', True, competition_id=cid, heat_id=hid,
                        participant_id=nxt['participant_id'], number=nxt['number'],
                        full_name=nxt['full_name'], user_login=judge, detail='Старт (разделка)')
        return jsonify({'ok': True, 'message': f'Старт: №{nxt["number"]} {nxt["full_name"]}',
                        'number': nxt['number'], 'time': now.strftime('%H:%M:%S')})
    finally:
        conn.close()


def manual_active():
    cid = request.args.get('cid', type=int)
    if not cid: return '', 400
    conn = get_db()
    try:
        competition, active_races = _get_manual_data(conn, cid)
        if not competition: return '', 404
        comp_key = session.get('comp') or _db_key(conn)
        if session.get('manual_key') != comp_key:
            session.pop('manual_log', None)
            session.pop('manual_last', None)
            session.pop('last_action', None)
            session['manual_key'] = comp_key
        return render_template('_manual_active.html', competition=competition, active_races=active_races,
                               finished_races=_finished_races(conn, cid),
                               last=session.get('manual_last'), log=session.get('manual_log', []))
    finally: conn.close()


def _parse_numbers(raw):
    """Разбирает ввод: «8,15» / «8.15» / «8» → ([8, 15], None)."""
    text = (raw or '').strip()
    if not text:
        return [], 'Пустой номер'
    parts = [p.strip() for p in text.replace('.', ',').split(',')]
    parts = [p for p in parts if p]
    if not parts:
        return [], 'Пустой номер'
    numbers = []
    for part in parts:
        try:
            value = int(part)
        except ValueError:
            return [], f'«{part}» — не число'
        if value <= 0:
            return [], f'«{part}» — неверный номер'
        numbers.append(value)
    return numbers, None


def _manual_record(conn, cid, number_int, now, judge, judge_id):
    """Одна отметка (круг или финиш) на заданное время.

    Используется и одиночным вводом, и массовым (несколько номеров через запятую).
    """
    now_ts = now.strftime('%H:%M:%S')
    action_ts = now.isoformat()
    race = conn.execute(
        'SELECT r.*, p.full_name, h.min_lap_time FROM races r '
        'JOIN participants p ON p.id = r.participant_id '
        'JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND p.number = ? AND r.status = "running" '
        'ORDER BY r.start_time DESC LIMIT 1', (cid, number_int)).fetchone()
    if not race:
        with conn:
            _log_timing(conn, 'manual', 'lap', False, reason='Участник не найден среди активных',
                        competition_id=cid, number=number_int, user_login=judge)
        return {'ok': False, 'number': number_int, 'full_name': None,
                'message': 'не найден среди активных', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False}

    min_lap = race['min_lap_time'] if race['min_lap_time'] is not None else 0
    merged = _build_merged_laps(conn, race['id'], min_lap)
    laps_done = len(merged)

    if laps_done < race['laps_total']:
        last_time = (datetime.fromisoformat(merged[-1]['time']) if merged
                     else datetime.fromisoformat(race['start_time']))
        spent = (now - last_time).total_seconds()
        if spent < min_lap:
            with conn:
                _log_timing(conn, 'manual', 'lap', False, reason='Слишком быстрый круг',
                            competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                            participant_id=race['participant_id'], number=number_int,
                            full_name=race['full_name'], user_login=judge,
                            detail=f'{spent:.1f} с < {min_lap} с')
            return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                    'message': f'слишком быстро (< {min_lap} с). Отменено',
                    'time': now_ts, 'action_ts': action_ts, 'is_finish': False}

        is_last_lap = (laps_done + 1) == race['laps_total']
        try:
            with conn:
                lap_id = conn.execute(
                    'INSERT INTO laps (race_id, lap_number, lap_time, user_id, user_login) '
                    'VALUES (?, ?, ?, ?, ?)',
                    (race['id'], laps_done + 1, now.isoformat(), judge_id, judge)).lastrowid
                if is_last_lap:
                    _process_race_finish(conn, race, now.isoformat(), force=False)
                _log_timing(conn, 'manual', 'finish' if is_last_lap else 'lap', True,
                            competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                            participant_id=race['participant_id'], number=number_int,
                            full_name=race['full_name'], user_login=judge,
                            detail=f'Круг {laps_done + 1}/{race["laps_total"]}')
        except sqlite3.IntegrityError:
            # два судьи одновременно нажали одну и ту же отметку: второй — конфликт
            return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                    'message': 'отметка уже применена другим судьёй',
                    'time': now_ts, 'action_ts': action_ts, 'is_finish': False}
        if is_last_lap:
            session['last_action'] = {'type': 'finish', 'id': race['id'], 'lap_id': lap_id,
                                      'time': now.timestamp()}
            return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
                    'action': f'ФИНИШ (круг {laps_done + 1}/{race["laps_total"]})',
                    'time': now_ts, 'action_ts': action_ts, 'is_finish': True,
                    'race_id': race['id']}
        session['last_action'] = {'type': 'lap', 'id': lap_id, 'time': now.timestamp()}
        return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
                'action': f'Круг {laps_done + 1}/{race["laps_total"]}',
                'time': now_ts, 'action_ts': action_ts, 'is_finish': False,
                'race_id': race['id']}

    # все круги уже пройдены — дополнительная отметка закрывает финиш
    with conn:
        _process_race_finish(conn, race, now.isoformat(), force=False)
        _log_timing(conn, 'manual', 'finish', True, competition_id=cid,
                    heat_id=race['heat_id'], race_id=race['id'],
                    participant_id=race['participant_id'], number=number_int,
                    full_name=race['full_name'], user_login=judge,
                    detail=f'Финиш (кругов {laps_done}/{race["laps_total"]})')
    session['last_action'] = {'type': 'finish', 'id': race['id'], 'time': now.timestamp()}
    return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
            'action': 'ФИНИШ', 'time': now_ts, 'action_ts': action_ts, 'is_finish': True,
            'race_id': race['id']}


def manual_action():
    cid = request.form.get('competition_id', type=int)
    number_str = request.form.get('number', '').strip()
    def back(): return redirect(url_for('manual_page', cid=cid)) if cid else redirect(url_for('manual_page'))
    if not cid or not number_str: return back()
    _now = datetime.now()
    judge = session.get('user'); judge_id = session.get('user_id')
    conn = get_db()
    try:
        numbers, error = _parse_numbers(number_str)
        if error:
            now_ts = _now.strftime('%H:%M:%S')
            last = {'ok': False, 'number': number_str, 'message': error,
                    'time': now_ts, 'action_ts': _now.isoformat(), 'is_finish': False}
            with conn:
                _log_timing(conn, 'manual', 'lap', False, reason=error,
                            competition_id=cid, number=number_str, user_login=judge)
            session['manual_last'] = last; _push_manual_log(last)
            if request.form.get('json') == '1': return jsonify(last)
            return back()

        # дубли убираем, порядок сохраняем
        unique = []
        for n in numbers:
            if n not in unique:
                unique.append(n)
        dropped = len(numbers) - len(unique)
        is_mass = len(unique) > 1

        results = []
        for index, number in enumerate(unique):
            results.append(_manual_record(conn, cid, number,
                                          _now + timedelta(seconds=0.1 * index),
                                          judge, judge_id))

        if not is_mass:
            last = results[0]
            session['manual_last'] = last
            _push_manual_log(last)
            if request.form.get('json') == '1': return jsonify(last)
            return back()

        # массовый ввод: в журнал — каждая отметка, время первой = момент ввода
        for result in results:
            _push_manual_log(result)
        applied = [r['number'] for r in results if r['ok']]
        failed = [r['number'] for r in results if not r['ok']]
        parts = [f'Массовый ввод: {len(applied)} из {len(results)}']
        if failed:
            parts.append('не отмечены: ' + ', '.join(str(n) for n in failed))
        if dropped:
            parts.append(f'дубли пропущены: {dropped}')
        message = '; '.join(parts)
        summary = {
            'ok': bool(applied), 'mass': True, 'number': number_str, 'message': message,
            'action': f'Массовый ввод ({len(results)})', 'time': results[-1]['time'],
            'action_ts': results[-1]['action_ts'],
            'is_finish': any(r.get('is_finish') for r in results),
            'applied': applied, 'failed': failed,
        }
        session['manual_last'] = summary
        if request.form.get('json') == '1':
            return jsonify(summary)
        return back()
    finally:
        conn.close()


def _manual_race(conn, rid):
    """Заезд текущего соревнования (защита от чужих id)."""
    comp = _get_competition(conn)
    if not comp:
        return None, None
    race = conn.execute('SELECT * FROM races WHERE id = ?', (rid,)).fetchone()
    if not race or race['competition_id'] != comp['id']:
        return None, None
    return comp, race


def _race_person(conn, race):
    return conn.execute('SELECT number, full_name FROM participants WHERE id = ?',
                        (race['participant_id'],)).fetchone()


def manual_race_undo(rid):
    """Отменить последнее действие по участнику (меню карточки в хронометраже)."""
    judge = session.get('user')
    conn = get_db()
    try:
        comp, race = _manual_race(conn, rid)
        if not race:
            return jsonify({'ok': False, 'message': 'Участник не найден'}), 404
        person = _race_person(conn, race)
        last = conn.execute('SELECT * FROM laps WHERE race_id = ? ORDER BY lap_number DESC LIMIT 1',
                            (rid,)).fetchone()
        was_finished = race['status'] == 'ok'
        if not last and not was_finished:
            return jsonify({'ok': False, 'message': 'Нечего отменять'})
        detail = 'Отменён финиш' if was_finished else 'Отменён последний круг'
        if last:
            detail += f' (К{last["lap_number"]}, {last["lap_time"][11:19]})'
        with conn:
            if last:
                conn.execute('DELETE FROM laps WHERE id = ?', (last['id'],))
            if was_finished:
                conn.execute("UPDATE races SET finish_time = NULL, status = 'running', laps_behind = 0 WHERE id = ?",
                             (rid,))
                h = conn.execute('SELECT status FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()
                if h and h['status'] == 'finished':
                    conn.execute("UPDATE heats SET status = 'running', finished_at = NULL WHERE id = ?",
                                 (race['heat_id'],))
            _log_timing(conn, 'manual', 'undo', True, competition_id=comp['id'],
                        heat_id=race['heat_id'], race_id=rid,
                        participant_id=race['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=judge, detail=detail)
        return jsonify({'ok': True, 'message': detail})
    finally:
        conn.close()


def manual_race_dnf(rid):
    """DNF из хронометража. Вернуть участника можно только со страницы «Старты»."""
    judge = session.get('user')
    conn = get_db()
    try:
        comp, race = _manual_race(conn, rid)
        if not race:
            return jsonify({'ok': False, 'message': 'Участник не найден'}), 404
        if race['status'] == 'dnf':
            return jsonify({'ok': False, 'message': 'Участник уже в DNF'})
        if race['status'] != 'running':
            return jsonify({'ok': False, 'message': 'Участник уже финишировал'})
        person = _race_person(conn, race)
        with conn:
            conn.execute("UPDATE races SET status = 'dnf', finish_time = NULL, laps_behind = 0 WHERE id = ?",
                         (rid,))
            _log_timing(conn, 'manual', 'dnf', True, competition_id=comp['id'],
                        heat_id=race['heat_id'], race_id=rid,
                        participant_id=race['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=judge, detail='DNF с хронометража')
        return jsonify({'ok': True, 'message': 'DNF поставлен'})
    finally:
        conn.close()


def manual_undo():
    action = session.get('last_action'); cid = request.form.get('competition_id', type=int)
    judge = session.get('user')
    def back(): return redirect(url_for('manual_page', cid=cid)) if cid else redirect(url_for('manual_page'))

    def log_outside(ok, reason=None, detail=None):
        c = get_db()
        try:
            with c:
                _log_timing(c, 'manual', 'undo', ok, reason=reason, competition_id=cid,
                            user_login=judge, detail=detail)
        finally: c.close()

    if not action:
        flash('Нечего отменять', 'error'); log_outside(False, 'Нечего отменять'); return back()
    conn = get_db()
    try:
        if action['type'] == 'lap':
            lap = conn.execute('SELECT * FROM laps WHERE id = ?', (action['id'],)).fetchone()
            if lap:
                race = conn.execute('SELECT * FROM races WHERE id = ?', (lap['race_id'],)).fetchone()
                with conn:
                    conn.execute('DELETE FROM laps WHERE id = ?', (action['id'],))
                    if race['finish_time']:
                        conn.execute("UPDATE races SET finish_time = NULL, status = 'running', laps_behind = 0 WHERE id = ?", (race['id'],))
                        if conn.execute('SELECT status FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()['status'] == 'finished': conn.execute("UPDATE heats SET status = 'running', finished_at = NULL WHERE id = ?", (race['heat_id'],))
                    _log_timing(conn, 'manual', 'undo', True, competition_id=cid, heat_id=race['heat_id'],
                                race_id=race['id'], participant_id=race['participant_id'], user_login=judge,
                                detail='Отменён последний круг')
                flash('Последний круг отменён', 'success')
            else:
                flash('Круг не найден', 'error')
                with conn:
                    _log_timing(conn, 'manual', 'undo', False, reason='Круг не найден', competition_id=cid, user_login=judge)
        elif action['type'] == 'finish':
            race = conn.execute('SELECT * FROM races WHERE id = ?', (action['id'],)).fetchone()
            if race and race['status'] == 'ok':
                lap_id = action.get('lap_id')
                with conn:
                    # финишным был последний круг — убираем его, иначе повторный финиш
                    # засчитает лишний круг
                    if lap_id:
                        lap = conn.execute('SELECT * FROM laps WHERE id = ? AND race_id = ?',
                                           (lap_id, race['id'])).fetchone()
                        if lap:
                            conn.execute('DELETE FROM laps WHERE id = ?', (lap_id,))
                    conn.execute("UPDATE races SET finish_time = NULL, status = 'running', laps_behind = 0 WHERE id = ?", (race['id'],))
                    if conn.execute('SELECT status FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()['status'] == 'finished': conn.execute("UPDATE heats SET status = 'running', finished_at = NULL WHERE id = ?", (race['heat_id'],))
                    _log_timing(conn, 'manual', 'undo', True, competition_id=cid, heat_id=race['heat_id'],
                                race_id=race['id'], participant_id=race['participant_id'], user_login=judge,
                                detail='Отменён финиш' + (' и последний круг' if action.get('lap_id') else ''))
                flash('Финиш отменён' + (' (последний круг убран)' if action.get('lap_id') else ''), 'success')
            else:
                flash('Заезд не найден', 'error')
                with conn:
                    _log_timing(conn, 'manual', 'undo', False, reason='Заезд не найден', competition_id=cid, user_login=judge)
        session.pop('last_action', None); return back()
    finally: conn.close()


RULES = [
    ('/manual', 'manual_page', manual_page, ['GET']),
    ('/manual/start/data', 'manual_start_data', manual_start_data, ['GET']),
    ('/manual/start/action', 'manual_start_action', manual_start_action, ['POST']),
    ('/manual/active', 'manual_active', manual_active, ['GET']),
    ('/manual/action', 'manual_action', manual_action, ['POST']),
    ('/manual/undo', 'manual_undo', manual_undo, ['POST']),
    ('/manual/race/<int:rid>/undo', 'manual_race_undo', manual_race_undo, ['POST']),
    ('/manual/race/<int:rid>/dnf', 'manual_race_dnf', manual_race_dnf, ['POST']),
]
