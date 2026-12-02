# -*- coding: utf-8 -*-
"""Отсечки: каталог, доли круга, выбор для старта и доступ судей."""

from datetime import datetime


class CheckpointError(ValueError):
    pass


def _pct_value(raw):
    text = (raw or '').strip().replace(',', '.')
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise CheckpointError('Доля круга должна быть числом')
    if not (0 < value < 100):
        raise CheckpointError('Доля круга должна быть больше 0 и меньше 100')
    return round(value, 3)


def list_checkpoints(conn, cid, active_only=False):
    sql = 'SELECT * FROM checkpoints WHERE competition_id = ?'
    if active_only:
        sql += ' AND active = 1'
    sql += ' ORDER BY sort_order, id'
    return conn.execute(sql, (cid,)).fetchall()


def heat_checkpoint_ids(conn, hid):
    return [r['checkpoint_id'] for r in conn.execute(
        'SELECT checkpoint_id FROM heat_checkpoints WHERE heat_id = ? ORDER BY checkpoint_id', (hid,)).fetchall()]


def heat_checkpoint_rows(conn, hid):
    return conn.execute(
        'SELECT c.* FROM checkpoints c JOIN heat_checkpoints hc ON hc.checkpoint_id = c.id '
        'WHERE hc.heat_id = ? ORDER BY c.sort_order, c.id', (hid,)).fetchall()


def set_heat_checkpoints(conn, hid, ids):
    ids = [int(x) for x in ids]
    if len(ids) > 3:
        raise CheckpointError('На старт можно выбрать не больше трёх отсечек')
    if len(set(ids)) != len(ids):
        raise CheckpointError('Отсечки не должны повторяться')
    for cid in ids:
        row = conn.execute('SELECT id, competition_id, active FROM checkpoints WHERE id = ?', (cid,)).fetchone()
        if not row or not row['active']:
            raise CheckpointError('Отсечка не найдена или отключена')
        heat = conn.execute('SELECT competition_id FROM heats WHERE id = ?', (hid,)).fetchone()
        if not heat or row['competition_id'] != heat['competition_id']:
            raise CheckpointError('Отсечка относится к другому соревнованию')
    conn.execute('DELETE FROM heat_checkpoints WHERE heat_id = ?', (hid,))
    for cid in ids:
        conn.execute('INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)', (hid, cid))


def user_checkpoint_ids(conn, uid):
    return [r['checkpoint_id'] for r in conn.execute(
        'SELECT checkpoint_id FROM user_checkpoints WHERE user_id = ?', (uid,)).fetchall()]


def set_user_checkpoints(conn, uid, ids):
    conn.execute('DELETE FROM user_checkpoints WHERE user_id = ?', (uid,))
    for cid in [int(x) for x in ids]:
        if conn.execute('SELECT 1 FROM checkpoints WHERE id = ?', (cid,)).fetchone():
            conn.execute('INSERT INTO user_checkpoints (user_id, checkpoint_id) VALUES (?, ?)', (uid, cid))


def can_use_checkpoint(conn, uid, is_admin, checkpoint_id):
    if is_admin:
        return True
    assigned = user_checkpoint_ids(conn, uid)
    if not assigned:
        return True
    return int(checkpoint_id) in assigned


def allowed_checkpoints(conn, cid, uid, is_admin, active_only=True):
    rows = list_checkpoints(conn, cid, active_only=active_only)
    if is_admin:
        return rows
    assigned = set(user_checkpoint_ids(conn, uid))
    if not assigned:
        return rows
    return [r for r in rows if r['id'] in assigned]


def _interpolated_values(rows):
    """Возвращает {id: value} для всех отсечек, сохраняя ручные значения."""
    ordered = list(rows)
    if not ordered:
        return {}
    n = len(ordered)
    manual = []
    for i, row in enumerate(ordered):
        if row['relative_pct_manual'] and row['relative_pct'] is not None:
            manual.append((i, float(row['relative_pct'])))
    for _, value in manual:
        if not (0 < value < 100):
            raise CheckpointError('Ручная доля круга должна быть больше 0 и меньше 100')
    for (_, a), (_, b) in zip(manual, manual[1:]):
        if b <= a:
            raise CheckpointError('Доли круга должны возрастать в порядке отсечек')

    values = {}
    if not manual:
        for i, row in enumerate(ordered):
            values[row['id']] = round((i + 1) * 100.0 / (n + 1), 3)
        return values

    prev_i, prev_v = -1, 0.0
    for i, value in manual + [(n, 100.0)]:
        gap = i - prev_i
        for step in range(1, gap):
            values[ordered[prev_i + step]['id']] = round(prev_v + (value - prev_v) * step / gap, 3)
        if i < n:
            values[ordered[i]['id']] = value
        prev_i, prev_v = i, value

    ordered_values = [values[row['id']] for row in ordered]
    for a, b in zip(ordered_values, ordered_values[1:]):
        if b <= a:
            raise CheckpointError('Не хватает места между долями: значения должны возрастать')
    return values


def recalc_relative(conn, cid):
    rows = list_checkpoints(conn, cid, active_only=True)
    values = _interpolated_values(rows)
    for row in rows:
        if not row['relative_pct_manual']:
            conn.execute('UPDATE checkpoints SET relative_pct = ? WHERE id = ?',
                         (values.get(row['id']), row['id']))
    return values


def normalize_order(conn, cid):
    rows = conn.execute(
        'SELECT id FROM checkpoints WHERE competition_id = ? ORDER BY sort_order, id', (cid,)).fetchall()
    for i, row in enumerate(rows, start=1):
        conn.execute('UPDATE checkpoints SET sort_order = ? WHERE id = ?', (i, row['id']))


def save_checkpoint(conn, cid, name, sort_order, pct_raw, active=1, checkpoint_id=None):
    name = (name or '').strip()
    if not name:
        raise CheckpointError('Название отсечки обязательно')
    if sort_order in (None, ''):
        row = conn.execute('SELECT COALESCE(MAX(sort_order), 0) FROM checkpoints WHERE competition_id = ?',
                           (cid,)).fetchone()
        sort_order = (row[0] if row else 0) + 1
    try:
        sort_order = int(sort_order)
    except (TypeError, ValueError):
        raise CheckpointError('Порядок должен быть числом')
    pct = _pct_value(pct_raw)
    manual = 1 if pct is not None else 0
    now = datetime.now().isoformat(timespec='seconds')
    if checkpoint_id:
        row = conn.execute('SELECT * FROM checkpoints WHERE id = ? AND competition_id = ?',
                           (checkpoint_id, cid)).fetchone()
        if not row:
            raise CheckpointError('Отсечка не найдена')
        conn.execute(
            'UPDATE checkpoints SET name = ?, sort_order = ?, relative_pct = ?, '
            'relative_pct_manual = ?, active = ? WHERE id = ?',
            (name, sort_order, pct, manual, 1 if active else 0, checkpoint_id))
        new_id = checkpoint_id
    else:
        new_id = conn.execute(
            'INSERT INTO checkpoints (competition_id, name, sort_order, relative_pct, '
            'relative_pct_manual, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (cid, name, sort_order, pct, manual, 1 if active else 0, now)).lastrowid
    normalize_order(conn, cid)
    recalc_relative(conn, cid)
    return new_id


def reorder_checkpoints(conn, cid, ids):
    rows = conn.execute(
        'SELECT id, relative_pct, relative_pct_manual FROM checkpoints '
        'WHERE competition_id = ? ORDER BY sort_order, id', (cid,)).fetchall()
    existing = {int(r['id']) for r in rows}
    old_manual = {int(r['id']): r['relative_pct_manual'] for r in rows}
    manual_values = sorted(float(r['relative_pct']) for r in rows
                           if r['relative_pct_manual'] and r['relative_pct'] is not None)
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        raise CheckpointError('Некорректный порядок')
    if len(ids) != len(existing) or set(ids) != existing:
        raise CheckpointError('Список отсечек не совпадает')
    for i, checkpoint_id in enumerate(ids, start=1):
        conn.execute('UPDATE checkpoints SET sort_order = ? WHERE id = ? AND competition_id = ?',
                     (i, checkpoint_id, cid))
    # При перетаскивании сохраняем возрастающий набор ручных долей:
    # проценты привязываются к позициям, а не к переезжающему названию.
    manual_positions = [x for x in ids if old_manual.get(x)]
    for checkpoint_id, value in zip(manual_positions, manual_values):
        conn.execute('UPDATE checkpoints SET relative_pct = ? WHERE id = ?',
                     (value, checkpoint_id))
    recalc_relative(conn, cid)


def delete_checkpoint(conn, cid, checkpoint_id):
    row = conn.execute('SELECT * FROM checkpoints WHERE id = ? AND competition_id = ?',
                       (checkpoint_id, cid)).fetchone()
    if not row:
        raise CheckpointError('Отсечка не найдена')
    marks = conn.execute('SELECT COUNT(*) FROM race_splits WHERE checkpoint_id = ?', (checkpoint_id,)).fetchone()[0]
    if marks:
        raise CheckpointError('Нельзя удалить отсечку: по ней уже есть отметки')
    conn.execute('DELETE FROM checkpoints WHERE id = ?', (checkpoint_id,))
    normalize_order(conn, cid)
    recalc_relative(conn, cid)


def split_count(conn, race_id, checkpoint_id):
    return conn.execute(
        'SELECT COUNT(*) FROM race_splits WHERE race_id = ? AND checkpoint_id = ?',
        (race_id, checkpoint_id)).fetchone()[0]


def last_split(conn, race_id, checkpoint_id):
    return conn.execute(
        'SELECT * FROM race_splits WHERE race_id = ? AND checkpoint_id = ? '
        'ORDER BY lap_number DESC, id DESC LIMIT 1', (race_id, checkpoint_id)).fetchone()


def _point_fraction(conn, race, index, points):
    cp = points[index]
    pct = cp.get('relative_pct')
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        pct = None
    if pct is None or not (0 < pct < 100):
        return (index + 1) / (len(points) + 1)
    return pct / 100.0


def checkpoint_eta(conn, race, checkpoint_id, now):
    """Оценка ETA по доле круга и последней отметке. Без абсолютных метров."""
    points = [dict(r) for r in heat_checkpoint_rows(conn, race['heat_id'])]
    if not points or checkpoint_id not in [p['id'] for p in points]:
        return None
    selected_index = next(i for i, p in enumerate(points) if p['id'] == checkpoint_id)
    marks = conn.execute(
        'SELECT checkpoint_id, lap_number, time FROM race_splits '
        'WHERE race_id = ? ORDER BY lap_number, checkpoint_id', (race['id'],)).fetchall()
    total = int(race['laps_total'] or 1)
    start = datetime.fromisoformat(race['start_time'])
    last = None
    point_ids = [p['id'] for p in points]
    for m in marks:
        if m['checkpoint_id'] in point_ids:
            last = m
    if last:
        cur_lap = int(last['lap_number'])
        cur_index = next((i for i, p in enumerate(points) if p['id'] == last['checkpoint_id']), -1)
        progress = (cur_lap - 1) + _point_fraction(conn, race, max(0, cur_index), points)
    else:
        cur_lap = 1
        cur_index = selected_index - 1
        progress = 0.0

    if cur_index + 1 < len(points):
        next_index = cur_index + 1
        target_lap = cur_lap
        target = (target_lap - 1) + _point_fraction(conn, race, next_index, points)
        label = 'Отсечка «' + points[next_index]['name'] + '»'
    elif cur_lap < total:
        next_index = 0
        target_lap = cur_lap + 1
        target = (target_lap - 1) + _point_fraction(conn, race, 0, points)
        label = 'Отсечка «' + points[0]['name'] + '»'
    else:
        next_index = None
        target = None
        label = 'финиш'

    elapsed = (now - start).total_seconds()
    if progress > 0:
        pace = elapsed / progress
    else:
        pace = None
    if pace is None:
        return None
    result = {'next_label': label, 'is_finishing': next_index is None,
              'finish_secs': (total - progress) * pace}
    result['next_secs'] = (target - progress) * pace if target is not None else result['finish_secs']
    return result


def lap_for_checkpoint(conn, race, checkpoint_id, laps_done=None):
    """Следующий круг на отсечке: max(отметок, завершённых кругов) + 1."""
    if laps_done is None:
        laps_done = conn.execute('SELECT COUNT(*) FROM laps WHERE race_id = ?', (race['id'],)).fetchone()[0]
    marks = split_count(conn, race['id'], checkpoint_id)
    return max(marks, int(laps_done or 0)) + 1
