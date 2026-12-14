# -*- coding: utf-8 -*-
"""Ручной хронометраж: журнал действий и данные страницы «Хронометраж»."""
from datetime import datetime
import sqlite3
from flask import session
from chrono.db import _create_timing_log
from chrono.timing import (_load_laps_by_race, _predict_race, prepare_race)
from chrono.checkpoints import checkpoint_eta
from chrono.utils import (_fmt_eta_short, _fmt_hms)

LOG_SIZE = 12

AUTO_LOG_SIZE = 20

def _log_timing(conn, source, action, ok, reason=None, competition_id=None, heat_id=None, race_id=None,
                participant_id=None, number=None, full_name=None, user_login=None, detail=None):
    """Пишет событие хронометража в БД. Никогда не роняет основной сценарий."""
    params = (datetime.now().isoformat(timespec='seconds'), competition_id, heat_id, race_id, participant_id,
              source, action, 1 if ok else 0, reason or None,
              None if number is None else str(number), full_name, user_login, detail)
    sql = ('INSERT INTO timing_log (created_at, competition_id, heat_id, race_id, participant_id, source, action, ok,'
           ' reason, number, full_name, user_login, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
    try:
        conn.execute(sql, params)
    except sqlite3.OperationalError:
        # таблицы ещё нет (старая база до первого запуска init_db) — создаём и пробуем снова
        try:
            _create_timing_log(conn)
            conn.execute(sql, params)
        except Exception:
            pass
    except Exception:
        pass

def _finished_races(conn, cid, limit=100):
    """Недавно финишировавшие участники: по номеру можно отменить ошибочный финиш."""
    rows = conn.execute(
        "SELECT r.id, r.start_time, r.finish_time, p.number, p.full_name, h.heat_number, "
        "       c.name AS category_name "
        "FROM races r JOIN participants p ON p.id = r.participant_id "
        "JOIN heats h ON h.id = r.heat_id LEFT JOIN categories c ON c.id = p.category_id "
        "WHERE r.competition_id = ? AND r.status = 'ok' AND h.status = 'running' "
        "ORDER BY r.id DESC LIMIT ?", (cid, limit)).fetchall()
    out = []
    for row in rows:
        total = ''
        try:
            if row['start_time'] and row['finish_time']:
                from datetime import datetime
                secs = (datetime.fromisoformat(row['finish_time'])
                        - datetime.fromisoformat(row['start_time'])).total_seconds()
                if secs > 0:
                    total = f'{int(secs) // 60}:{int(secs) % 60:02d}'
        except (TypeError, ValueError):
            total = ''
        out.append({'id': row['id'], 'number': row['number'], 'full_name': row['full_name'],
                    'heat_number': row['heat_number'], 'category_name': row['category_name'],
                    'total_display': total})
    return out


def _push_manual_log(entry):
    log = session.get('manual_log', [])
    log.insert(0, {'ok': entry.get('ok'), 'number': entry.get('number'), 'time': entry.get('time'), 'action': entry.get('action') or entry.get('message') or ''})
    session['manual_log'] = log[:LOG_SIZE]


def _manual_log_total(conn, cid):
    """Реальное число записей журнала соревнования.

    Сессионный список «Последние отметки» обрезан до LOG_SIZE (12) и годится только
    для показа хвоста. Счётчик «В журнале» должен расти по мере отметок, поэтому
    считаем строки timing_log, а не длину обрезанного списка.
    """
    try:
        row = conn.execute('SELECT COUNT(*) FROM timing_log WHERE competition_id = ?', (cid,)).fetchone()
        return row[0] if row else 0
    except sqlite3.OperationalError:
        return 0

def _get_manual_data(conn, cid, checkpoint_id=None):
    competition = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
    active_races = []
    if competition:
        races_rows = conn.execute('''
            SELECT r.*, p.number, p.full_name, p.category_id, h.heat_number, h.finish_on_leader, h.min_lap_time,
                   h.kind, h.transit_mode, h.auto_next_start, c.name AS category_name
            FROM races r JOIN participants p ON p.id = r.participant_id JOIN heats h ON h.id = r.heat_id
            LEFT JOIN categories c ON c.id = p.category_id WHERE r.competition_id = ? AND r.status = 'running' ORDER BY h.heat_number, p.number
        ''', (cid,)).fetchall()
        laps_map = _load_laps_by_race(conn, [r['id'] for r in races_rows])
        active_races = [prepare_race(r, conn, laps_rows=laps_map.get(r['id'], [])) for r in races_rows]

        active_races = [r for r in active_races if r['status'] == 'running']
        if checkpoint_id:
            used_heats = {row['heat_id'] for row in conn.execute(
                'SELECT heat_id FROM heat_checkpoints WHERE checkpoint_id = ?', (checkpoint_id,)).fetchall()}
            active_races = [r for r in active_races if r['heat_id'] in used_heats]

        heat_splits = {}
        for r in active_races:
            for l in r['laps']: heat_splits.setdefault(r['heat_id'], []).append(l['split_seconds'])
        heat_avg = {hid: sum(v)/len(v) for hid, v in heat_splits.items() if v}

        now = datetime.now()
        active_races = [_predict_race(r, now, heat_avg.get(r['heat_id'])) for r in active_races]
        if checkpoint_id:
            for r in active_races:
                eta = checkpoint_eta(conn, r, checkpoint_id, now)
                if not eta:
                    continue
                r['next_event_label'] = eta['next_label']
                r['eta_next_event_secs'] = eta['next_secs']
                r['eta_finish_secs'] = eta['finish_secs']
                r['eta_next_display'] = _fmt_eta_short(eta['next_secs'])
                r['eta_finish_display'] = _fmt_eta_short(eta['finish_secs'])
                r['is_finishing'] = eta['is_finishing']
                r['overdue_next'] = eta['next_secs'] <= 0
        if checkpoint_id:
            ids = [r['id'] for r in active_races]
            counts = {}
            if ids:
                rows = conn.execute(
                    'SELECT race_id, COUNT(*) AS n FROM race_splits '
                    f'WHERE checkpoint_id = ? AND race_id IN ({",".join("?" for _ in ids)}) '
                    'GROUP BY race_id', (checkpoint_id, *ids)).fetchall()
                counts = {row['race_id']: row['n'] for row in rows}
            for r in active_races:
                r['checkpoint_laps'] = counts.get(r['id'], 0)
        active_races.sort(key=lambda r: (1, float('inf'), r['number']) if r.get('eta_next_event_secs') is None else (0, r['eta_next_event_secs'], r['number']))
        for r in active_races:
            try:
                elapsed = (now - datetime.fromisoformat(r['start_time'])).total_seconds()
                r['elapsed_display'] = _fmt_hms(elapsed)
                r['elapsed_seconds'] = elapsed
            except (TypeError, ValueError):
                r['elapsed_display'] = '—'
                r['elapsed_seconds'] = 0
            r['rendered_epoch_ms'] = int(now.timestamp() * 1000)
    return competition, active_races
