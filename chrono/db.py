# -*- coding: utf-8 -*-
"""Базы соревнований: соединения, схема, реестр competitions.json."""
import json
import logging
import os
from pathlib import Path
import sqlite3
from datetime import datetime

from flask import has_request_context, session
from werkzeug.security import generate_password_hash

from chrono.utils import _format_age_range, _parse_age_range, _slugify, _unique_slug

log = logging.getLogger('chrono')


# корень проекта: chrono/db.py → chrono/ → корень
BASE_DIR = str(Path(__file__).resolve().parents[1])

DB_PATH = os.environ.get('CHRONO_DB') or os.path.join(BASE_DIR, 'chrono.db')

LOG_DIR = os.environ.get('CHRONO_LOG_DIR') or os.path.join(BASE_DIR, 'log')

CERT_DIR = os.environ.get('CHRONO_CERT_DIR') or os.path.join(BASE_DIR, 'cert')

DATA_DIR = os.path.dirname(os.path.abspath(DB_PATH))

REGISTRY_PATH = os.environ.get('CHRONO_REGISTRY') or os.path.join(DATA_DIR, 'competitions.json')

COMPS_DIR = os.path.join(DATA_DIR, 'comps')

BACKUP_DIR = os.path.join(DATA_DIR, 'backups')

def _registry_load():
    try:
        with open(REGISTRY_PATH, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {'competitions': []}
    if not isinstance(data, dict):
        return {'competitions': []}
    data.setdefault('competitions', [])
    return _registry_norm(data)

def _registry_save(reg):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = REGISTRY_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(reg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REGISTRY_PATH)

def _registry_find(slug):
    if not slug:
        return None
    for c in _registry_load().get('competitions', []):
        if c.get('slug') == slug:
            return c
    return None

def _comp_db_path(entry):
    path = (entry or {}).get('db') or ''
    # в реестре пути хранятся с «/» — чтобы база переезжала между Windows и Linux
    path = path.replace('\\', '/')
    return path if os.path.isabs(path) else os.path.join(DATA_DIR, path)

def _rel_db_path(path):
    return os.path.relpath(path, DATA_DIR).replace('\\', '/')

def _registry_norm(reg):
    """Проставляет флаги, появившиеся позже (архив, скрытое, только чтение)."""
    for c in reg.get('competitions', []):
        c.setdefault('archived', False)
        c.setdefault('hidden', False)
        c.setdefault('read_only', False)
        c.setdefault('created', '')
    return reg

def _ensure_registry():
    """Первый запуск: существующая база регистрируется как первое соревнование."""
    if os.path.exists(REGISTRY_PATH):
        reg = _registry_load()
        _migrate_competitions()
        return _registry_norm(reg)
    name = 'Соревнование'
    if os.path.exists(DB_PATH):
        try:
            probe = sqlite3.connect(DB_PATH)
            probe.row_factory = sqlite3.Row
            row = probe.execute('SELECT name FROM competitions ORDER BY id LIMIT 1').fetchone()
            if row and row['name']:
                name = row['name']
            probe.close()
        except Exception:
            pass
    reg = {'competitions': []}
    reg['competitions'].append({
        'slug': _unique_slug(_slugify(name), reg),
        'name': name,
        'db': _rel_db_path(DB_PATH),
        'created': datetime.now().isoformat(timespec='seconds'),
        'read_only': False,
    })
    _registry_save(reg)
    return reg

def _active_db_path():
    """Файл базы текущего соревнования (из сессии), иначе — база по умолчанию."""
    slug = None
    if has_request_context():
        slug = session.get('comp')
    if slug:
        entry = _registry_find(slug)
        if entry:
            return _comp_db_path(entry)
    return DB_PATH

def _create_competition_db(path, name, admin_login, admin_password, fmt='mass'):
    """Создаёт пустую базу соревнования с заданным администратором и форматом."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    init_db(path)
    conn = _connect(path)
    try:
        with conn:
            row = conn.execute('SELECT id FROM competitions ORDER BY id LIMIT 1').fetchone()
            if row:
                conn.execute('UPDATE competitions SET name = ?, format = ? WHERE id = ?',
                             (name, fmt, row['id']))
            else:
                conn.execute('INSERT INTO competitions (name, format) VALUES (?, ?)', (name, fmt))
            conn.execute('DELETE FROM users')
            conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) VALUES (?, ?, 1, ?, ?)',
                (admin_login, generate_password_hash(admin_password), 'admin', datetime.now().isoformat()))
    finally:
        conn.close()

def _create_timing_log(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS timing_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        competition_id INTEGER,
        heat_id INTEGER,
        race_id INTEGER,
        participant_id INTEGER,
        source TEXT NOT NULL,
        action TEXT NOT NULL,
        ok INTEGER NOT NULL DEFAULT 0,
        reason TEXT,
        number TEXT,
        full_name TEXT,
        user_login TEXT,
        detail TEXT
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_timing_log_created ON timing_log (created_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_timing_log_comp ON timing_log (competition_id)')

def _add_column_if_missing(conn, table, column, ddl):
    """Аддитивно добавляет колонку; повторное добавление не считается ошибкой."""
    cols = {r['name'] for r in conn.execute('PRAGMA table_info(%s)' % table).fetchall()}
    if column in cols:
        return False
    try:
        conn.execute('ALTER TABLE %s ADD COLUMN %s %s' % (table, column, ddl))
        return True
    except sqlite3.OperationalError as exc:
        if 'duplicate column' in str(exc).lower():
            return False
        raise


_RACE_STAGES_DDL = '''
    CREATE TABLE race_stages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        race_id INTEGER NOT NULL,
        heat_stage_id INTEGER,
        distance_stage_id INTEGER,
        status TEXT NOT NULL DEFAULT 'pending',
        start_time TEXT, finish_time TEXT,
        transit_in_time TEXT, transit_out_time TEXT,
        FOREIGN KEY (race_id) REFERENCES races(id) ON DELETE CASCADE,
        FOREIGN KEY (heat_stage_id) REFERENCES heat_stages(id) ON DELETE CASCADE,
        FOREIGN KEY (distance_stage_id) REFERENCES distance_stages(id),
        UNIQUE (race_id, heat_stage_id)
    )
'''


def _ensure_race_stages_nullable(conn):
    """Пересобирает race_stages, если legacy-колонка heat_stage_id NOT NULL.

    Новые заезды триатлона получают этапы только через distance_stage_id,
    поэтому heat_stage_id должен допускать NULL. Данные не теряются.
    """
    info = conn.execute('PRAGMA table_info(race_stages)').fetchall()
    if not info:
        return False
    heat_col = next((r for r in info if r['name'] == 'heat_stage_id'), None)
    if heat_col is None or not heat_col['notnull']:
        return False
    old_cols = [r['name'] for r in info]
    shared = ['id', 'race_id', 'heat_stage_id', 'distance_stage_id', 'status',
              'start_time', 'finish_time', 'transit_in_time', 'transit_out_time']
    present = [c for c in shared if c in old_cols]
    cols_sql = ', '.join(present)
    conn.execute('ALTER TABLE race_stages RENAME TO race_stages_legacy_tmp')
    conn.execute(_RACE_STAGES_DDL)
    conn.execute('INSERT INTO race_stages (%s) SELECT %s FROM race_stages_legacy_tmp'
                 % (cols_sql, cols_sql))
    conn.execute('DROP TABLE race_stages_legacy_tmp')
    return True


def _migrate_schema(conn):
    """Добавляет колонки, появившиеся в новых версиях схемы."""
    comp_cols = {r['name'] for r in conn.execute('PRAGMA table_info(competitions)').fetchall()}
    if 'format' not in comp_cols:
        conn.execute("ALTER TABLE competitions ADD COLUMN format TEXT NOT NULL DEFAULT 'mass'")
    cat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(categories)').fetchall()}
    if 'age_range' not in cat_cols:
        conn.execute('ALTER TABLE categories ADD COLUMN age_range TEXT')
    if 'lap_type_id' not in cat_cols:
        conn.execute('ALTER TABLE categories ADD COLUMN lap_type_id INTEGER')
    heat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(heats)').fetchall()}
    if 'start_dir' not in heat_cols:
        conn.execute("ALTER TABLE heats ADD COLUMN start_dir TEXT NOT NULL DEFAULT 'asc'")
    # триатлон на соревновании: вид/структура, режим транзита и авто-старт
    _add_column_if_missing(conn, 'competitions', 'kind', "TEXT NOT NULL DEFAULT 'single'")
    _add_column_if_missing(conn, 'competitions', 'transit_mode', "TEXT NOT NULL DEFAULT 'skip'")
    _add_column_if_missing(conn, 'competitions', 'auto_next_start', 'INTEGER NOT NULL DEFAULT 0')
    # круг: допустимые виды спорта через запятую ('' = любые)
    _add_column_if_missing(conn, 'lap_types', 'sports', "TEXT NOT NULL DEFAULT ''")
    # этап шаблона ссылается на круг, из которого берутся длина и название
    _add_column_if_missing(conn, 'comp_stages', 'lap_type_id',
                           'INTEGER REFERENCES lap_types(id) ON DELETE SET NULL')
    # триатлон: тип старта, режим транзита и авто-старт следующего этапа
    _add_column_if_missing(conn, 'heats', 'kind', "TEXT NOT NULL DEFAULT 'single'")
    _add_column_if_missing(conn, 'heats', 'transit_mode', "TEXT NOT NULL DEFAULT 'skip'")
    _add_column_if_missing(conn, 'heats', 'auto_next_start', 'INTEGER NOT NULL DEFAULT 0')
    # круг принадлежит этапу; NULL — legacy-одиночный старт
    _add_column_if_missing(conn, 'laps', 'stage_id',
                           'INTEGER REFERENCES heat_stages(id) ON DELETE CASCADE')
    # новая модель дистанций: категория → дистанция, этапы заезда и круги → этап дистанции
    _add_column_if_missing(conn, 'categories', 'distance_id',
                           'INTEGER REFERENCES distances(id) ON DELETE SET NULL')
    _add_column_if_missing(conn, 'race_stages', 'distance_stage_id',
                           'INTEGER REFERENCES distance_stages(id)')
    _add_column_if_missing(conn, 'laps', 'distance_stage_id',
                           'INTEGER REFERENCES distance_stages(id)')
    _ensure_race_stages_nullable(conn)
    hp_cols = {r['name'] for r in conn.execute('PRAGMA table_info(heat_participants)').fetchall()}
    if 'rating' not in hp_cols:
        conn.execute('ALTER TABLE heat_participants ADD COLUMN rating REAL NOT NULL DEFAULT 0')
    part_cols = {r['name'] for r in conn.execute('PRAGMA table_info(participants)').fetchall()}
    if 'fee_paid' not in part_cols:
        conn.execute('ALTER TABLE participants ADD COLUMN fee_paid INTEGER NOT NULL DEFAULT 0')


def _migrate_age_ranges(conn):
    """Заполняет/исправляет age_range у категорий и подставляет дату старта."""
    rows = conn.execute(
        'SELECT id, year_from, year_to, age_range FROM categories').fetchall()
    todo = []
    for r in rows:
        _age_min, _age_max, err = _parse_age_range(r['age_range'])
        if (r['age_range'] or '').strip() and not err:
            continue
        if r['year_from'] is None and r['year_to'] is None:
            continue
        todo.append(r)
    if not todo:
        return
    row = conn.execute("SELECT value FROM settings WHERE key = 'start_date'").fetchone()
    start = ((row['value'] if row else '') or '').strip()
    if not start:
        start = datetime.now().strftime('%Y-%m-%d')
        conn.execute("INSERT INTO settings (key, value) VALUES ('start_date', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (start,))
    start_year = int(start[:4]) if start[:4].isdigit() else datetime.now().year
    for r in todo:
        if r['year_from'] is None and r['year_to'] is None:
            # некорректная строка без годов — сбрасываем (условий по возрасту не остаётся)
            conn.execute('UPDATE categories SET age_range = ? WHERE id = ?', ('', r['id']))
            continue
        age_min = (start_year - r['year_to']) if r['year_to'] is not None else None
        age_max = (start_year - r['year_from']) if r['year_from'] is not None else None
        # 1900 у старых категорий означал «без верхней границы»
        if r['year_from'] is not None and r['year_from'] <= 1900:
            age_max = None
        if r['year_to'] is not None and r['year_to'] >= start_year + 1:
            age_min = None
        if age_min is not None:
            age_min = max(0, age_min)
        if age_max is not None and age_max > 120:
            age_max = None
        if age_min is not None and age_min > 120:
            age_min = 0
        if age_min is not None and age_max is not None and age_min > age_max:
            age_min, age_max = age_max, age_min
        conn.execute('UPDATE categories SET age_range = ? WHERE id = ?',
                     (_format_age_range(age_min, age_max), r['id']))


def _migrate_lap_types(conn):
    """Один общий круг на соревнование + привязка старых категорий."""
    try:
        comp = conn.execute('SELECT id FROM competitions ORDER BY id LIMIT 1').fetchone()
        if not comp:
            return
        cid = comp['id']
        laps = conn.execute(
            'SELECT id FROM lap_types WHERE competition_id = ? ORDER BY sort_order, id',
            (cid,)).fetchall()
        if not laps:
            prototype = conn.execute(
                'SELECT lap_length, hd, ms, ts FROM categories '
                'WHERE competition_id = ? AND ('
                'COALESCE(lap_length, \'\') <> \'\' OR COALESCE(hd, \'\') <> \'\' '
                'OR COALESCE(ms, \'\') <> \'\' OR COALESCE(ts, \'\') <> \'\') '
                'ORDER BY sort_order, id LIMIT 1', (cid,)).fetchone()
            conn.execute(
                'INSERT INTO lap_types (competition_id, name, length_km, hd, ms, ts, sort_order) '
                'VALUES (?, ?, ?, ?, ?, ?, 0)',
                (cid, 'Круг 1', *(prototype if prototype else (None, None, None, None))))
            laps = conn.execute(
                'SELECT id FROM lap_types WHERE competition_id = ? ORDER BY sort_order, id',
                (cid,)).fetchall()
        default_id = laps[0]['id']
        conn.execute(
            'UPDATE categories SET lap_type_id = ? WHERE competition_id = ? '
            'AND lap_type_id IS NULL', (default_id, cid))
        lap = conn.execute('SELECT * FROM lap_types WHERE id = ?', (default_id,)).fetchone()
        if lap:
            conn.execute(
                'UPDATE categories SET lap_length = ?, hd = ?, ms = ?, ts = ? '
                'WHERE competition_id = ? AND lap_type_id = ?',
                (lap['length_km'], lap['hd'], lap['ms'], lap['ts'], cid, default_id))
    except Exception:
        try:
            log.exception('Миграция кругов не удалась')
        except Exception:
            pass


def _migrate_comp_triathlon(conn):
    """Backfill шаблона триатлона на соревновании из существующих стартов.

    Для старых баз: если у соревнования есть триатлон-старт, а шаблона ещё нет,
    настройки и этапы копируются из первого такого старта. Только аддитивно:
    heat_stages/race_stages не меняются.
    """
    try:
        from chrono.triathlon import backfill_competition_template
        backfill_competition_template(conn)
    except Exception:
        try:
            log.exception('Backfill триатлона не удался')
        except Exception:
            pass


def _migrate_distances_model(conn):
    """Backfill именованных дистанций из legacy-шаблона comp_stages.

    Создаёт distances/distance_stages, назначает их триатлон-категориям и
    связывает старые race_stages/laps с новыми этапами дистанции. Идемпотентно.
    """
    try:
        from chrono.triathlon import backfill_distances
        backfill_distances(conn)
    except Exception:
        try:
            log.exception('Backfill дистанций не удался')
        except Exception:
            pass


def _sqlite_lower(value):
    """lower() для SQLite на Python: регистронезависим для кириллицы."""
    if value is None:
        return None
    try:
        return str(value).lower()
    except Exception:
        return value


def _sqlite_norm(value):
    """Нормализация текста для поиска — та же, что _norm_name() в chrono.catalog.

    Встроенные lower()/LIKE в SQLite понимают только ASCII, поэтому без ICU
    «ПРИВЕТ» и «привет» для них разные строки. Функция приводит текст к тому же
    виду, что и Python-фильтры: нижний регистр, ё→е, схлопнутые пробелы.
    """
    if value is None:
        return ''
    try:
        return ' '.join(str(value).lower().replace('ё', 'е').split())
    except Exception:
        return ''


def _sqlite_nocase(left, right):
    """COLLATE NOCASE с корректным Unicode-регистром (Python str.lower)."""
    try:
        a = '' if left is None else str(left).lower()
        b = '' if right is None else str(right).lower()
        return (a > b) - (a < b)
    except Exception:
        return 0


def _register_sql_functions(conn):
    """Регистрирует на соединении Unicode-версии lower()/NOCASE.

    SQLite без ICU считает регистр только для ASCII. Переопределяем встроенные
    lower() и NOCASE на Python-реализацию, а chrono_norm() используем в
    SQL-фильтрах участников (город/команда/поиск) вместо фильтрации в Python.
    """
    try:
        conn.create_function('lower', 1, _sqlite_lower, deterministic=True)
        conn.create_function('chrono_norm', 1, _sqlite_norm, deterministic=True)
    except TypeError:  # старый Python без deterministic=
        conn.create_function('lower', 1, _sqlite_lower)
        conn.create_function('chrono_norm', 1, _sqlite_norm)
    conn.create_collation('NOCASE', _sqlite_nocase)


def _connect(path):
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    _register_sql_functions(conn)
    return conn

def _db_key(conn):
    """Ключ базы соревнования (путь файла): id соревнований в разных базах совпадают."""
    try:
        for row in conn.execute('PRAGMA database_list').fetchall():
            if row[1] == 'main':
                return row[2] or ''
    except Exception:
        pass
    return ''


def get_db():
    """Соединение с базой текущего соревнования."""
    return _connect(_active_db_path())

def init_db(path=None):
    from chrono.settings import (AUTH_PASSWORD, AUTH_USERNAME, COMPETITION_DEFAULTS,
                                 ITT_DEFAULTS, PROTOCOL_DEFAULTS,
                                 _reload_settings_cache_from_db)
    conn = _connect(path or DB_PATH)
    try:
        conn.execute('PRAGMA journal_mode = WAL')
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                role TEXT NOT NULL DEFAULT 'judge',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS competitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                format TEXT NOT NULL DEFAULT 'mass',
                kind TEXT NOT NULL DEFAULT 'single',
                transit_mode TEXT NOT NULL DEFAULT 'skip',
                auto_next_start INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS lap_types (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                competition_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                length_km TEXT,
                sports TEXT NOT NULL DEFAULT '',
                hd TEXT, ms TEXT, ts TEXT,
                sort_order INTEGER,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                UNIQUE (competition_id, name)
            );
            CREATE TABLE IF NOT EXISTS distances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                competition_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                UNIQUE (competition_id, name)
            );
            CREATE TABLE IF NOT EXISTS distance_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                distance_id INTEGER NOT NULL,
                ord INTEGER NOT NULL,
                lap_type_id INTEGER,
                sport TEXT NOT NULL,
                laps INTEGER NOT NULL DEFAULT 1,
                transit_after INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (distance_id) REFERENCES distances(id) ON DELETE CASCADE,
                FOREIGN KEY (lap_type_id) REFERENCES lap_types(id) ON DELETE RESTRICT,
                UNIQUE (distance_id, ord)
            );
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT, competition_id INTEGER NOT NULL, name TEXT NOT NULL,
                laps_total INTEGER NOT NULL DEFAULT 1, gender TEXT, year_from INTEGER, year_to INTEGER,
                sort_order INTEGER, lap_length TEXT, route_length TEXT, hd TEXT, ms TEXT, ts TEXT,
                lap_type_id INTEGER, distance_id INTEGER,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (lap_type_id) REFERENCES lap_types(id) ON DELETE SET NULL,
                FOREIGN KEY (distance_id) REFERENCES distances(id) ON DELETE SET NULL,
                UNIQUE (competition_id, name)
            );
            CREATE TABLE IF NOT EXISTS participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT, competition_id INTEGER NOT NULL, number INTEGER,
                full_name TEXT NOT NULL, birth_year INTEGER, category_id INTEGER, gender TEXT,
                city TEXT, team TEXT, phone TEXT, consent_at TEXT, reg_source TEXT,
                fee_paid INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE RESTRICT, UNIQUE (competition_id, number)
            );
            CREATE TABLE IF NOT EXISTS registrations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                competition_id INTEGER NOT NULL,
                participant_id INTEGER,
                full_name TEXT,
                birth_year INTEGER,
                gender TEXT,
                city TEXT,
                team TEXT,
                phone TEXT,
                category_id INTEGER,
                category_name TEXT,
                consent_at TEXT,
                created_at TEXT NOT NULL,
                ip TEXT,
                user_agent TEXT,
                browser TEXT,
                os TEXT,
                device TEXT,
                accept_language TEXT,
                referer TEXT,
                raw_json TEXT,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (participant_id) REFERENCES participants(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_reg_comp ON registrations(competition_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_reg_pid ON registrations(participant_id);
            CREATE TABLE IF NOT EXISTS heats (
                id INTEGER PRIMARY KEY AUTOINCREMENT, competition_id INTEGER NOT NULL, heat_number INTEGER NOT NULL,
                name TEXT, finish_on_leader INTEGER NOT NULL DEFAULT 0, min_lap_time REAL NOT NULL DEFAULT 5,
                status TEXT NOT NULL DEFAULT 'pending',
                started_at TEXT, finished_at TEXT, format TEXT NOT NULL DEFAULT 'mass',
                start_order TEXT NOT NULL DEFAULT 'number',
                start_at TEXT, startlist_token TEXT,
                kind TEXT NOT NULL DEFAULT 'single',
                transit_mode TEXT NOT NULL DEFAULT 'skip',
                auto_next_start INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                UNIQUE (competition_id, heat_number)
            );
            CREATE TABLE IF NOT EXISTS heat_categories (
                heat_id INTEGER NOT NULL, category_id INTEGER NOT NULL, PRIMARY KEY (heat_id, category_id),
                FOREIGN KEY (heat_id) REFERENCES heats(id) ON DELETE CASCADE, FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS heat_participants (
                heat_id INTEGER NOT NULL, participant_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active',
                sort_order INTEGER,
                PRIMARY KEY (heat_id, participant_id), FOREIGN KEY (heat_id) REFERENCES heats(id) ON DELETE CASCADE,
                FOREIGN KEY (participant_id) REFERENCES participants(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS comp_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                competition_id INTEGER NOT NULL,
                ord INTEGER NOT NULL,
                sport TEXT NOT NULL,
                label TEXT,
                length_km TEXT,
                laps_default INTEGER NOT NULL DEFAULT 1,
                lap_type_id INTEGER,
                transit_after INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (lap_type_id) REFERENCES lap_types(id) ON DELETE SET NULL,
                UNIQUE (competition_id, ord)
            );
            CREATE TABLE IF NOT EXISTS comp_category_stage_laps (
                category_id INTEGER NOT NULL,
                comp_stage_id INTEGER NOT NULL,
                laps INTEGER NOT NULL,
                PRIMARY KEY (category_id, comp_stage_id),
                FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE,
                FOREIGN KEY (comp_stage_id) REFERENCES comp_stages(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS heat_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                heat_id INTEGER NOT NULL,
                ord INTEGER NOT NULL,
                sport TEXT NOT NULL,
                label TEXT,
                length_km TEXT,
                laps_default INTEGER NOT NULL DEFAULT 1,
                lap_type_id INTEGER,
                transit_after INTEGER NOT NULL DEFAULT 1,
                start_mode TEXT NOT NULL DEFAULT 'individual',
                FOREIGN KEY (heat_id) REFERENCES heats(id) ON DELETE CASCADE,
                FOREIGN KEY (lap_type_id) REFERENCES lap_types(id) ON DELETE SET NULL,
                UNIQUE (heat_id, ord)
            );
            CREATE TABLE IF NOT EXISTS category_stage_laps (
                category_id INTEGER NOT NULL,
                heat_stage_id INTEGER NOT NULL,
                laps INTEGER NOT NULL,
                PRIMARY KEY (category_id, heat_stage_id),
                FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE,
                FOREIGN KEY (heat_stage_id) REFERENCES heat_stages(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS races (
                id INTEGER PRIMARY KEY AUTOINCREMENT, participant_id INTEGER NOT NULL, competition_id INTEGER NOT NULL,
                heat_id INTEGER, laps_total INTEGER NOT NULL DEFAULT 1, planned_laps INTEGER,
                start_time TEXT NOT NULL, finish_time TEXT,
                status TEXT NOT NULL DEFAULT 'running', laps_behind INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (participant_id) REFERENCES participants(id) ON DELETE CASCADE,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE, FOREIGN KEY (heat_id) REFERENCES heats(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS laps (
                id INTEGER PRIMARY KEY AUTOINCREMENT, race_id INTEGER NOT NULL, lap_number INTEGER NOT NULL,
                lap_time TEXT NOT NULL, user_id INTEGER, user_login TEXT,
                stage_id INTEGER,
                distance_stage_id INTEGER,
                FOREIGN KEY (race_id) REFERENCES races(id) ON DELETE CASCADE,
                FOREIGN KEY (stage_id) REFERENCES heat_stages(id) ON DELETE CASCADE,
                FOREIGN KEY (distance_stage_id) REFERENCES distance_stages(id),
                UNIQUE (race_id, lap_number)
            );
            CREATE TABLE IF NOT EXISTS race_stages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                race_id INTEGER NOT NULL,
                heat_stage_id INTEGER,
                distance_stage_id INTEGER,
                status TEXT NOT NULL DEFAULT 'pending',
                start_time TEXT, finish_time TEXT,
                transit_in_time TEXT, transit_out_time TEXT,
                FOREIGN KEY (race_id) REFERENCES races(id) ON DELETE CASCADE,
                FOREIGN KEY (heat_stage_id) REFERENCES heat_stages(id) ON DELETE CASCADE,
                FOREIGN KEY (distance_stage_id) REFERENCES distance_stages(id),
                UNIQUE (race_id, heat_stage_id)
            );
            CREATE TABLE IF NOT EXISTS checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                competition_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                relative_pct REAL,
                relative_pct_manual INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS heat_checkpoints (
                heat_id INTEGER NOT NULL,
                checkpoint_id INTEGER NOT NULL,
                PRIMARY KEY (heat_id, checkpoint_id),
                FOREIGN KEY (heat_id) REFERENCES heats(id) ON DELETE CASCADE,
                FOREIGN KEY (checkpoint_id) REFERENCES checkpoints(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS race_splits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                race_id INTEGER NOT NULL,
                checkpoint_id INTEGER NOT NULL,
                lap_number INTEGER NOT NULL,
                time TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'manual',
                user_id INTEGER,
                user_login TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (race_id) REFERENCES races(id) ON DELETE CASCADE,
                FOREIGN KEY (checkpoint_id) REFERENCES checkpoints(id) ON DELETE CASCADE,
                UNIQUE (race_id, checkpoint_id, lap_number)
            );
            CREATE TABLE IF NOT EXISTS user_checkpoints (
                user_id INTEGER NOT NULL,
                checkpoint_id INTEGER NOT NULL,
                PRIMARY KEY (user_id, checkpoint_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (checkpoint_id) REFERENCES checkpoints(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (checkpoint_id) REFERENCES checkpoints(id) ON DELETE SET NULL,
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
                last_used_at TEXT,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (device_id) REFERENCES integration_devices(id) ON DELETE CASCADE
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
                raw_json TEXT,
                FOREIGN KEY (competition_id) REFERENCES competitions(id) ON DELETE CASCADE,
                FOREIGN KEY (device_id) REFERENCES integration_devices(id) ON DELETE CASCADE,
                FOREIGN KEY (key_id) REFERENCES integration_keys(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_integration_devices_comp ON integration_devices(competition_id, active);
            CREATE INDEX IF NOT EXISTS idx_integration_keys_device ON integration_keys(device_id, expires_at);
            CREATE INDEX IF NOT EXISTS idx_integration_events_device ON integration_events(device_id, detected_at);
            CREATE INDEX IF NOT EXISTS idx_integration_events_comp ON integration_events(competition_id, status, id DESC);
            CREATE INDEX IF NOT EXISTS idx_integration_events_uid ON integration_events(device_id, event_id);
        ''')
        _create_timing_log(conn)

        _migrate_schema(conn)

        for k, v in ITT_DEFAULTS.items():
            conn.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (k, v))
        for k, v in PROTOCOL_DEFAULTS.items():
            conn.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (k, v))
        for k, v in COMPETITION_DEFAULTS.items():
            conn.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (k, v))

        _migrate_age_ranges(conn)
        _migrate_lap_types(conn)
        _migrate_comp_triathlon(conn)
        _migrate_distances_model(conn)

        if not conn.execute('SELECT 1 FROM users LIMIT 1').fetchone():
            conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) VALUES (?, ?, 1, ?, ?)',
                (AUTH_USERNAME, generate_password_hash(AUTH_PASSWORD), 'admin', datetime.now().isoformat())
            )
            print(f'👤 Создан администратор по умолчанию: {AUTH_USERNAME}', flush=True)

        conn.executescript('''
            CREATE INDEX IF NOT EXISTS idx_checkpoints_competition ON checkpoints(competition_id, active, sort_order);
            CREATE INDEX IF NOT EXISTS idx_heat_checkpoints_heat ON heat_checkpoints(heat_id);
            CREATE INDEX IF NOT EXISTS idx_race_splits_race ON race_splits(race_id, checkpoint_id, lap_number);
            CREATE INDEX IF NOT EXISTS idx_user_checkpoints_user ON user_checkpoints(user_id);
            CREATE INDEX IF NOT EXISTS idx_participants_competition ON participants(competition_id);
            CREATE INDEX IF NOT EXISTS idx_categories_competition   ON categories(competition_id);
            CREATE INDEX IF NOT EXISTS idx_heats_competition        ON heats(competition_id);
            CREATE INDEX IF NOT EXISTS idx_races_competition        ON races(competition_id);
            CREATE INDEX IF NOT EXISTS idx_races_participant        ON races(participant_id);
            CREATE INDEX IF NOT EXISTS idx_races_heat               ON races(heat_id);
            CREATE INDEX IF NOT EXISTS idx_laps_race                ON laps(race_id);
            CREATE INDEX IF NOT EXISTS idx_laps_race_lap            ON laps(race_id, lap_number);
            CREATE INDEX IF NOT EXISTS idx_participants_comp_number ON participants(competition_id, number);
            CREATE INDEX IF NOT EXISTS idx_races_participant_status ON races(participant_id, status);
            CREATE INDEX IF NOT EXISTS idx_races_heat_status        ON races(heat_id, status);
            CREATE INDEX IF NOT EXISTS idx_races_comp_status        ON races(competition_id, status);
            CREATE INDEX IF NOT EXISTS idx_race_splits_checkpoint   ON race_splits(checkpoint_id);
            CREATE INDEX IF NOT EXISTS idx_participants_comp_category ON participants(competition_id, category_id);
            CREATE INDEX IF NOT EXISTS idx_heat_participants_participant ON heat_participants(participant_id);
            CREATE INDEX IF NOT EXISTS idx_heat_stages_heat ON heat_stages(heat_id);
            CREATE INDEX IF NOT EXISTS idx_race_stages_race ON race_stages(race_id);
            CREATE INDEX IF NOT EXISTS idx_category_stage_laps_stage ON category_stage_laps(heat_stage_id);
            CREATE INDEX IF NOT EXISTS idx_comp_stages_comp ON comp_stages(competition_id);
            CREATE INDEX IF NOT EXISTS idx_comp_category_stage_laps_stage ON comp_category_stage_laps(comp_stage_id);
            CREATE INDEX IF NOT EXISTS idx_distances_comp ON distances(competition_id, sort_order);
            CREATE INDEX IF NOT EXISTS idx_distance_stages_distance ON distance_stages(distance_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_race_stages_race_dist
                ON race_stages(race_id, distance_stage_id)
                WHERE distance_stage_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_laps_distance_stage ON laps(distance_stage_id);

            -- Совместимость: любой путь создания заезда (в т.ч. судейское табло)
            -- для триатлона сразу получает laps_total = Σ кругов дистанции категории.
            DROP TRIGGER IF EXISTS trg_races_triathlon_laps;
            CREATE TRIGGER trg_races_triathlon_laps
            AFTER INSERT ON races
            WHEN (SELECT kind FROM heats WHERE id = NEW.heat_id) = 'triathlon'
            BEGIN
                UPDATE races
                   SET laps_total = CASE
                           WHEN EXISTS (
                               SELECT 1 FROM distance_stages ds
                                WHERE ds.distance_id = COALESCE(
                                    (SELECT c.distance_id FROM categories c
                                      WHERE c.id = (SELECT p.category_id FROM participants p
                                                     WHERE p.id = NEW.participant_id)),
                                    (SELECT d.id FROM distances d
                                      WHERE d.competition_id = NEW.competition_id
                                      ORDER BY d.sort_order, d.id LIMIT 1)))
                           THEN (SELECT COALESCE(SUM(ds.laps), 0) FROM distance_stages ds
                                  WHERE ds.distance_id = COALESCE(
                                    (SELECT c.distance_id FROM categories c
                                      WHERE c.id = (SELECT p.category_id FROM participants p
                                                     WHERE p.id = NEW.participant_id)),
                                    (SELECT d.id FROM distances d
                                      WHERE d.competition_id = NEW.competition_id
                                      ORDER BY d.sort_order, d.id LIMIT 1)))
                           ELSE NEW.laps_total END,
                       planned_laps = CASE
                           WHEN EXISTS (
                               SELECT 1 FROM distance_stages ds
                                WHERE ds.distance_id = COALESCE(
                                    (SELECT c.distance_id FROM categories c
                                      WHERE c.id = (SELECT p.category_id FROM participants p
                                                     WHERE p.id = NEW.participant_id)),
                                    (SELECT d.id FROM distances d
                                      WHERE d.competition_id = NEW.competition_id
                                      ORDER BY d.sort_order, d.id LIMIT 1)))
                           THEN (SELECT COALESCE(SUM(ds.laps), 0) FROM distance_stages ds
                                  WHERE ds.distance_id = COALESCE(
                                    (SELECT c.distance_id FROM categories c
                                      WHERE c.id = (SELECT p.category_id FROM participants p
                                                     WHERE p.id = NEW.participant_id)),
                                    (SELECT d.id FROM distances d
                                      WHERE d.competition_id = NEW.competition_id
                                      ORDER BY d.sort_order, d.id LIMIT 1)))
                           ELSE NEW.planned_laps END
                 WHERE id = NEW.id;
            END;
        ''')

        conn.commit()
        _reload_settings_cache_from_db(conn, path or DB_PATH)
        _get_competition(conn)   # в базе всегда есть одно соревнование
        # после создания соревнования гарантируем хотя бы один круг
        _migrate_lap_types(conn)
        conn.commit()
    finally:
        conn.close()

_competitions_migrated = False

def _sync_registry_format(entry, path):
    """Пишет формат соревнования в реестр (для бейджа на странице входа)."""
    try:
        conn = _connect(path)
        try:
            row = conn.execute('SELECT format FROM competitions ORDER BY id LIMIT 1').fetchone()
        finally:
            conn.close()
    except Exception:
        return False
    if not row:
        return False
    fmt = row['format'] if row['format'] in ('mass', 'itt') else 'mass'
    if entry.get('format') != fmt:
        entry['format'] = fmt
        return True
    return False

def _migrate_competitions():
    """Обновляет схему во всех базах соревнований (один раз за процесс)."""
    global _competitions_migrated
    if _competitions_migrated:
        return
    _competitions_migrated = True
    try:
        reg = _registry_load()
    except Exception:
        return
    changed = False
    for c in reg.get('competitions', []):
        path = _comp_db_path(c)
        if not os.path.exists(path):
            continue
        try:
            init_db(path)
            if _sync_registry_format(c, path):
                changed = True
        except Exception:
            try:
                log.exception('Миграция базы не удалась: %s', path)
            except Exception:
                pass
    if changed:
        try:
            _registry_save(reg)
        except Exception:
            try:
                log.exception('Не удалось сохранить реестр после миграции')
            except Exception:
                pass

DEFAULT_COMPETITION_NAME = os.environ.get('CHRONO_COMPETITION', 'Соревнование')

def _get_competition(conn):
    """Единственное соревнование в базе. Создаётся автоматически при первом запуске."""
    comp = conn.execute('SELECT * FROM competitions ORDER BY id LIMIT 1').fetchone()
    if comp: return comp
    with conn:
        cid = conn.execute('INSERT INTO competitions (name) VALUES (?)', (DEFAULT_COMPETITION_NAME,)).lastrowid
    return conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()

PEOPLE_DB = os.path.join(DATA_DIR, 'people.db')

RATINGS_DB = os.path.join(DATA_DIR, 'ratings.db')
