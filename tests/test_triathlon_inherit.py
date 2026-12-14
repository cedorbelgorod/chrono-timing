# -*- coding: utf-8 -*-
"""Наследование триатлона: дистанция категории → старт, backfill, single."""
from tests.support import ChronoTestCase

from chrono import db as chrono_db
from chrono import triathlon


class TriathlonInheritTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cat_a = self.add_category('Категория А', 9, 1)
        self.cat_b = self.add_category('Категория Б', 9, 2)
        self.pid_a = self.add_participant(1, 'Первый Участник', self.cat_a)
        self.pid_b = self.add_participant(2, 'Второй Участник', self.cat_b)

    # ---------- помощники ----------
    def _create_distance(self, name, stages, cat_ids):
        with self.conn:
            self.conn.execute("UPDATE competitions SET kind = 'triathlon' WHERE id = ?",
                              (self.comp['id'],))
            did = self.conn.execute(
                'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, 0)',
                (self.comp['id'], name)).lastrowid
            for ord_, sport, laps, transit_after in stages:
                self.conn.execute(
                    'INSERT INTO distance_stages (distance_id, ord, sport, laps, transit_after) '
                    'VALUES (?, ?, ?, ?, ?)', (did, ord_, sport, laps, transit_after))
            for cat_id in cat_ids:
                self.conn.execute('UPDATE categories SET distance_id = ? WHERE id = ?',
                                  (did, cat_id))
        return did

    def _create_heat(self, **extra):
        data = {
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(self.pid_a), str(self.pid_b)],
            'name': 'Тест',
            'min_lap_time': '0',
            'start_now': '0',
        }
        data.update(extra)
        return self.client.post('/races/create_heat', data=data)

    def _last_heat(self):
        return self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()

    def _race_stages(self, rid):
        return self.conn.execute(
            'SELECT rs.*, ds.ord, ds.sport, ds.laps, ds.distance_id FROM race_stages rs '
            'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE rs.race_id = ? ORDER BY ds.ord', (rid,)).fetchall()

    # ---------- дистанция → старт ----------
    def test_heat_uses_distance_stages_of_participant_category(self):
        self._create_distance('Женщины', [
            (1, 'swim', 2, 1), (2, 'bike', 3, 1), (3, 'other', 1, 0),
        ], [self.cat_a])
        self._create_distance('Мужчины', [
            (1, 'run', 4, 1), (2, 'bike', 1, 0),
        ], [self.cat_b])
        resp = self._create_heat()
        self.assertEqual(resp.status_code, 302)
        heat = self._last_heat()
        self.assertEqual(heat['kind'], 'triathlon')
        # этапы больше не копируются в heat_stages
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?',
            (heat['id'],)).fetchone()[0], 0)
        resp = self.client.post('/heats/%s/start' % heat['id'])
        self.assertEqual(resp.status_code, 302)
        race_a = self.race_row(self.pid_a)
        race_b = self.race_row(self.pid_b)
        rows_a = self._race_stages(race_a['id'])
        rows_b = self._race_stages(race_b['id'])
        self.assertEqual([r['ord'] for r in rows_a], [1, 2, 3])
        self.assertEqual([r['ord'] for r in rows_b], [1, 2])
        self.assertEqual([r['sport'] for r in rows_a], ['swim', 'bike', 'other'])
        self.assertEqual([r['sport'] for r in rows_b], ['run', 'bike'])
        self.assertEqual([r['laps'] for r in rows_a], [2, 3, 1])
        self.assertEqual((race_a['laps_total'], race_a['planned_laps']), (6, 6))
        self.assertEqual((race_b['laps_total'], race_b['planned_laps']), (5, 5))
        self.assertEqual(rows_a[0]['status'], 'running')
        self.assertEqual(rows_a[1]['status'], 'pending')
        self.assertEqual([r['distance_id'] for r in rows_a],
                         [rows_a[0]['distance_id']] * 3)

    def test_heat_create_ignores_per_start_kind_and_stages_json(self):
        # single-соревнование: любые старые поля формы не делают старт триатлоном
        resp = self._create_heat(kind='triathlon',
                                 stages_json='[{"ord":1,"sport":"run"}]',
                                 stage_laps_json='{}',
                                 transit_mode='record',
                                 auto_next_start='1')
        self.assertEqual(resp.status_code, 302)
        heat = self._last_heat()
        self.assertEqual((heat['kind'], heat['transit_mode'], heat['auto_next_start']),
                         ('single', 'skip', 0))
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?',
            (heat['id'],)).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            'SELECT kind FROM competitions WHERE id = ?',
            (self.comp['id'],)).fetchone()['kind'], 'single')

    def test_triathlon_heat_without_distances_rejected(self):
        with self.conn:
            self.conn.execute(
                "UPDATE competitions SET kind = 'triathlon' WHERE id = ?",
                (self.comp['id'],))
        self._create_heat()
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heats').fetchone()[0], 0)

    def test_split_heat_does_not_create_legacy_heat_stages(self):
        self._create_distance('Дистанция', [
            (1, 'run', 2, 1), (2, 'bike', 1, 0),
        ], [self.cat_a, self.cat_b])
        self._create_heat()
        heat = self._last_heat()
        resp = self.client.post('/races/split_heat', data={
            'heat_id': str(heat['id']),
            'participant_ids': [str(self.pid_b)],
            'name': 'Второй заезд',
        })
        self.assertEqual(resp.status_code, 302)
        new_heat = self._last_heat()
        self.assertNotEqual(new_heat['id'], heat['id'])
        self.assertEqual(new_heat['kind'], 'triathlon')
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?',
            (new_heat['id'],)).fetchone()[0], 0)

    # ---------- backfill ----------
    def test_backfill_distances_and_links_from_legacy_template(self):
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET kind = 'triathlon', transit_mode = 'record', "
                'auto_next_start = 1 WHERE id = ?', (hid,))
            s1 = self.conn.execute(
                'INSERT INTO heat_stages (heat_id, ord, sport, label, length_km, '
                'laps_default, transit_after, start_mode) '
                "VALUES (?, 1, 'swim', NULL, '0.75', 2, 1, 'mass')", (hid,)).lastrowid
            s2 = self.conn.execute(
                'INSERT INTO heat_stages (heat_id, ord, sport, label, length_km, '
                'laps_default, transit_after, start_mode) '
                "VALUES (?, 2, 'bike', NULL, '20', 3, 0, 'individual')", (hid,)).lastrowid
            self.conn.execute(
                'INSERT INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, 5)', (self.cat_a, s1))
            self.conn.execute(
                'INSERT INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, 4)', (self.cat_b, s2))
            race_id = self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                "planned_laps, start_time, status) VALUES (?, ?, ?, 5, 5, "
                "'2026-12-14T10:00:00', 'running')",
                (self.pid_a, self.comp['id'], hid)).lastrowid
            self.conn.execute(
                "INSERT INTO race_stages (race_id, heat_stage_id, status, start_time) "
                "VALUES (?, ?, 'running', '2026-12-14T10:00:00')", (race_id, s1))
            self.conn.execute(
                "INSERT INTO race_stages (race_id, heat_stage_id, status) VALUES (?, ?, 'pending')",
                (race_id, s2))
            self.conn.execute(
                "INSERT INTO laps (race_id, lap_number, lap_time, stage_id) "
                "VALUES (?, 1, '2026-12-14T10:05:00', ?)", (race_id, s1))

        chrono_db.init_db(self.comp['path'])
        chrono_db.init_db(self.comp['path'])  # повторный init идемпотентен

        comp = self.conn.execute(
            'SELECT * FROM competitions WHERE id = ?', (self.comp['id'],)).fetchone()
        self.assertEqual((comp['kind'], comp['transit_mode'], comp['auto_next_start']),
                         ('triathlon', 'record', 1))
        distances = self.conn.execute(
            'SELECT * FROM distances WHERE competition_id = ?',
            (self.comp['id'],)).fetchall()
        self.assertEqual([d['name'] for d in distances], ['Дистанция 1'])
        distance_id = distances[0]['id']
        stages = self.conn.execute(
            'SELECT * FROM distance_stages WHERE distance_id = ? ORDER BY ord',
            (distance_id,)).fetchall()
        self.assertEqual([(s['ord'], s['sport'], s['laps'], s['transit_after'])
                          for s in stages],
                         [(1, 'swim', 2, 1), (2, 'bike', 3, 0)])
        cats = self.conn.execute(
            'SELECT id, distance_id FROM categories WHERE id IN (?, ?)',
            (self.cat_a, self.cat_b)).fetchall()
        self.assertTrue(all(c['distance_id'] == distance_id for c in cats))
        # legacy-этапы заезда связаны с этапами дистанции
        rs = self.conn.execute(
            'SELECT rs.distance_stage_id, ds.ord FROM race_stages rs '
            'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE rs.race_id = ? ORDER BY ds.ord', (race_id,)).fetchall()
        self.assertEqual([r['ord'] for r in rs], [1, 2])
        lap = self.conn.execute(
            'SELECT distance_stage_id FROM laps WHERE race_id = ?', (race_id,)).fetchone()
        self.assertEqual(lap['distance_stage_id'], stages[0]['id'])
        # legacy-таблицы не тронуты
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?', (hid,)).fetchone()[0], 2)

    # ---------- UI ----------
    def test_competition_settings_and_distances_page(self):
        self._create_distance('Женщины', [
            (1, 'swim', 2, 1), (2, 'bike', 3, 0),
        ], [self.cat_a])
        html = self.client.get('/competitions').get_data(as_text=True)
        # Настройки: вид, транзит, авто-старт и ссылка на «Дистанции»; конструктора нет.
        self.assertIn('name="transit_mode"', html)
        self.assertIn('name="auto_next_start"', html)
        self.assertIn('/competitions/%s/distances' % self.comp['id'], html)
        self.assertIn('Дистанции →', html)
        self.assertNotIn('comp-stage-count', html)
        self.assertNotIn('matrix_1_', html)
        dist_html = self.client.get(
            '/competitions/%s/distances' % self.comp['id']).get_data(as_text=True)
        self.assertIn('name="stage_count"', dist_html)
        self.assertIn('name="stage1_laps"', dist_html)
        self.assertNotIn('matrix_1_', dist_html)

    def test_single_competition_stays_single(self):
        self._create_heat()
        heat = self._last_heat()
        self.assertEqual((heat['kind'], heat['transit_mode'], heat['auto_next_start']),
                         ('single', 'skip', 0))
