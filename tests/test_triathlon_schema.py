# -*- coding: utf-8 -*-
"""Ф1 триатлона: аддитивная схема, хелперы этапов, редактор старта."""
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
        'laps_default': 1, 'lap_type_id': None,
        'transit_after': 1, 'start_mode': 'individual',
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

    def test_fresh_db_has_triathlon_schema(self):
        path = self._path('tri-fresh.db')
        chrono_db.init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in ('comp_stages', 'comp_category_stage_laps',
                          'heat_stages', 'category_stage_laps', 'race_stages'):
                self.assertIn(table, tables)
            comp_cols = {r['name'] for r in conn.execute('PRAGMA table_info(competitions)')}
            self.assertTrue({'kind', 'transit_mode', 'auto_next_start'} <= comp_cols)
            lap_type_cols = {r['name'] for r in conn.execute('PRAGMA table_info(lap_types)')}
            self.assertIn('sports', lap_type_cols)
            comp_stage_cols = {r['name'] for r in conn.execute('PRAGMA table_info(comp_stages)')}
            self.assertTrue({'id', 'competition_id', 'ord', 'sport', 'label', 'length_km',
                             'laps_default', 'lap_type_id', 'transit_after'} <= comp_stage_cols)
            comp_laps_cols = {r['name'] for r in conn.execute(
                'PRAGMA table_info(comp_category_stage_laps)')}
            self.assertTrue({'category_id', 'comp_stage_id', 'laps'} <= comp_laps_cols)
            heat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(heats)')}
            self.assertTrue({'kind', 'transit_mode', 'auto_next_start'} <= heat_cols)
            laps_cols = {r['name'] for r in conn.execute('PRAGMA table_info(laps)')}
            self.assertIn('stage_id', laps_cols)
            stage_cols = {r['name'] for r in conn.execute('PRAGMA table_info(heat_stages)')}
            self.assertTrue({'id', 'heat_id', 'ord', 'sport', 'label', 'length_km',
                             'laps_default', 'lap_type_id', 'transit_after',
                             'start_mode'} <= stage_cols)
            rs_cols = {r['name'] for r in conn.execute('PRAGMA table_info(race_stages)')}
            self.assertTrue({'race_id', 'heat_stage_id', 'status', 'start_time',
                             'finish_time', 'transit_in_time', 'transit_out_time'} <= rs_cols)
            idx = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn('idx_heat_stages_heat', idx)
            self.assertIn('idx_race_stages_race', idx)
            self.assertIn('idx_category_stage_laps_stage', idx)
        finally:
            conn.close()

    def test_old_db_gets_columns_and_tables(self):
        path = self._path('tri-old.db')
        conn = sqlite3.connect(path)
        try:
            conn.executescript(OLD_SCHEMA)
            conn.commit()
        finally:
            conn.close()
        chrono_db.init_db(path)
        # повторный init не падает на уже добавленных колонках
        chrono_db.init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            heat_cols = {r['name'] for r in conn.execute('PRAGMA table_info(heats)')}
            self.assertTrue({'kind', 'transit_mode', 'auto_next_start', 'start_dir'} <= heat_cols)
            comp_cols = {r['name'] for r in conn.execute('PRAGMA table_info(competitions)')}
            self.assertTrue({'kind', 'transit_mode', 'auto_next_start'} <= comp_cols)
            laps_cols = {r['name'] for r in conn.execute('PRAGMA table_info(laps)')}
            self.assertIn('stage_id', laps_cols)
            lap_type_cols = {r['name'] for r in conn.execute('PRAGMA table_info(lap_types)')}
            self.assertIn('sports', lap_type_cols)
            comp_stage_cols = {r['name'] for r in conn.execute('PRAGMA table_info(comp_stages)')}
            self.assertIn('lap_type_id', comp_stage_cols)
            tables = {r['name'] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in ('comp_stages', 'comp_category_stage_laps',
                          'heat_stages', 'category_stage_laps', 'race_stages'):
                self.assertIn(table, tables)
            comp = conn.execute(
                'SELECT kind, transit_mode, auto_next_start FROM competitions WHERE id = 1'
            ).fetchone()
            self.assertEqual((comp['kind'], comp['transit_mode'], comp['auto_next_start']),
                             ('single', 'skip', 0))
            heat = conn.execute(
                'SELECT kind, transit_mode, auto_next_start FROM heats WHERE id = 1').fetchone()
            self.assertEqual((heat['kind'], heat['transit_mode'], heat['auto_next_start']),
                             ('single', 'skip', 0))
            lap = conn.execute('SELECT stage_id FROM laps WHERE id = 1').fetchone()
            self.assertIsNotNone(lap)
            self.assertIsNone(lap['stage_id'])
        finally:
            conn.close()


class TriathlonHelpersTest(ChronoTestCase):
    def _tri_heat(self):
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute("UPDATE heats SET kind = 'triathlon' WHERE id = ?", (hid,))
        return hid

    def test_effective_stage_laps_fallback_and_override(self):
        cat_a = self.add_category('А', 9)
        cat_b = self.add_category('Б', 9)
        hid = self._tri_heat()
        with self.conn:
            s1 = self.conn.execute(
                'INSERT INTO heat_stages (heat_id, ord, sport, laps_default) VALUES (?, 1, ?, ?)',
                (hid, 'run', 3)).lastrowid
            s2 = self.conn.execute(
                'INSERT INTO heat_stages (heat_id, ord, sport, laps_default) VALUES (?, 2, ?, ?)',
                (hid, 'bike', 2)).lastrowid
            self.conn.execute(
                'INSERT INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, ?)', (cat_a, s1, 5))
        stage1 = self.conn.execute(
            'SELECT * FROM heat_stages WHERE id = ?', (s1,)).fetchone()
        stage2 = self.conn.execute(
            'SELECT * FROM heat_stages WHERE id = ?', (s2,)).fetchone()
        # своё значение категории
        self.assertEqual(triathlon.effective_stage_laps(self.conn, cat_a, stage1), 5)
        # нет переопределения — laps_default этапа, а не categories.laps_total
        self.assertEqual(triathlon.effective_stage_laps(self.conn, cat_a, stage2), 2)
        self.assertEqual(triathlon.effective_stage_laps(self.conn, cat_b, stage1), 3)
        self.assertEqual(triathlon.effective_stage_laps(self.conn, None, stage1), 3)
        # по id этапа
        self.assertEqual(triathlon.effective_stage_laps(self.conn, cat_a, s1), 5)
        self.assertEqual(triathlon.total_effective_laps(self.conn, hid, cat_a), 7)
        self.assertEqual(triathlon.total_effective_laps(self.conn, hid, cat_b), 5)
        self.assertEqual(triathlon.race_laps_total(self.conn, hid, cat_a), 7)

    def test_single_race_laps_uses_category_total(self):
        cat = self.add_category('Обычная', 4)
        hid = self.add_heat(1, 'mass')
        self.assertEqual(triathlon.race_laps_total(self.conn, hid, cat), 4)
        self.assertEqual(triathlon.apply_race_laps_for_heat(self.conn, hid), 0)

    def test_validate_stage_count_and_order(self):
        self.assertEqual(triathlon.validate_stages([_stage(1), _stage(2)]), [])
        self.assertEqual(triathlon.validate_stages(
            [_stage(i) for i in range(1, 6)]), [])
        self.assertTrue(triathlon.validate_stages([_stage(1)]))
        self.assertTrue(triathlon.validate_stages([_stage(i) for i in range(1, 7)]))
        # ord должны идти 1..N без пропусков
        self.assertTrue(triathlon.validate_stages([_stage(1), _stage(3)]))
        # порядок в списке не важен: этапы сортируются по ord
        self.assertEqual(triathlon.validate_stages([_stage(2), _stage(1)]), [])
        self.assertTrue(triathlon.validate_stages([_stage(1), _stage(1)]))

    def test_validate_stage_fields(self):
        # неизвестный вид
        self.assertTrue(triathlon.validate_stages([_stage(1, sport='fly'), _stage(2)]))
        # «другое» требует название
        self.assertTrue(triathlon.validate_stages(
            [_stage(1, sport='other'), _stage(2)]))
        self.assertEqual(triathlon.validate_stages(
            [_stage(1, sport='other', label='Скалолазание'), _stage(2)]), [])
        # круги этапа >= 1
        self.assertTrue(triathlon.validate_stages([_stage(1, laps_default=0), _stage(2)]))
        # формат старта этапа
        self.assertTrue(triathlon.validate_stages([_stage(1, start_mode='wave'), _stage(2)]))
        # mass допустим только для этапа 1; этапы 2+ всегда индивидуальные
        self.assertEqual(triathlon.validate_stages(
            [_stage(1, start_mode='mass'), _stage(2)]), [])
        self.assertTrue(triathlon.validate_stages(
            [_stage(1), _stage(2, start_mode='mass')]))
        # normalize поднимает TriathlonError
        with self.assertRaises(triathlon.TriathlonError):
            triathlon.normalize_stages([_stage(1)])
        normalized = triathlon.normalize_stages([
            _stage(2, sport='bike', transit_after=0),
            _stage(1, sport='other', label=' Скалолазание ', length_km='1.5'),
        ])
        self.assertEqual([s['ord'] for s in normalized], [1, 2])
        self.assertEqual(normalized[0]['label'], 'Скалолазание')
        self.assertEqual(normalized[0]['length_km'], '1.5')
        self.assertEqual(normalized[1]['start_mode'], 'individual')
        self.assertEqual(normalized[1]['transit_after'], 0)

    def test_matrix_normalization(self):
        matrix = triathlon.normalize_matrix({'1': {'5': '3', '6': ''}, '2': {'5': 2}})
        self.assertEqual(matrix, {1: {5: 3}, 2: {5: 2}})
        with self.assertRaises(triathlon.TriathlonError):
            triathlon.normalize_matrix({'1': {'5': '0'}})


class TriathlonCreateTest(ChronoTestCase):
    def _setup_data(self):
        self.login_admin()
        cat_a = self.add_category('Категория А', 9, 1)
        cat_b = self.add_category('Категория Б', 9, 2)
        p1 = self.add_participant(1, 'Первый Участник', cat_a)
        p2 = self.add_participant(2, 'Второй Участник', cat_b)
        return cat_a, cat_b, p1, p2

    def _ensure_lap(self, sport, label='', length=''):
        """Круг для этапа: имя/длина из этапа, вид — спорт этапа."""
        name = (label or triathlon.SPORT_LABELS.get(sport, sport)).strip()
        length = (length or '').strip() or None
        row = self.conn.execute(
            'SELECT id FROM lap_types WHERE competition_id = ? AND name = ?',
            (self.comp['id'], name)).fetchone()
        if row:
            return row['id']
        with self.conn:
            return self.conn.execute(
                'INSERT INTO lap_types (competition_id, name, length_km, sports, sort_order) '
                'VALUES (?, ?, ?, ?, 0)', (self.comp['id'], name, length, sport)).lastrowid

    def _save_template(self, stages, matrix=None, transit_mode='record',
                       auto_next_start='1', kind='triathlon'):
        self.client.post('/competition/triathlon', data={
            'kind': kind, 'transit_mode': transit_mode,
            'auto_next_start': auto_next_start})
        data = {'stage_count': str(len(stages or []))}
        for i, s in enumerate(stages or [], 1):
            lap_id = s.get('lap_type_id') or self._ensure_lap(
                s.get('sport', 'run'), s.get('label', ''), s.get('length_km', ''))
            data['stage%d_lap_type_id' % i] = str(lap_id)
            data['stage%d_sport' % i] = s.get('sport', 'run')
            data['stage%d_laps_default' % i] = str(s.get('laps_default', 1))
            if s.get('transit_after', 1):
                data['stage%d_transit_after' % i] = '1'
        for ord_key, row in (matrix or {}).items():
            for cat_id, laps in row.items():
                data['matrix_%s_%s' % (ord_key, cat_id)] = str(laps)
        return self.client.post('/competitions/%s/stages' % self.comp['id'], data=data)

    def _create(self, kind, stages=None, matrix=None, start_now='0'):
        if kind == 'triathlon':
            self._save_template(stages, matrix)
        data = {
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(self.pid1), str(self.pid2)],
            'name': 'Тест',
            'min_lap_time': '0',
            'start_now': start_now,
        }
        return self.client.post('/races/create_heat', data=data)

    def setUp(self):
        super().setUp()
        self.cat_a, self.cat_b, self.pid1, self.pid2 = self._setup_data()

    def test_single_heat_unchanged(self):
        resp = self._create('single')
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['kind'], 'single')
        self.assertEqual(heat['transit_mode'], 'skip')
        self.assertEqual(heat['auto_next_start'], 0)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?', (heat['id'],)).fetchone()[0], 0)
        self.client.post('/heats/%s/start' % heat['id'])
        race = self.race_row(self.pid1)
        self.assertEqual((race['laps_total'], race['planned_laps']), (9, 9))

    def test_triathlon_heat_saved_with_stages_and_matrix(self):
        stages = [
            _stage(1, sport='swim', laps_default=2, transit_after=1),
            _stage(2, sport='bike', laps_default=3),
        ]
        matrix = {'1': {str(self.cat_a): '5'}}
        resp = self._create('triathlon', stages, matrix)
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['kind'], 'triathlon')
        self.assertEqual(heat['transit_mode'], 'record')
        self.assertEqual(heat['auto_next_start'], 1)
        rows = self.conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord', (heat['id'],)).fetchall()
        self.assertEqual([r['ord'] for r in rows], [1, 2])
        self.assertEqual([r['sport'] for r in rows], ['swim', 'bike'])
        # формат mass: этап 1 — общий старт, этап 2 — всегда индивидуально
        self.assertEqual(rows[0]['start_mode'], 'mass')
        self.assertEqual(rows[1]['start_mode'], 'individual')
        self.assertEqual(rows[0]['transit_after'], 1)
        self.assertEqual(rows[1]['transit_after'], 1)
        override = self.conn.execute(
            'SELECT laps FROM category_stage_laps WHERE category_id = ? AND heat_stage_id = ?',
            (self.cat_a, rows[0]['id'])).fetchone()
        self.assertEqual(override['laps'], 5)
        self.assertIsNone(self.conn.execute(
            'SELECT laps FROM category_stage_laps WHERE category_id = ? AND heat_stage_id = ?',
            (self.cat_b, rows[0]['id'])).fetchone())

    def test_triathlon_race_laps_total_is_sum_of_stages(self):
        stages = [
            _stage(1, sport='run', laps_default=3),
            _stage(2, sport='bike', laps_default=2),
        ]
        # у категории А 5 кругов на первом этапе, у Б — по умолчанию
        matrix = {'1': {str(self.cat_a): '5'}}
        self._create('triathlon', stages, matrix)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        resp = self.client.post('/heats/%s/start' % heat['id'])
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.heat(heat['id'])['status'], 'running')
        race_a = self.race_row(self.pid1)
        race_b = self.race_row(self.pid2)
        self.assertEqual((race_a['laps_total'], race_a['planned_laps']), (7, 7))
        self.assertEqual((race_b['laps_total'], race_b['planned_laps']), (5, 5))

    def test_invalid_triathlon_stage_count_rejected(self):
        # Шаблон соревнования принимает только 2–5 этапов.
        resp = self._save_template([_stage(1, sport='run')])
        self.assertEqual(resp.status_code, 302)
        resp = self._save_template([_stage(i) for i in range(1, 7)])
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM comp_stages').fetchone()[0], 0)
        # без шаблона триатлонный старт не создаётся
        self._create('triathlon', [])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heats').fetchone()[0], 0)

    def test_create_and_start_now_uses_sum_of_stages(self):
        stages = [_stage(1, sport='run', laps_default=4),
                  _stage(2, sport='bike', laps_default=1)]
        matrix = {'2': {str(self.cat_b): '3'}}
        self._create('triathlon', stages, matrix, start_now='1')
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['status'], 'running')
        race_a = self.race_row(self.pid1)
        race_b = self.race_row(self.pid2)
        self.assertEqual((race_a['laps_total'], race_a['planned_laps']), (5, 5))
        self.assertEqual((race_b['laps_total'], race_b['planned_laps']), (7, 7))

    def test_any_race_insert_gets_sum_of_stages(self):
        # Путь судейского табло (manual.py) не меняем: страховка на схеме.
        stages = [_stage(1, sport='run', laps_default=3),
                  _stage(2, sport='bike', laps_default=2)]
        matrix = {'1': {str(self.cat_a): '5'}}
        self._create('triathlon', stages, matrix)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        with self.conn:
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
                'planned_laps, start_time, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (self.pid1, self.comp['id'], heat['id'], 9, 9,
                 '2026-12-14T10:00:00', 'running'))
        race = self.race_row(self.pid1)
        self.assertEqual((race['laps_total'], race['planned_laps']), (7, 7))

    def test_heat_split_copies_triathlon_stages(self):
        stages = [_stage(1, sport='run', laps_default=2),
                  _stage(2, sport='bike', laps_default=1)]
        self._create('triathlon', stages)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        resp = self.client.post('/races/split_heat', data={
            'heat_id': str(heat['id']),
            'participant_ids': [str(self.pid2)],
            'name': 'Второй заезд',
        })
        self.assertEqual(resp.status_code, 302)
        new_heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertNotEqual(new_heat['id'], heat['id'])
        self.assertEqual(new_heat['kind'], 'triathlon')
        copied = self.conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord',
            (new_heat['id'],)).fetchall()
        self.assertEqual([(r['ord'], r['sport'], r['laps_default']) for r in copied],
                         [(1, 'run', 2), (2, 'bike', 1)])
