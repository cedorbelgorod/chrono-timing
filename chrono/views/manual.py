# -*- coding: utf-8 -*-
"""Маршруты ручного хронометража и табло старта."""

import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta

from flask import flash, jsonify, redirect, render_template, request, session, url_for

from chrono.db import (_db_key, _get_competition, get_db)
from chrono.settings import (_comp_format)
from chrono.timing import (
    _build_merged_laps, _manual_start_queue, _manual_start_state, _process_race_finish,
    _running_itt_heat, _start_heat, maybe_finish_heat,
)
from chrono.manual_helpers import (_finished_races, _get_manual_data, _log_timing, _manual_log_total, _push_manual_log)
from chrono.checkpoints import (allowed_checkpoints, can_use_checkpoint, heat_checkpoint_ids,
                                lap_for_checkpoint, last_split, user_checkpoint_ids)
from chrono import triathlon


_MARK_LOCK = threading.Lock()
_MARK_HISTORY = {}
MARK_RATE_LIMIT = 10


def _allow_marks(key, count=1):
    """Не более MARK_RATE_LIMIT отметок в секунду на одного судью."""
    now = time.monotonic()
    with _MARK_LOCK:
        q = _MARK_HISTORY.setdefault(key, deque())
        while q and now - q[0] >= 1.0:
            q.popleft()
        if len(q) + max(1, count) > MARK_RATE_LIMIT:
            return False
        q.extend([now] * max(1, count))
        if len(_MARK_HISTORY) > 512:
            for k in list(_MARK_HISTORY):
                if not _MARK_HISTORY[k]:
                    _MARK_HISTORY.pop(k, None)
        return True


def reset_mark_limits():
    with _MARK_LOCK:
        _MARK_HISTORY.clear()


def manual_page():
    conn = get_db()
    try:
        comp = _get_competition(conn)
        selected_cid = comp['id']
        race_fmt = _comp_format(comp)
        if race_fmt == 'itt' and (request.args.get('mode') or '').strip() == 'start':
            state = _manual_start_state(conn, selected_cid)
            return render_template('manual_start.html', competition=comp, state=state)
        _comp_key = session.get('comp') or _db_key(conn)
        if session.get('manual_key') not in (None, _comp_key):
            session.pop('manual_point', None)
        points = allowed_checkpoints(conn, selected_cid, session.get('user_id'),
                                     bool(session.get('is_admin')), active_only=True)
        assigned = user_checkpoint_ids(conn, session.get('user_id'))
        raw_point = request.args.get('point')
        selected_point = None
        choose_point = False
        if raw_point is not None:
            if raw_point in ('', 'finish', '0'):
                session['manual_point'] = 0
            else:
                try:
                    requested = int(raw_point)
                except ValueError:
                    requested = 0
                selected_point = next((p for p in points if p['id'] == requested), None)
                if selected_point:
                    session['manual_point'] = selected_point['id']
        else:
            remembered = session.get('manual_point')
            if remembered == 0:
                selected_point = None
            elif remembered:
                selected_point = next((p for p in points if p['id'] == remembered), None)
            if not selected_point and len(points) > 1:
                choose_point = True
            elif not selected_point and len(points) == 1:
                selected_point = points[0]
                session['manual_point'] = selected_point['id']
        competition, active_races = _get_manual_data(conn, selected_cid,
                                                      selected_point['id'] if selected_point else None)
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
                               log_total=_manual_log_total(conn, selected_cid),
                               race_format=race_fmt, checkpoints=points,
                               selected_point=selected_point, restricted=bool(assigned),
                               choose_point=choose_point)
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

        if action == 'mass_stage_start':
            stage_id = request.form.get('stage_id', type=int)
            stage_ord = request.form.get('stage_ord', type=int)
            with conn:
                result = triathlon.mass_start_stage(conn, heat, stage_id=stage_id,
                                                    ord_=stage_ord, now_iso=now_iso)
                if result.get('ok'):
                    _log_timing(conn, 'manual', 'mass_stage_start', True,
                                competition_id=cid, heat_id=hid, user_login=judge,
                                detail=result.get('message'))
            return jsonify({'ok': bool(result.get('ok')),
                            'message': result.get('message') or ''})

        if action == 'undo':
            last = conn.execute(
                'SELECT r.*, p.number, p.full_name FROM races r JOIN participants p ON p.id = r.participant_id '
                "WHERE r.heat_id = ? AND r.status = 'running' ORDER BY r.start_time DESC LIMIT 1", (hid,)).fetchone()
            if not last:
                return jsonify({'ok': False, 'message': 'Нет стартов для отмены'})
            marks = conn.execute('SELECT COUNT(*) FROM laps WHERE race_id = ?', (last['id'],)).fetchone()[0]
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
                cur = conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) '
                    "VALUES (?, ?, ?, ?, ?, ?, 'dns')",
                    (nxt['participant_id'], cid, hid, nxt['laps_total'] or 1, nxt['laps_total'] or 1, now_iso))
                if triathlon.heat_kind(conn, hid) == 'triathlon':
                    race_row = conn.execute('SELECT * FROM races WHERE id = ?',
                                            (cur.lastrowid,)).fetchone()
                    triathlon.ensure_race_stages(conn, race_row, heat)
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
            cur = conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) '
                "VALUES (?, ?, ?, ?, ?, ?, 'running')",
                (nxt['participant_id'], cid, hid, nxt['laps_total'] or 1, nxt['laps_total'] or 1, now_iso))
            if triathlon.heat_kind(conn, hid) == 'triathlon':
                race_row = conn.execute('SELECT * FROM races WHERE id = ?',
                                        (cur.lastrowid,)).fetchone()
                triathlon.ensure_race_stages(conn, race_row, heat)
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
        point_id = request.args.get('point', type=int)
        if point_id:
            allowed = [p['id'] for p in allowed_checkpoints(
                conn, cid, session.get('user_id'), bool(session.get('is_admin')), active_only=True)]
            if point_id not in allowed:
                return '', 403
        competition, active_races = _get_manual_data(conn, cid, point_id)
        if not competition: return '', 404
        comp_key = session.get('comp') or _db_key(conn)
        if session.get('manual_key') != comp_key:
            session.pop('manual_log', None)
            session.pop('manual_last', None)
            session.pop('last_action', None)
            session['manual_key'] = comp_key
        point = conn.execute('SELECT * FROM checkpoints WHERE id = ? AND competition_id = ?',
                             (point_id, cid)).fetchone() if point_id else None
        return render_template('_manual_active.html', competition=competition, active_races=active_races,
                               finished_races=_finished_races(conn, cid),
                               last=session.get('manual_last'), log=session.get('manual_log', []),
                               log_total=_manual_log_total(conn, cid),
                               selected_point=point)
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


def _finished_race_for_number(conn, cid, number_int):
    """Есть ли у номера уже завершённый заезд — для понятного «уже финишировал»."""
    return conn.execute(
        "SELECT r.id, p.full_name FROM races r "
        "JOIN participants p ON p.id = r.participant_id "
        "WHERE r.competition_id = ? AND p.number = ? AND r.status = 'ok' "
        "ORDER BY r.id DESC LIMIT 1", (cid, number_int)).fetchone()


def _manual_record(conn, cid, number_int, now, judge, judge_id):
    """Одна отметка (круг или финиш) на заданное время.

    Используется и одиночным вводом, и массовым (несколько номеров через запятую).
    """
    now_ts = now.strftime('%H:%M:%S')
    action_ts = now.isoformat()
    race = conn.execute(
        'SELECT r.*, p.full_name, p.category_id, h.min_lap_time, h.kind, h.transit_mode, h.auto_next_start '
        'FROM races r '
        'JOIN participants p ON p.id = r.participant_id '
        'JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND p.number = ? AND r.status = "running" '
        'ORDER BY r.start_time DESC LIMIT 1', (cid, number_int)).fetchone()
    if not race:
        with conn:
            finished = _finished_race_for_number(conn, cid, number_int)
        if finished:
            return {'ok': False, 'number': number_int, 'full_name': finished['full_name'],
                    'message': 'участник уже финишировал', 'time': now_ts,
                    'action_ts': action_ts, 'is_finish': False}
        _log_timing(conn, 'manual', 'lap', False, reason='Участник не найден среди активных',
                        competition_id=cid, number=number_int, user_login=judge)
        return {'ok': False, 'number': number_int, 'full_name': None,
                'message': 'не найден среди активных', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False}

    if (race['kind'] or 'single') == 'triathlon':
        return _manual_record_triathlon(conn, cid, race, now, judge, judge_id,
                                        now_ts, action_ts, number_int)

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
                    'message': f'слишком быстро: менее {min_lap} с. Отметка отменена',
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
                    'message': 'Дубль: отметка уже применена другим судьёй',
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


def _manual_record_triathlon(conn, cid, race, now, judge, judge_id,
                             now_ts, action_ts, number_int):
    """Отметка круга в текущем running-этапе триатлонного заезда.

    Этап не завершается автоматически: границу этапа ставит судья кнопкой
    «Завершить этап» (stage_finish), чтобы зафиксировать вход в транзит.
    """
    with conn:
        triathlon.ensure_race_stages(conn, race)
    stage = triathlon.current_race_stage(conn, race['id'])
    if not stage:
        msg = 'этап не запущен — сначала старт этапа или выход из транзита'
        _log_timing(conn, 'manual', 'lap', False, reason=msg,
                    competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                    participant_id=race['participant_id'], number=number_int,
                    full_name=race['full_name'], user_login=judge)
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': msg, 'time': now_ts, 'action_ts': action_ts, 'is_finish': False}
    stage_total = triathlon.effective_stage_laps(
        conn, race['category_id'], stage['heat_stage_id'])
    stage_done = triathlon.stage_laps_done(conn, race['id'], stage['heat_stage_id'])
    if stage_done >= stage_total:
        msg = 'все круги этапа отмечены — нажмите «Завершить этап»'
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': msg, 'time': now_ts, 'action_ts': action_ts, 'is_finish': False}
    last_lap = conn.execute(
        'SELECT lap_time FROM laps WHERE race_id = ? AND stage_id = ? '
        'ORDER BY lap_number DESC LIMIT 1',
        (race['id'], stage['heat_stage_id'])).fetchone()
    last_iso = last_lap['lap_time'] if last_lap else (stage['start_time'] or race['start_time'])
    min_lap = race['min_lap_time'] if race['min_lap_time'] is not None else 0
    try:
        spent = (now - datetime.fromisoformat(last_iso)).total_seconds()
    except (TypeError, ValueError):
        spent = None
    if min_lap and spent is not None and spent < min_lap:
        with conn:
            _log_timing(conn, 'manual', 'lap', False, reason='Слишком быстрый круг',
                        competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'], number=number_int,
                        full_name=race['full_name'], user_login=judge,
                        detail=f'{spent:.1f} с < {min_lap} с')
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': f'слишком быстро: менее {min_lap} с. Отметка отменена',
                'time': now_ts, 'action_ts': action_ts, 'is_finish': False}
    global_done = conn.execute(
        'SELECT COUNT(*) AS c FROM laps WHERE race_id = ?', (race['id'],)).fetchone()['c']
    try:
        with conn:
            lap_id = conn.execute(
                'INSERT INTO laps (race_id, lap_number, lap_time, user_id, user_login, stage_id) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (race['id'], global_done + 1, now.isoformat(), judge_id, judge,
                 stage['heat_stage_id'])).lastrowid
            _log_timing(conn, 'manual', 'lap', True,
                        competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'], number=number_int,
                        full_name=race['full_name'], user_login=judge,
                        detail=f'Этап {stage["ord"]}: круг {stage_done + 1}/{stage_total}')
    except sqlite3.IntegrityError:
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'Дубль: отметка уже применена другим судьёй',
                'time': now_ts, 'action_ts': action_ts, 'is_finish': False}
    session['last_action'] = {'type': 'lap', 'id': lap_id, 'time': now.timestamp()}
    return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
            'action': f'Этап {stage["ord"]} · Круг {stage_done + 1}/{stage_total}',
            'time': now_ts, 'action_ts': action_ts, 'is_finish': False,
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

        rate_key = (cid, judge_id or judge or 'anon')
        if not _allow_marks(rate_key, len(unique)):
            msg = f'Не более {MARK_RATE_LIMIT} отметок в секунду'
            last = {'ok': False, 'number': number_str, 'message': msg,
                    'time': _now.strftime('%H:%M:%S'), 'action_ts': _now.isoformat(),
                    'is_finish': False, 'rate_limited': True}
            with conn:
                _log_timing(conn, 'manual', 'lap', False, reason=msg,
                            competition_id=cid, number=number_str, user_login=judge)
            session['manual_last'] = last
            _push_manual_log(last)
            if request.form.get('json') == '1':
                return jsonify(last), 429
            flash(msg, 'error')
            return back()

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


def _manual_checkpoint_record(conn, cid, number_int, checkpoint_id, now, judge, judge_id, is_admin=False):
    """Одна отметка на промежуточной отсечке."""
    now_ts = now.strftime('%H:%M:%S')
    action_ts = now.isoformat()
    race = conn.execute(
        'SELECT r.*, p.full_name, p.number, h.min_lap_time, r.heat_id AS race_heat_id '
        'FROM races r JOIN participants p ON p.id = r.participant_id '
        'JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND p.number = ? AND r.status = "running" '
        'ORDER BY r.start_time DESC LIMIT 1', (cid, number_int)).fetchone()
    if not race:
        with conn:
            finished = _finished_race_for_number(conn, cid, number_int)
        if finished:
            return {'ok': False, 'number': number_int, 'full_name': finished['full_name'],
                    'message': 'участник уже финишировал', 'time': now_ts,
                    'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}
        _log_timing(conn, 'manual', 'checkpoint', False,
                        reason='Участник не найден среди активных', competition_id=cid,
                        number=number_int, user_login=judge)
        return {'ok': False, 'number': number_int, 'full_name': None,
                'message': 'не найден среди активных', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    checkpoint = conn.execute(
        'SELECT * FROM checkpoints WHERE id = ? AND competition_id = ? AND active = 1',
        (checkpoint_id, cid)).fetchone()
    if not checkpoint:
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'отсечка не найдена или отключена', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    heat_cps = heat_checkpoint_ids(conn, race['heat_id'])
    if checkpoint_id not in heat_cps:
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'отсечка не выбрана для этого старта', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}
    if not can_use_checkpoint(conn, judge_id, is_admin, checkpoint_id):
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'нет доступа к этой отсечке', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    min_lap = race['min_lap_time'] if race['min_lap_time'] is not None else 0
    merged = _build_merged_laps(conn, race['id'], min_lap)
    laps_done = len(merged)
    lap = lap_for_checkpoint(conn, race, checkpoint_id, laps_done)
    total = race['laps_total'] or 1
    if lap > total:
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'все круги уже отмечены', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    previous = last_split(conn, race['id'], checkpoint_id)
    spent = None
    if previous:
        spent = (now - datetime.fromisoformat(previous['time'])).total_seconds()
    if min_lap and previous and spent is not None and spent < min_lap:
        with conn:
            _log_timing(conn, 'manual', 'checkpoint', False, reason='Слишком быстрый круг',
                        competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'], number=number_int,
                        full_name=race['full_name'], user_login=judge,
                        detail=f'{spent:.1f} с < {min_lap} с')
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': f'слишком быстро: менее {min_lap} с. Отметка отменена', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    is_finish_lap = lap == total
    try:
        with conn:
            conn.execute(
                'INSERT INTO race_splits (race_id, checkpoint_id, lap_number, time, source, '
                'user_id, user_login, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (race['id'], checkpoint_id, lap, now.isoformat(), 'manual',
                 judge_id, judge, now.isoformat()))
            _log_timing(conn, 'manual', 'checkpoint', True,
                        competition_id=cid, heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'], number=number_int,
                        full_name=race['full_name'], user_login=judge,
                        detail=f"Отсечка «{checkpoint['name']}», круг {lap}/{total}")
    except sqlite3.IntegrityError:
        return {'ok': False, 'number': number_int, 'full_name': race['full_name'],
                'message': 'Дубль: отметка уже применена', 'time': now_ts,
                'action_ts': action_ts, 'is_finish': False, 'is_finish_lap': False}

    action = f"Отсечка «{checkpoint['name']}» · круг {lap}/{total}"
    if is_finish_lap:
        action += ' · ФИНИШНЫЙ КРУГ'
    return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
            'action': action, 'time': now_ts, 'action_ts': action_ts,
            'is_finish': False, 'is_finish_lap': is_finish_lap,
            'race_id': race['id'], 'checkpoint_id': checkpoint_id, 'lap': lap}


def _manual_checkpoint_undo(conn, rid, checkpoint_id, judge, judge_id, is_admin=False):
    race = conn.execute('SELECT * FROM races WHERE id = ?', (rid,)).fetchone()
    if not race:
        return {'ok': False, 'message': 'Участник не найден'}
    if not can_use_checkpoint(conn, judge_id, is_admin, checkpoint_id):
        return {'ok': False, 'message': 'Нет доступа к этой отсечке'}
    last = last_split(conn, rid, checkpoint_id)
    if not last:
        return {'ok': False, 'message': 'Нечего отменять'}
    with conn:
        conn.execute('DELETE FROM race_splits WHERE id = ?', (last['id'],))
        _log_timing(conn, 'manual', 'checkpoint_undo', True,
                    competition_id=race['competition_id'], heat_id=race['heat_id'], race_id=rid,
                    user_login=judge or '', detail=f'Отменена отсечка, круг {last["lap_number"]}')
    return {'ok': True, 'message': f'Отменена отметка на отсечке (круг {last["lap_number"]})'}


def manual_checkpoint_action():
    cid = request.form.get('competition_id', type=int)
    checkpoint_id = request.form.get('checkpoint_id', type=int)
    number_str = request.form.get('number', '').strip()
    def back():
        return redirect(url_for('manual_page', cid=cid, point=checkpoint_id) if cid else redirect(url_for('manual_page')))
    if not cid or not checkpoint_id or not number_str:
        return back()
    now = datetime.now()
    judge = session.get('user')
    judge_id = session.get('user_id')
    is_admin = bool(session.get('is_admin'))
    conn = get_db()
    try:
        numbers, error = _parse_numbers(number_str)
        if error:
            last = {'ok': False, 'number': number_str, 'message': error,
                    'time': now.strftime('%H:%M:%S'), 'action_ts': now.isoformat(),
                    'is_finish': False, 'is_finish_lap': False}
            with conn:
                _log_timing(conn, 'manual', 'checkpoint', False, reason=error,
                            competition_id=cid, number=number_str, user_login=judge)
            session['manual_last'] = last; _push_manual_log(last)
            if request.form.get('json') == '1': return jsonify(last)
            return back()
        unique = []
        for n in numbers:
            if n not in unique:
                unique.append(n)
        rate_key = (cid, judge_id or judge or 'anon', 'checkpoint')
        if not _allow_marks(rate_key, len(unique)):
            msg = f'Не более {MARK_RATE_LIMIT} отметок в секунду'
            last = {'ok': False, 'number': number_str, 'message': msg,
                    'time': now.strftime('%H:%M:%S'), 'action_ts': now.isoformat(),
                    'is_finish': False, 'is_finish_lap': False, 'rate_limited': True}
            with conn:
                _log_timing(conn, 'manual', 'checkpoint', False, reason=msg,
                            competition_id=cid, number=number_str, user_login=judge)
            session['manual_last'] = last
            _push_manual_log(last)
            if request.form.get('json') == '1':
                return jsonify(last), 429
            flash(msg, 'error')
            return back()
        results = [_manual_checkpoint_record(conn, cid, number, checkpoint_id,
                                             now + timedelta(seconds=0.1 * i),
                                             judge, judge_id, is_admin)
                   for i, number in enumerate(unique)]
        for result in results:
            _push_manual_log(result)
        if len(results) == 1:
            last = results[0]
            session['manual_last'] = last
            if request.form.get('json') == '1': return jsonify(last)
            return back()
        applied = [r['number'] for r in results if r['ok']]
        failed = [r['number'] for r in results if not r['ok']]
        summary = {'ok': bool(applied), 'mass': True, 'number': number_str,
                   'message': f"Отсечка: {len(applied)} из {len(results)}" +
                              (f"; не отмечены: {', '.join(map(str, failed))}" if failed else ''),
                   'action': 'Отсечка (массовый ввод)', 'time': results[-1]['time'],
                   'action_ts': results[-1]['action_ts'], 'is_finish': False,
                   'is_finish_lap': any(r.get('is_finish_lap') for r in results),
                   'applied': applied, 'failed': failed}
        session['manual_last'] = summary
        if request.form.get('json') == '1': return jsonify(summary)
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
        checkpoint_id = request.args.get('checkpoint_id', type=int) or request.form.get('checkpoint_id', type=int)
        if checkpoint_id:
            result = _manual_checkpoint_undo(conn, rid, checkpoint_id, judge,
                                             session.get('user_id'), bool(session.get('is_admin')))
            return jsonify(result)
        person = _race_person(conn, race)
        last = conn.execute('SELECT * FROM laps WHERE race_id = ? ORDER BY lap_number DESC LIMIT 1',
                            (rid,)).fetchone()
        was_finished = race['status'] == 'ok'
        if not last and not was_finished:
            return jsonify({'ok': False, 'message': 'Нечего отменять'})
        detail = 'Отменён финиш' if was_finished else 'Отменён последний круг'
        if last:
            detail += f' (К{last["lap_number"]}, {last["lap_time"][11:19]})'
        is_tri = triathlon.heat_kind(conn, race['heat_id']) == 'triathlon'
        with conn:
            if last:
                conn.execute('DELETE FROM laps WHERE id = ?', (last['id'],))
            if was_finished:
                conn.execute("UPDATE races SET finish_time = NULL, status = 'running', laps_behind = 0 WHERE id = ?",
                             (rid,))
                if is_tri:
                    triathlon.ensure_race_stages(conn, race)
                    triathlon.reopen_last_finished_stage(conn, rid)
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


def _manual_dnf_by_number(conn, cid, number_int, judge):
    race = conn.execute(
        'SELECT r.*, p.number, p.full_name FROM races r '
        'JOIN participants p ON p.id = r.participant_id '
        'WHERE r.competition_id = ? AND p.number = ? AND r.status = "running" '
        'ORDER BY r.start_time DESC LIMIT 1', (cid, number_int)).fetchone()
    if not race:
        return {'ok': False, 'number': number_int, 'message': 'не найден среди активных',
                'is_finish': False}
    with conn:
        if triathlon.heat_kind(conn, race['heat_id']) == 'triathlon':
            triathlon.ensure_race_stages(conn, race)
            triathlon.mark_race_stage_dnf(conn, race['id'])
        conn.execute("UPDATE races SET status = 'dnf', finish_time = NULL, laps_behind = 0 WHERE id = ?",
                     (race['id'],))
        _log_timing(conn, 'manual', 'dnf', True, competition_id=cid, heat_id=race['heat_id'],
                    race_id=race['id'], participant_id=race['participant_id'],
                    number=number_int, full_name=race['full_name'], user_login=judge,
                    detail='DNF с отсечки (офлайн)')
    return {'ok': True, 'number': number_int, 'full_name': race['full_name'],
            'action': 'DNF', 'is_finish': False, 'race_id': race['id']}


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
            if triathlon.heat_kind(conn, race['heat_id']) == 'triathlon':
                triathlon.ensure_race_stages(conn, race)
                triathlon.mark_race_stage_dnf(conn, race['id'])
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
                        if triathlon.heat_kind(conn, race['heat_id']) == 'triathlon':
                            triathlon.ensure_race_stages(conn, race)
                            triathlon.reopen_last_finished_stage(conn, race['id'])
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


def _stage_race_ctx(conn, rid):
    """Заезд текущего соревнования + его старт для действий с этапами."""
    comp, race = _manual_race(conn, rid)
    if not race:
        return None, None, None
    heat = conn.execute('SELECT * FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()
    if not heat or triathlon.heat_kind(conn, heat['id']) != 'triathlon':
        return comp, race, None
    return comp, race, heat


def _stage_log(conn, comp, race, judge, action, result, person=None):
    _log_timing(conn, 'manual', action, bool(result.get('ok')),
                reason=None if result.get('ok') else result.get('message'),
                competition_id=comp['id'] if comp else None,
                heat_id=race['heat_id'] if race else None,
                race_id=race['id'] if race else None,
                participant_id=race['participant_id'] if race else None,
                number=person['number'] if person else None,
                full_name=person['full_name'] if person else None,
                user_login=judge, detail=result.get('message'))


def stage_finish(rid):
    """«Завершить этап»: финиш текущего этапа, транзит/следующий этап."""
    judge = session.get('user')
    conn = get_db()
    try:
        comp, race, heat = _stage_race_ctx(conn, rid)
        if not race:
            return jsonify({'ok': False, 'message': 'Участник не найден'}), 404
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не триатлонный'}), 400
        if race['status'] != 'running':
            return jsonify({'ok': False, 'message': 'Заезд уже завершён'})
        person = _race_person(conn, race)
        now_iso = datetime.now().isoformat()
        with conn:
            triathlon.ensure_race_stages(conn, race, heat)
            result = triathlon.finish_current_stage(conn, race, heat, now_iso)
            if result.get('ok'):
                maybe_finish_heat(conn, race['heat_id'])
            _stage_log(conn, comp, race, judge, 'stage_finish', result, person)
        return jsonify(result)
    finally:
        conn.close()


def transit_out(rid):
    """«Вышел из транзита»: закрывает транзит и запускает следующий этап."""
    judge = session.get('user')
    conn = get_db()
    try:
        comp, race, heat = _stage_race_ctx(conn, rid)
        if not race:
            return jsonify({'ok': False, 'message': 'Участник не найден'}), 404
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не триатлонный'}), 400
        if race['status'] != 'running':
            return jsonify({'ok': False, 'message': 'Заезд уже завершён'})
        person = _race_person(conn, race)
        now_iso = datetime.now().isoformat()
        with conn:
            triathlon.ensure_race_stages(conn, race, heat)
            result = triathlon.transit_out_stage(conn, race, heat, now_iso)
            _stage_log(conn, comp, race, judge, 'transit_out', result, person)
        return jsonify(result)
    finally:
        conn.close()


def stage_start(rid):
    """«Старт этапа»: индивидуальный старт ожидающего этапа."""
    judge = session.get('user')
    conn = get_db()
    try:
        comp, race, heat = _stage_race_ctx(conn, rid)
        if not race:
            return jsonify({'ok': False, 'message': 'Участник не найден'}), 404
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не триатлонный'}), 400
        if race['status'] != 'running':
            return jsonify({'ok': False, 'message': 'Заезд уже завершён'})
        person = _race_person(conn, race)
        now_iso = datetime.now().isoformat()
        with conn:
            triathlon.ensure_race_stages(conn, race, heat)
            result = triathlon.start_pending_stage(conn, race, heat, now_iso)
            _stage_log(conn, comp, race, judge, 'stage_start', result, person)
        return jsonify(result)
    finally:
        conn.close()


def mass_stage_start():
    """Массовый старт этапа N для всех ожидающих заездов старта."""
    judge = session.get('user')
    cid = request.form.get('competition_id', type=int)
    heat_id = request.form.get('heat_id', type=int)
    stage_id = request.form.get('stage_id', type=int)
    stage_ord = request.form.get('stage_ord', type=int)
    race_id = request.form.get('race_id', type=int)
    conn = get_db()
    try:
        comp = _get_competition(conn)
        if not comp:
            return jsonify({'ok': False, 'message': 'Соревнование не найдено'}), 404
        if cid and comp['id'] != cid:
            comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
            if not comp:
                return jsonify({'ok': False, 'message': 'Соревнование не найдено'}), 404
        if not heat_id and race_id:
            r = conn.execute('SELECT heat_id FROM races WHERE id = ? AND competition_id = ?',
                             (race_id, comp['id'])).fetchone()
            heat_id = r['heat_id'] if r else None
        heat = (conn.execute('SELECT * FROM heats WHERE id = ? AND competition_id = ?',
                             (heat_id, comp['id'])).fetchone() if heat_id else None)
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        now_iso = datetime.now().isoformat()
        with conn:
            result = triathlon.mass_start_stage(conn, heat, stage_id=stage_id,
                                                ord_=stage_ord, now_iso=now_iso)
            _log_timing(conn, 'manual', 'mass_stage_start', bool(result.get('ok')),
                        reason=None if result.get('ok') else result.get('message'),
                        competition_id=comp['id'], heat_id=heat_id, user_login=judge,
                        detail=result.get('message'))
        return jsonify(result)
    finally:
        conn.close()


RULES = [
    ('/manual', 'manual_page', manual_page, ['GET']),
    ('/manual/start/data', 'manual_start_data', manual_start_data, ['GET']),
    ('/manual/start/action', 'manual_start_action', manual_start_action, ['POST']),
    ('/manual/active', 'manual_active', manual_active, ['GET']),
    ('/manual/action', 'manual_action', manual_action, ['POST']),
    ('/manual/checkpoint', 'manual_checkpoint_action', manual_checkpoint_action, ['POST']),
    ('/manual/undo', 'manual_undo', manual_undo, ['POST']),
    ('/manual/race/<int:rid>/undo', 'manual_race_undo', manual_race_undo, ['POST']),
    ('/manual/race/<int:rid>/dnf', 'manual_race_dnf', manual_race_dnf, ['POST']),
    ('/manual/race/<int:rid>/stage/finish', 'stage_finish', stage_finish, ['POST']),
    ('/manual/race/<int:rid>/stage_finish', 'stage_finish_flat', stage_finish, ['POST']),
    ('/manual/race/<int:rid>/transit_out', 'transit_out', transit_out, ['POST']),
    ('/manual/race/<int:rid>/stage_start', 'stage_start', stage_start, ['POST']),
    ('/manual/race/<int:rid>/stage_start', 'stage_start_flat', stage_start, ['POST']),
    ('/manual/stage/mass_start', 'mass_stage_start', mass_stage_start, ['POST']),
    ('/manual/mass_stage_start', 'mass_stage_start_flat', mass_stage_start, ['POST']),
]
