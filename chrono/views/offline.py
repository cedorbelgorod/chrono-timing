# -*- coding: utf-8 -*-
"""API офлайн-синхронизации: приём отметок, сделанных без связи.

Приложение копит события локально и отправляет их батчем. Сервер применяет их
в порядке очереди, идемпотентно (по uuid) и с восстановлением времени по якорю.
"""
import json
from datetime import datetime, timedelta

from flask import jsonify, request, session

from chrono.db import _get_competition, get_db
from chrono.manual_helpers import _log_timing
from chrono.views.manual import (_manual_checkpoint_record, _manual_dnf_by_number,
                                _manual_record, _parse_numbers)

MAX_EVENTS = 200
MAX_OFFLINE_MS = 12 * 3600 * 1000  # дальше якорю не доверяем


def _ensure_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS offline_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        uuid TEXT NOT NULL UNIQUE,
        competition_id INTEGER NOT NULL,
        heat_id INTEGER,
        race_id INTEGER,
        kind TEXT,
        payload TEXT,
        status TEXT NOT NULL DEFAULT 'applied',
        detail TEXT,
        user_login TEXT,
        device_id TEXT,
        created_at TEXT,
        applied_at TEXT
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_offline_events_comp '
                 'ON offline_events (competition_id)')


def _dt(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _event_time(event, now):
    """Время отметки: якорь + монотонный отрезок; при reboot — настенные часы."""
    anchor = event.get('anchor') or {}
    created = _dt(event.get('created_at'))
    base = _dt(anchor.get('server_time')) or created or now
    approximate = created is None and 'server_time' not in anchor
    event_boot = _number(event.get('boot_ms'))
    anchor_boot = _number(anchor.get('boot_ms'))
    rebooted = (event_boot is not None and anchor_boot is not None
                and abs(event_boot - anchor_boot) > 5000)
    mono = _number(event.get('mono_ms'))
    anchor_mono = _number(anchor.get('mono_ms'))
    if rebooted:
        base = created or now
        approximate = True
    elif mono is not None and anchor_mono is not None:
        delta_ms = mono - anchor_mono
        if -60_000 <= delta_ms <= MAX_OFFLINE_MS:
            base = base + timedelta(milliseconds=delta_ms)
            approximate = False
        else:
            base = created or now
            approximate = True
    elif created is not None:
        base = created
        approximate = True
    # защита от «часов из будущего»
    if base > now + timedelta(seconds=300):
        base = now
        approximate = True
    return base, approximate


def _reopen_heat(conn, cid, number, judge):
    """Если старт уже завершён, но заезд ещё идёт — открываем старт заново."""
    row = conn.execute(
        'SELECT r.id, r.heat_id, r.status, h.status AS heat_status, '
        '       r.participant_id, p.full_name '
        'FROM races r JOIN participants p ON p.id = r.participant_id '
        'JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND p.number = ? '
        'ORDER BY r.id DESC LIMIT 1', (cid, number)).fetchone()
    if not row:
        return None
    if row['heat_status'] == 'finished':
        with conn:
            conn.execute("UPDATE heats SET status = 'running', finished_at = NULL WHERE id = ?",
                         (row['heat_id'],))
            _log_timing(conn, 'manual', 'offline_sync', True, competition_id=cid,
                        heat_id=row['heat_id'], race_id=row['id'],
                        participant_id=row['participant_id'], number=number,
                        full_name=row['full_name'], user_login=judge,
                        detail='старт переоткрыт для офлайн-отметок')
    return row


def _apply_event(conn, cid, event, judge, judge_id, now):
    raw = str(event.get('raw_input') or '').strip()
    numbers, error = _parse_numbers(raw)
    if error:
        return 'error', error, None, None, False
    unique = []
    for num in numbers:
        if num not in unique:
            unique.append(num)
    base, approximate = _event_time(event, now)
    kind = str(event.get('kind') or 'mark')
    checkpoint_id = event.get('checkpoint_id')
    is_admin = bool(session.get('is_admin'))
    results = []
    for index, number in enumerate(unique):
        stamp = base + timedelta(seconds=0.1 * index)
        if kind == 'checkpoint' or checkpoint_id:
            try:
                checkpoint_id = int(checkpoint_id)
            except (TypeError, ValueError):
                checkpoint_id = 0
            results.append(_manual_checkpoint_record(conn, cid, number, checkpoint_id,
                                                     stamp, judge, judge_id, is_admin))
        elif kind == 'dnf':
            results.append(_manual_dnf_by_number(conn, cid, number, judge))
        else:
            _reopen_heat(conn, cid, number, judge)
            results.append(_manual_record(conn, cid, number, stamp, judge, judge_id))
    applied = [r for r in results if r['ok']]
    failed = [r for r in results if not r['ok']]
    # Повторная отметка того же номера — это не конфликт данных:
    # её нужно молча проигнорировать, иначе судья видит ложный «конфликт».
    def _is_duplicate(row):
        text = str(row.get('message') or '').lower()
        return ('дубль' in text or 'уже применена' in text
                or 'уже финишировал' in text)
    duplicates = [r for r in failed if _is_duplicate(r)]
    real_failed = [r for r in failed if not _is_duplicate(r)]
    if not applied:
        messages = '; '.join(f'№{r["number"]}: {r.get("message") or "не найдено"}' for r in failed)
        if duplicates and not real_failed:
            return 'duplicate', messages, None, None, approximate
        return 'conflict', messages, None, None, approximate
    race_id = applied[0].get('race_id')
    heat_id = None
    if race_id:
        row = conn.execute('SELECT heat_id FROM races WHERE id = ?', (race_id,)).fetchone()
        heat_id = row['heat_id'] if row else None
    detail = '; '.join(
        (f'№{r["number"]} ' + (r.get('action') or '') if r['ok']
         else f'№{r["number"]}: {r.get("message") or "не найдено"}')
        for r in results)
    status = 'applied' if not real_failed else 'conflict'
    if duplicates:
        detail = (detail + '; ' if detail else '') + 'повторная отметка проигнорирована'
    if approximate:
        detail = (detail + '; ' if detail else '') + 'время приблизительное'
    return status, detail, heat_id, race_id, approximate


def offline_sync():
    payload = request.get_json(silent=True) or {}
    events = payload.get('events')
    if not isinstance(events, list) or not events:
        return jsonify({'ok': False, 'error': 'Нет событий'}), 400
    device_id = str(payload.get('device_id') or '')[:80]
    judge = session.get('user')
    judge_id = session.get('user_id')
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        _ensure_table(conn)
        now = datetime.now()
        results = []
        for event in events[:MAX_EVENTS]:
            if not isinstance(event, dict):
                results.append({'uuid': None, 'status': 'error', 'message': 'Некорректное событие'})
                continue
            uuid = str(event.get('uuid') or '').strip()[:64]
            if not uuid:
                results.append({'uuid': None, 'status': 'error', 'message': 'Нет uuid'})
                continue
            raw = str(event.get('raw_input') or '').strip()
            created_at = str(event.get('created_at') or now.isoformat())
            payload = json.dumps(event, ensure_ascii=False)[:4000]
            event_comp = str(event.get('competition_id') or '').strip()
            if event_comp and event_comp != str(cid):
                with conn:
                    cur = conn.execute(
                        'INSERT OR IGNORE INTO offline_events (uuid, competition_id, kind, payload, '
                        'status, detail, user_login, device_id, created_at) '
                        "VALUES (?, ?, 'mark', ?, 'conflict', ?, ?, ?, ?)",
                        (uuid, cid, payload, 'отметка другого соревнования', judge, device_id, created_at))
                    reserved = cur.rowcount
                if not reserved:
                    results.append({'uuid': uuid, 'status': 'duplicate',
                                    'message': 'Уже синхронизировано'})
                else:
                    _log_timing(conn, 'manual', 'offline_sync', False, competition_id=cid,
                                user_login=judge,
                                detail=f'офлайн: {raw} → другое соревнование ({event_comp})')
                    results.append({'uuid': uuid, 'status': 'conflict',
                                    'message': 'Отметка другого соревнования'})
                continue
            # резервируем uuid до применения: одновременный повтор не применит дважды
            with conn:
                cur = conn.execute(
                    'INSERT OR IGNORE INTO offline_events (uuid, competition_id, kind, payload, '
                    'status, user_login, device_id, created_at) '
                    "VALUES (?, ?, 'mark', ?, 'pending', ?, ?, ?)",
                    (uuid, cid, payload, judge, device_id, created_at))
                reserved = cur.rowcount
            if not reserved:
                results.append({'uuid': uuid, 'status': 'duplicate',
                                'message': 'Уже синхронизировано'})
                continue
            try:
                status, detail, heat_id, race_id, approximate = _apply_event(
                    conn, cid, event, judge, judge_id, now)
            except Exception as exc:  # noqa: BLE001 — отдаём ошибку, событие не теряем
                with conn:
                    conn.execute("DELETE FROM offline_events WHERE uuid = ? AND status = 'pending'",
                                 (uuid,))
                results.append({'uuid': uuid, 'status': 'error', 'message': str(exc)[:200]})
                continue
            with conn:
                conn.execute(
                    'UPDATE offline_events SET heat_id = ?, race_id = ?, status = ?, detail = ?, '
                    'applied_at = ? WHERE uuid = ?',
                    (heat_id, race_id, status, detail, now.isoformat(), uuid))
                _log_timing(conn, 'manual', 'offline_sync', status == 'applied',
                            competition_id=cid, heat_id=heat_id, race_id=race_id,
                            user_login=judge,
                            detail=f'офлайн: {raw} → {status}' + (f' ({detail})' if detail else ''))
            results.append({'uuid': uuid, 'status': status, 'message': detail,
                            'approximate': approximate,
                            'time': _event_time(event, now)[0].isoformat(timespec='seconds')})
        applied = sum(1 for r in results if r['status'] == 'applied')
        conflict = sum(1 for r in results if r['status'] in ('conflict', 'error'))
        return jsonify({
            'ok': True,
            'server_time': now.isoformat(timespec='seconds'),
            'applied': applied,
            'conflicts': conflict,
            'results': results,
        })
    finally:
        conn.close()


def offline_time():
    now = datetime.now()
    return jsonify({
        'ok': True,
        'server_time': now.isoformat(timespec='seconds'),
        'server_epoch': now.timestamp(),
    })


RULES = [
    ('/api/offline/sync', 'offline_sync', offline_sync, ['POST']),
    ('/api/offline/time', 'offline_time', offline_time, ['GET']),
]
