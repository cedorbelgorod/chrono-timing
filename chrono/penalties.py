# -*- coding: utf-8 -*-
"""Штрафы: глобальный справочник причин и применение к результатам.

Штраф привязан к заезду (races.id) конкретного соревнования:
- type='time' — прибавить целые секунды к итоговому времени;
- type='dsq'  — дисквалификация (участник остаётся в таблице, но без места).
"""
import os
import sqlite3

from chrono.db import DATA_DIR
from chrono.utils import format_secs

PENALTY_DB = os.path.join(DATA_DIR, 'penalties.db')

DEFAULT_REASONS = [
    'Нарушение разметки трассы',
    'Срез трассы',
    'Опасное вождение',
    'Неспортивное поведение',
    'Помощь извне',
    'Техническая помощь вне зоны',
]


def _pen_conn():
    os.makedirs(os.path.dirname(PENALTY_DB), exist_ok=True)
    conn = sqlite3.connect(PENALTY_DB, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('''CREATE TABLE IF NOT EXISTS reasons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        sort_order INTEGER NOT NULL DEFAULT 0
    )''')
    if conn.execute('SELECT COUNT(*) FROM reasons').fetchone()[0] == 0:
        for index, name in enumerate(DEFAULT_REASONS, start=1):
            conn.execute('INSERT OR IGNORE INTO reasons (name, sort_order) VALUES (?, ?)',
                         (name, index))
        conn.commit()
    return conn


def penalty_reasons():
    """Справочник причин (общий на все соревнования)."""
    conn = _pen_conn()
    try:
        return [dict(r) for r in conn.execute(
            'SELECT * FROM reasons ORDER BY sort_order, name').fetchall()]
    finally:
        conn.close()


def add_reason(name):
    name = (name or '').strip()
    if not name:
        return None
    conn = _pen_conn()
    try:
        with conn:
            order = conn.execute('SELECT COALESCE(MAX(sort_order), 0) + 1 FROM reasons').fetchone()[0]
            cur = conn.execute('INSERT OR IGNORE INTO reasons (name, sort_order) VALUES (?, ?)',
                               (name, order))
            return cur.lastrowid
    finally:
        conn.close()


def rename_reason(rid, name):
    name = (name or '').strip()
    if not name:
        return False
    conn = _pen_conn()
    try:
        with conn:
            conn.execute('UPDATE reasons SET name = ? WHERE id = ?', (name, rid))
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def delete_reason(rid):
    conn = _pen_conn()
    try:
        with conn:
            conn.execute('DELETE FROM reasons WHERE id = ?', (rid,))
        return True
    finally:
        conn.close()


def ensure_penalties_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS penalties (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        competition_id INTEGER NOT NULL,
        race_id INTEGER NOT NULL,
        type TEXT NOT NULL DEFAULT 'time',
        value_seconds INTEGER NOT NULL DEFAULT 0,
        reason_id INTEGER,
        note TEXT,
        judge_login TEXT,
        judge_id INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_penalties_race ON penalties (race_id)')


def has_penalties(conn, cid):
    """Есть ли в соревновании хотя бы один штраф (для показа колонки)."""
    try:
        return conn.execute('SELECT 1 FROM penalties WHERE competition_id = ? LIMIT 1',
                            (cid,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def race_penalties(conn, race_id):
    ensure_penalties_table(conn)
    return [dict(r) for r in conn.execute(
        'SELECT * FROM penalties WHERE race_id = ? ORDER BY id', (race_id,)).fetchall()]


def penalties_for_races(conn, race_ids):
    """{race_id: [штрафы]} одним запросом."""
    if not race_ids:
        return {}
    ensure_penalties_table(conn)
    placeholders = ','.join('?' * len(race_ids))
    rows = conn.execute(
        f'SELECT * FROM penalties WHERE race_id IN ({placeholders}) ORDER BY id',
        tuple(race_ids)).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row['race_id'], []).append(dict(row))
    return out


def apply_penalties(conn, d):
    """Дополняет подготовленный заезд штрафами и корректирует итог.

    Вызывается из prepare_race, поэтому штрафы учитываются везде:
    результаты, протокол, карточки стартов, публичное табло.
    """
    try:
        rows = conn.execute(
            'SELECT type, value_seconds FROM penalties WHERE race_id = ?', (d['id'],)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    total = sum(int(r['value_seconds'] or 0) for r in rows if r['type'] == 'time')
    has_dsq = any(r['type'] == 'dsq' for r in rows)
    d['penalty_seconds'] = total
    d['penalty_display'] = ('DSQ' if has_dsq else (f'+{total}' if total else ''))
    d['dsq'] = has_dsq
    if has_dsq:
        d['status'] = 'dsq'
        d['status_display'] = 'DSQ'
        d['result_display'] = 'DSQ'
        d['sort_time'] = float('inf')
        d['gap_display'] = ''
        d['gap_kind'] = ''
        return d
    if total and d.get('status') == 'ok' and d.get('sort_time') not in (None, float('inf')):
        d['sort_time'] = d['sort_time'] + total
        d['total_display'] = format_secs(d['sort_time'])
        d['result_display'] = d['total_display']
    return d
