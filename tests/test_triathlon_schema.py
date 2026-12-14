# -*- coding: utf-8 -*-
"""Ф1/Ф7 триатлона: аддитивная схема дистанций и миграции старых БД."""
import os
import sqlite3
import unittest

from tests.support import ChronoTestCase, TMPROOT

from chrono import db as chrono_db
from chrono import triathlon


OLD_SCHEMA = '''
CREATE TABLE competitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL
);
CREATE TABLE categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL, name TEXT NOT NULL,
    laps_total INTEGER NOT NULL DEFAULT 1, gender TEXT,
    year_from INTEGER, year_to INTEGER, sort_order INTEGER,
    lap_length TEXT, route_length TEXT, hd TEXT, ms TEXT, ts TEXT,
    UNIQUE (competition_id, name)
);
CREATE TABLE heats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL, heat_number INTEGER NOT NULL,
    name TEXT, finish_on_leader INTEGER NOT NULL DEFAULT 0,
    min_lap_time REAL NOT NULL DEFAULT 5, status TEXT NOT NULL DEFAULT 'pending',
    started_at TEXT, finished_at TEXT, format TEXT NOT NULL DEFAULT 'mass',
    start_order TEXT NOT NULL DEFAULT 'number', start_at TEXT, startlist_token TEXT,
    UNIQUE (competition_id, heat_number)
);
CREATE TABLE participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_id INTEGER NOT NULL, number INTEGER, full_name TEXT NOT NULL,
    birth_year INTEGER, category_id INTEGER, gender TEXT, city TEXT, team TEXT,
    phone TEXT, consent_at TEXT, reg_source TEXT,
    UNIQUE (competition_id, number)
);
CREATE TABLE heat_participants (
    heat_id INTEGER NOT NULL, participant_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active', sort_order INTEGER,
    PRIMARY KEY (heat_id, participant_id)
);
CREATE TABLE laps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, race_id INTEGER NOT NULL,
    lap_number INTEGER NOT NULL, lap_time TEXT NOT NULL,
    user_id INTEGER, user_login TEXT,
    UNIQUE (race_id, lap_number)
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO competitions (name) VALUES ('Старое соревнование');
INSERT INTO categories (competition_id, name, laps_total) VALUES (1, 'Старая', 4);
INSERT INTO heats (competition_id, heat_number) VALUES (1, 1);
INSERT INTO participants (competition_id, number, full_name) VALUES (1, 1, 'Старый Участник');
INSERT INTO laps (race_id, lap_number, lap_time) VALUES (1, 1, '2026-01-01T10:00:00');
'''


def _stage(ord_, sport='run', **kw):
    data = {
        'ord': ord_, 'sport': sport, 'label': '', 'length_km': '',
        'laps': 1, 'lap_type_id': None,
        'transit_after': 1,
    }
    data.update(kw)
    return data


class TriathlonMigrationTest(unittest.TestCase):
    """Схема применяется и на свежей, и на старой БД (без новых колонок)."""

    def _path(self, name):
        path = os.path.join(TMPROOT, name)
        if os.path.exists(path):
            os.remove(path)
        return path

    def test_fresh_db_has_distance_schema(self):
        path = self._path('tri-fresh.db')
        chrono_db.init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in ('distances', 'distance_stages', 'comp_stages',
                          'comp_category_stage_laps', 'heat_stages',
                          'category_stage_laps', 'race_stages'):
                self.assertIn(table, tables)
            dist_cols = {r['name'] for r in conn.execute('PRAGMA table_info(distances)')}
            self.assertTrue({'id', 'competition_id', 'name', 'sort_order'} <= dist_cols)
            ds_cols = {r['name'] for r in conn.execute('PRAGMA table_info(distance_stages)')}
            self.assertTrue({'id', 'distance_id', 'ord', 'lap_type_id', 'sport',
                             'laps', 'transit_after'} <= ds_cols)
            cat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(categories)')}
            self.assertIn('distance_id', cat_cols)
            laps_cols = {r['name'] for r in conn.execute('PRAGMA table_info(laps)')}
            self.assertIn('distance_stage_id', laps_cols)
            rs_info = {r['name']: r for r in conn.execute('PRAGMA table_info(race_stages)')}
            self.assertIn('distance_stage_id', rs_info)
            self.assertEqual(rs_info['heat_stage_id']['notnull'], 0)
            idx = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn('idx_distances_comp', idx)
            self.assertIn('idx_distance_stages_distance', idx)
            self.assertIn('idx_race_stages_race_dist', idx)
        finally:
            conn.close()

    def test_old_db_gets_distance_columns_and_tables(self):
        path = self._path('tri-old.db')
        conn = sqlite3.connect(path)
        try:
            conn.executescript(OLD_SCHEMA)
            conn.commit()
        finally:
            conn.close()
        chrono_db.init_db(path)
        chrono_db.init_db(path)  # повторный init не падает
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in ('distances', 'distance_stages', 'comp_stages',
                          'comp_category_stage_laps', 'heat_stages',
                          'category_stage_laps', 'race_stages'):
                self.assertIn(table, tables)
            cat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(categories)')}
            self.assertIn('distance_id', cat_cols)
            laps_cols = {r['name'] for r in conn.execute('PRAGMA table_info(laps)')}
            self.assertIn('distance_stage_id', laps_cols)
            rs_cols = {r['name'] for r in conn.execute('PRAGMA table_info(race_stages)')}
            self.assertIn('distance_stage_id', rs_cols)
            lap = conn.execute('SELECT stage_id, distance_stage_id FROM laps WHERE id = 1').fetchone()
            self.assertIsNotNone(lap)
            self.assertIsNone(lap['stage_id'])
            self.assertIsNone(lap['distance_stage_id'])
        finally:
            conn.close()

    def test_legacy_race_stages_not_null_is_rebuilt_nullable(self):
        path = self._path('tri-rebuild.db')
        chrono_db.init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                hid = conn.execute(
                    "INSERT INTO heats (competition_id, heat_number, kind) VALUES (1, 1, 'triathlon')"
                ).lastrowid
                hs = conn.execute(
                    'INSERT INTO heat_stages (heat_id, ord, sport) VALUES (?, 1, ?)',
                    (hid, 'run')).lastrowid
                pid = conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name) '
                    "VALUES (1, 1, 'Участник')").lastrowid
                rid = conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, start_time) '
                    "VALUES (?, 1, ?, '2026-01-01T10:00:00')", (pid, hid)).lastrowid
                conn.execute('DROP TABLE race_stages')
                conn.execute('''
                    CREATE TABLE race_stages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        race_id INTEGER NOT NULL,
                        heat_stage_id INTEGER NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        start_time TEXT, finish_time TEXT,
                        transit_in_time TEXT, transit_out_time TEXT,
                        FOREIGN KEY (race_id) REFERENCES races(id) ON DELETE CASCADE,
                        FOREIGN KEY (heat_stage_id) REFERENCES heat_stages(id) ON DELETE CASCADE,
                        UNIQUE (race_id, heat_stage_id)
                    )''')
                conn.execute(
                    "INSERT INTO race_stages (race_id, heat_stage_id, status) VALUES (?, ?, 'running')",
                    (rid, hs))
        finally:
            conn.close()
        chrono_db.init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            info = {r['name']: r for r in conn.execute('PRAGMA table_info(race_stages)')}
            self.assertIn('distance_stage_id', info)
            self.assertEqual(info['heat_stage_id']['notnull'], 0)
            row = conn.execute('SELECT * FROM race_stages').fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['heat_stage_id'], hs)
        finally:
            conn.close()


class TriathlonHelpersTest(ChronoTestCase):
    def test_validate_stage_count_and_order(self):
        self.assertEqual(triathlon.validate_stages([_stage(1), _stage(2)]), [])
        self.assertEqual(triathlon.validate_stages(
            [_stage(i) for i in range(1, 6)]), [])
        self.assertTrue(triathlon.validate_stages([_stage(1)]))
        self.assertTrue(triathlon.validate_stages([_stage(i) for i in range(1, 7)]))
        self.assertTrue(triathlon.validate_stages([_stage(1), _stage(3)]))
        self.assertEqual(triathlon.validate_stages([_stage(2), _stage(1)]), [])
        self.assertTrue(triathlon.validate_stages([_stage(1), _stage(1)]))

    def test_validate_stage_fields(self):
        self.assertTrue(triathlon.validate_stages([_stage(1, sport='fly'), _stage(2)]))
        self.assertTrue(triathlon.validate_stages([_stage(1, laps=0), _stage(2)]))
        with self.assertRaises(triathlon.TriathlonError):
            triathlon.normalize_stages([_stage(1)])

    def test_distance_totals(self):
        cat = self.add_category('Дистанция', 9, 1)
        with self.conn:
            did = self.conn.execute(
                'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, 0)',
                (self.comp['id'], 'Женщины')).lastrowid
            for ord_, laps in ((1, 3), (2, 2)):
                self.conn.execute(
                    'INSERT INTO distance_stages (distance_id, ord, sport, laps) '
                    'VALUES (?, ?, ?, ?)', (did, ord_, 'run', laps))
            self.conn.execute('UPDATE categories SET distance_id = ? WHERE id = ?',
                              (did, cat))
        self.assertEqual(triathlon.distance_total_laps(self.conn, did), 5)
        self.assertEqual(triathlon.category_distance_laps(self.conn, cat), 5)
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute("UPDATE heats SET kind = 'triathlon' WHERE id = ?", (hid,))
        self.assertEqual(triathlon.race_laps_total(self.conn, hid, cat), 5)
        # single не изменился
        single_cat = self.add_category('Обычная', 4, 2)
        self.assertEqual(triathlon.race_laps_total(self.conn, self.add_heat(2, 'mass'),
                                                   single_cat), 4)
