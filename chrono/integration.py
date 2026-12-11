# -*- coding: utf-8 -*-
"""Интеграция с «Атохронометражем»: устройства, ключи и журнал событий.

Первый этап — только приём и журнал. Результаты соревнования не меняются.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from chrono.db import DATA_DIR

KEY_PREFIX = 'atc_'
KEY_TTL_DAYS = 7
SERIAL_MAX = 64
NUMBER_MAX = 32
MAX_FUTURE_SECONDS = 300


def ensure_schema(conn):
    """Страховка для баз, созданных до появления интеграции."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS integration_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            serial_number TEXT NOT NULL,
            name TEXT,
            target_type TEXT NOT NULL DEFAULT 'checkpoint',
            checkpoint_id INTEGER,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            last_seen_at TEXT,
            last_event_at TEXT,
            UNIQUE (competition_id, serial_number)
        );
        CREATE TABLE IF NOT EXISTS integration_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            device_id INTEGER NOT NULL,
            key_id TEXT NOT NULL UNIQUE,
            name TEXT,
            key_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT,
            revoked_at TEXT,
            last_used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS integration_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            competition_id INTEGER NOT NULL,
            device_id INTEGER NOT NULL,
            key_id INTEGER,
            event_id TEXT NOT NULL,
            number TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            received_at TEXT NOT NULL,
            sequence INTEGER,
            target_type TEXT,
            checkpoint_id INTEGER,
            race_id INTEGER,
            status TEXT NOT NULL,
            reason TEXT,
            raw_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_integration_devices_comp ON integration_devices(competition_id, active);
        CREATE INDEX IF NOT EXISTS idx_integration_keys_device ON integration_keys(device_id, expires_at);
        CREATE INDEX IF NOT EXISTS idx_integration_events_device ON integration_events(device_id, detected_at);
        CREATE INDEX IF NOT EXISTS idx_integration_events_comp ON integration_events(competition_id, status, id DESC);
        CREATE INDEX IF NOT EXISTS idx_integration_events_uid ON integration_events(device_id, event_id);
    """)
    conn.commit()


class IntegrationError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_dt(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise IntegrationError('INVALID_TIME', 'Время события должно содержать часовой пояс')
        return value
    if not value or not isinstance(value, str):
        raise IntegrationError('INVALID_TIME', 'Некорректное время события')
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise IntegrationError('INVALID_TIME', 'Некорректное время события')
    if dt.tzinfo is None:
        raise IntegrationError('INVALID_TIME', 'Время события должно содержать часовой пояс')
    return dt


def normalize_serial(value) -> str:
    serial = (str(value) if value is not None else '').strip()
    if not serial:
        raise IntegrationError('INVALID_PAYLOAD', 'Не указан серийный номер устройства')
    if len(serial) > SERIAL_MAX:
        raise IntegrationError('INVALID_PAYLOAD', f'Серийный номер длиннее {SERIAL_MAX} символов')
    return serial


def normalize_number(value) -> str:
    number = (str(value) if value is not None else '').strip()
    if not number or not number.isdigit():
        raise IntegrationError('INVALID_NUMBER', 'Номер участника должен состоять только из цифр')
    if len(number) > NUMBER_MAX:
        raise IntegrationError('INVALID_NUMBER', f'Номер длиннее {NUMBER_MAX} цифр')
    return number


def public_base_url() -> str:
    base = (os.environ.get('CHRONO_PUBLIC_URL') or '').strip().rstrip('/')
    if base:
        return base
    try:
        from flask import request
        return request.host_url.rstrip('/')
    except Exception:
        return ''


def endpoint_url(slug: str) -> str:
    base = public_base_url()
    return f'{base}/api/integration/v1/competitions/{slug}/detections' if base else \
        f'/api/integration/v1/competitions/{slug}/detections'


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode('utf-8')).hexdigest()


def decode_token(token: str):
    token = (token or '').strip()
    if not token.startswith(KEY_PREFIX) or '.' not in token:
        raise IntegrationError('KEY_INVALID', 'Неверный ключ', 401)
    key_id, secret = token[len(KEY_PREFIX):].split('.', 1)
    if not key_id or not secret:
        raise IntegrationError('KEY_INVALID', 'Неверный ключ', 401)
    return key_id, secret


def create_device(conn, cid, serial_number, name='', target_type='checkpoint', checkpoint_id=None):
    serial = normalize_serial(serial_number)
    if target_type not in ('checkpoint', 'finish'):
        raise IntegrationError('INVALID_PAYLOAD', 'Неверная привязка устройства')
    if target_type == 'checkpoint':
        if not checkpoint_id:
            raise IntegrationError('INVALID_PAYLOAD', 'Выберите отсечку')
        row = conn.execute('SELECT id FROM checkpoints WHERE id = ? AND competition_id = ?',
                           (checkpoint_id, cid)).fetchone()
        if not row:
            raise IntegrationError('INVALID_PAYLOAD', 'Отсечка не найдена')
    else:
        checkpoint_id = None
    try:
        with conn:
            cur = conn.execute(
                'INSERT INTO integration_devices '
                '(competition_id, serial_number, name, target_type, checkpoint_id, active, created_at) '
                'VALUES (?, ?, ?, ?, ?, 1, ?)',
                (cid, serial, (name or '').strip() or None, target_type, checkpoint_id, _iso(_utcnow())))
        return cur.lastrowid
    except sqlite3.IntegrityError:
        raise IntegrationError('INVALID_PAYLOAD', 'Серийный номер уже используется')


def update_device(conn, cid, device_id, name='', target_type='checkpoint', checkpoint_id=None, active=1):
    if target_type not in ('checkpoint', 'finish'):
        raise IntegrationError('INVALID_PAYLOAD', 'Неверная привязка устройства')
    if target_type == 'checkpoint':
        if not checkpoint_id:
            raise IntegrationError('INVALID_PAYLOAD', 'Выберите отсечку')
        row = conn.execute('SELECT id FROM checkpoints WHERE id = ? AND competition_id = ?',
                           (checkpoint_id, cid)).fetchone()
        if not row:
            raise IntegrationError('INVALID_PAYLOAD', 'Отсечка не найдена')
    else:
        checkpoint_id = None
    with conn:
        conn.execute(
            'UPDATE integration_devices SET name = ?, target_type = ?, checkpoint_id = ?, active = ? '
            'WHERE id = ? AND competition_id = ?',
            ((name or '').strip() or None, target_type, checkpoint_id, 1 if active else 0,
             device_id, cid))


def issue_key(conn, cid, device_id, created_by='', ttl_days=KEY_TTL_DAYS):
    device = conn.execute('SELECT * FROM integration_devices WHERE id = ? AND competition_id = ?',
                          (device_id, cid)).fetchone()
    if not device:
        raise IntegrationError('DEVICE_NOT_FOUND', 'Устройство не найдено', 404)
    key_id = secrets.token_urlsafe(9)
    secret = secrets.token_urlsafe(32)
    expires = _utcnow() + timedelta(days=ttl_days)
    with conn:
        conn.execute(
            'INSERT INTO integration_keys '
            '(competition_id, device_id, key_id, name, key_hash, expires_at, created_at, created_by) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (cid, device_id, key_id, device['name'], _hash_secret(secret), _iso(expires),
             _iso(_utcnow()), created_by or ''))
    return f'{KEY_PREFIX}{key_id}.{secret}', expires


def revoke_key(conn, cid, key_id):
    with conn:
        conn.execute('UPDATE integration_keys SET revoked_at = ? WHERE id = ? AND competition_id = ?',
                     (_iso(_utcnow()), key_id, cid))


def authenticate(conn, token, serial_number):
    key_id, secret = decode_token(token)
    row = conn.execute(
        'SELECT k.*, k.id AS key_row_id, d.id AS device_row_id, d.serial_number, '
        'd.active AS device_active, d.target_type, d.checkpoint_id '
        'FROM integration_keys k JOIN integration_devices d ON d.id = k.device_id '
        'WHERE k.key_id = ? AND k.competition_id = d.competition_id', (key_id,)).fetchone()
    if not row:
        raise IntegrationError('KEY_INVALID', 'Неверный ключ', 401)
    if row['revoked_at']:
        raise IntegrationError('KEY_REVOKED', 'Ключ отозван', 401)
    try:
        expires = datetime.fromisoformat(row['expires_at'])
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise IntegrationError('KEY_INVALID', 'Неверный ключ', 401)
    if expires <= _utcnow():
        raise IntegrationError('KEY_EXPIRED', 'Срок действия ключа истёк', 401)
    if not hmac.compare_digest(row['key_hash'], _hash_secret(secret)):
        raise IntegrationError('KEY_INVALID', 'Неверный ключ', 401)
    if row['serial_number'] != serialize_serial(serial_number):
        raise IntegrationError('DEVICE_MISMATCH', 'Серийный номер не совпадает с ключом', 403)
    if not row['device_active']:
        raise IntegrationError('DEVICE_DISABLED', 'Устройство отключено', 403)
    with conn:
        conn.execute('UPDATE integration_keys SET last_used_at = ? WHERE id = ?',
                     (_iso(_utcnow()), row['key_row_id']))
        conn.execute('UPDATE integration_devices SET last_seen_at = ? WHERE id = ?',
                     (_iso(_utcnow()), row['device_row_id']))
    return row


def serialize_serial(value) -> str:
    return (str(value) if value is not None else '').strip()


def _find_race(conn, cid, number, event_dt):
    rows = conn.execute(
        'SELECT r.*, h.min_lap_time, h.heat_number, h.name AS heat_name '
        'FROM races r JOIN participants p ON p.id = r.participant_id '
        'JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND p.number = ?',
        (cid, int(number))).fetchall()
    best = None
    best_dt = None
    for row in rows:
        try:
            start = datetime.fromisoformat(row['start_time'])
            if start.tzinfo is None:
                start = start.replace(tzinfo=event_dt.tzinfo)
        except (TypeError, ValueError):
            continue
        if start <= event_dt and (best is None or start > best_dt):
            best, best_dt = row, start
    return best


def _previous_event(conn, device_id, race_id, number, event_dt):
    rows = conn.execute(
        'SELECT * FROM integration_events WHERE device_id = ? AND race_id = ? AND number = ? '
        "AND status = 'accepted' ORDER BY detected_at DESC", (device_id, race_id, number)).fetchall()
    best = None
    best_dt = None
    for row in rows:
        try:
            dt = datetime.fromisoformat(row['detected_at'])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=event_dt.tzinfo)
        except (TypeError, ValueError):
            continue
        if dt < event_dt and (best is None or dt > best_dt):
            best, best_dt = row, dt
    return best


def record_event(conn, cid, device, event, received_at=None):
    """Записать одно событие в журнал. Результаты не меняются."""
    received_at = received_at or _utcnow()
    event_id = (str(event.get('event_id')) if event.get('event_id') is not None else '').strip()
    if not event_id:
        raise IntegrationError('INVALID_PAYLOAD', 'Не указан event_id')
    number = normalize_number(event.get('number'))
    detected = _parse_dt(event.get('detected_at'))
    if detected > received_at + timedelta(seconds=MAX_FUTURE_SECONDS):
        raise IntegrationError('INVALID_TIME', 'Время события из будущего')
    sequence = event.get('sequence')
    try:
        sequence = int(sequence) if sequence is not None else None
    except (TypeError, ValueError):
        sequence = None
    raw = json.dumps(event, ensure_ascii=False, separators=(',', ':'), default=str)[:16000]
    target_type = device['target_type']
    checkpoint_id = device['checkpoint_id']
    status, reason, race_id = 'accepted', None, None
    # Точный повтор event_id — отдельная запись в журнале.
    if conn.execute('SELECT 1 FROM integration_events WHERE device_id = ? AND event_id = ? LIMIT 1',
                    (device['device_row_id'], event_id)).fetchone():
        status, reason = 'duplicate', 'DUPLICATE_EVENT'
    else:
        participant = conn.execute(
            'SELECT id FROM participants WHERE competition_id = ? AND number = ?',
            (cid, int(number))).fetchone()
        if participant is None:
            status, reason = 'rejected', 'NUMBER_NOT_FOUND'
        else:
            race = _find_race(conn, cid, number, detected)
            if race is None:
                status, reason = 'rejected', 'RACE_NOT_FOUND'
            else:
                race_id = race['id']
                prev = _previous_event(conn, device['device_row_id'], race['id'], number, detected)
                if prev is not None:
                    try:
                        prev_dt = datetime.fromisoformat(prev['detected_at'])
                        if prev_dt.tzinfo is None:
                            prev_dt = prev_dt.replace(tzinfo=detected.tzinfo)
                        window = float(race['min_lap_time'] or 0)
                        if (detected - prev_dt).total_seconds() < window:
                            status, reason = 'duplicate', 'DUPLICATE_INTERVAL'
                    except (TypeError, ValueError):
                        pass
    with conn:
        conn.execute(
            'INSERT INTO integration_events '
            '(competition_id, device_id, key_id, event_id, number, detected_at, received_at, '
            'sequence, target_type, checkpoint_id, race_id, status, reason, raw_json) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (cid, device['device_row_id'], device['key_row_id'], event_id, number, _iso(detected),
             _iso(received_at), sequence, target_type, checkpoint_id, race_id, status, reason, raw))
        conn.execute('UPDATE integration_devices SET last_event_at = ? WHERE id = ?',
                     (_iso(detected), device['device_row_id']))
    return {'event_id': event_id, 'number': number, 'status': status, 'reason': reason}


def list_devices(conn, cid):
    return conn.execute(
        'SELECT d.*, c.name AS checkpoint_name FROM integration_devices d '
        'LEFT JOIN checkpoints c ON c.id = d.checkpoint_id '
        'WHERE d.competition_id = ? ORDER BY d.id DESC', (cid,)).fetchall()


def list_keys(conn, cid, device_id=None):
    sql = ('SELECT k.*, d.serial_number FROM integration_keys k '
           'JOIN integration_devices d ON d.id = k.device_id WHERE k.competition_id = ?')
    args = [cid]
    if device_id:
        sql += ' AND k.device_id = ?'
        args.append(device_id)
    sql += ' ORDER BY k.id DESC'
    return conn.execute(sql, args).fetchall()


def list_events(conn, cid, device_id=None, status=None, limit=500):
    sql = ('SELECT e.*, d.serial_number, c.name AS checkpoint_name '
           'FROM integration_events e JOIN integration_devices d ON d.id = e.device_id '
           'LEFT JOIN checkpoints c ON c.id = e.checkpoint_id WHERE e.competition_id = ?')
    args = [cid]
    if device_id:
        sql += ' AND e.device_id = ?'
        args.append(device_id)
    if status:
        sql += ' AND e.status = ?'
        args.append(status)
    sql += ' ORDER BY e.id DESC LIMIT ?'
    args.append(limit)
    return conn.execute(sql, args).fetchall()
