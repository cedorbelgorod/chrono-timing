# -*- coding: utf-8 -*-
"""Наследование триатлона: шаблон на соревновании → копия в старт, backfill, single."""
from tests.support import ChronoTestCase

from chrono import db as chrono_db
from chrono import triathlon


def _stage(ord_, sport='run', **kw):
    data = {
        'ord': ord_, 'sport': sport, 'label': '', 'length_km': '',
        'laps_default': 1, 'transit_after': 1,
    }
    data.update(kw)
    return data


class TriathlonInheritTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cat_a = self.add_category('Категория А', 9, 1)
        self.cat_b = self.add_category('Категория Б', 9, 2)
        self.pid_a = self.add_participant(1, 'Первый Участник', self.cat_a)
        self.pid_b = self.add_participant(2, 'Второй Участник', self.cat_b)

    # ---------- помощники ----------
    def _ensure_lap(self, sport, label='', length=''):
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

    def _save_template(self, stages, matrix=None, kind='triathlon',
                       transit_mode='record', auto_next_start='1'):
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

    # ---------- шаблон → старт ----------
    def test_template_copied_to_heat(self):
        stages = [
            _stage(1, sport='swim', label='', length_km='0.75', laps_default=2,
                   transit_after=1),
            _stage(2, sport='bike', length_km='20', laps_default=3, transit_after=1),
            _stage(3, sport='other', label='Скалолазание', laps_default=1,
                   transit_after=0),
        ]
        matrix = {'1': {str(self.cat_a): '5'}, '2': {str(self.cat_b): '4'}}
        resp = self._save_template(stages, matrix)
        self.assertEqual(resp.status_code, 302)
        comp = self.conn.execute(
            'SELECT * FROM competitions WHERE id = ?', (self.comp['id'],)).fetchone()
        self.assertEqual((comp['kind'], comp['transit_mode'], comp['auto_next_start']),
                         ('triathlon', 'record', 1))

        self._create_heat()
        heat = self._last_heat()
        self.assertEqual(heat['kind'], 'triathlon')
        self.assertEqual(heat['transit_mode'], 'record')
        self.assertEqual(heat['auto_next_start'], 1)

        rows = self.conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord',
            (heat['id'],)).fetchall()
        self.assertEqual([r['ord'] for r in rows], [1, 2, 3])
        self.assertEqual([r['sport'] for r in rows], ['swim', 'bike', 'other'])
        self.assertEqual(rows[2]['label'], 'Скалолазание')
        self.assertEqual(rows[0]['length_km'], '0.75')
        comp_stages = self.conn.execute(
            'SELECT * FROM comp_stages WHERE competition_id = ? ORDER BY ord',
            (self.comp['id'],)).fetchall()
        self.assertEqual([r['lap_type_id'] for r in rows],
                         [r['lap_type_id'] for r in comp_stages])
        self.assertTrue(all(r['lap_type_id'] for r in rows))
        self.assertEqual([r['laps_default'] for r in rows], [2, 3, 1])
        self.assertEqual([r['transit_after'] for r in rows], [1, 1, 0])
        # формат mass: этап 1 массовый, этапы 2+ всегда индивидуальные
        self.assertEqual([r['start_mode'] for r in rows],
                         ['mass', 'individual', 'individual'])

        # матрица скопирована на heat_stage_id
        laps_a = self.conn.execute(
            'SELECT laps FROM category_stage_laps WHERE category_id = ? AND heat_stage_id = ?',
            (self.cat_a, rows[0]['id'])).fetchone()
        laps_b = self.conn.execute(
            'SELECT laps FROM category_stage_laps WHERE category_id = ? AND heat_stage_id = ?',
            (self.cat_b, rows[1]['id'])).fetchone()
        self.assertEqual(laps_a['laps'], 5)
        self.assertEqual(laps_b['laps'], 4)
        # у категории Б на этапе 1 переопределения нет
        self.assertIsNone(self.conn.execute(
            'SELECT laps FROM category_stage_laps WHERE category_id = ? AND heat_stage_id = ?',
            (self.cat_b, rows[0]['id'])).fetchone())

        # шаблон соревнования остался на месте и не зависит от копии
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM comp_stages WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0], 3)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM comp_category_stage_laps csl '
            'JOIN comp_stages cs ON cs.id = csl.comp_stage_id '
            'WHERE cs.competition_id = ?', (self.comp['id'],)).fetchone()[0], 2)

    def test_itt_format_makes_stage_one_individual(self):
        self.set_format('itt')
        self._save_template([
            _stage(1, sport='run', laps_default=1),
            _stage(2, sport='bike', laps_default=2),
        ])
        self._create_heat()
        heat = self._last_heat()
        self.assertEqual(heat['format'], 'itt')
        rows = self.conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord',
            (heat['id'],)).fetchall()
        self.assertEqual([r['start_mode'] for r in rows], ['individual', 'individual'])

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

    def test_triathlon_heat_without_template_rejected(self):
        with self.conn:
            self.conn.execute(
                "UPDATE competitions SET kind = 'triathlon' WHERE id = ?",
                (self.comp['id'],))
        self._create_heat()
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heats').fetchone()[0], 0)

    # ---------- backfill ----------
    def test_backfill_existing_competition_from_first_triathlon_heat(self):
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

        chrono_db.init_db(self.comp['path'])
        chrono_db.init_db(self.comp['path'])  # повторный init идемпотентен

        comp = self.conn.execute(
            'SELECT * FROM competitions WHERE id = ?', (self.comp['id'],)).fetchone()
        self.assertEqual((comp['kind'], comp['transit_mode'], comp['auto_next_start']),
                         ('triathlon', 'record', 1))
        stages = self.conn.execute(
            'SELECT * FROM comp_stages WHERE competition_id = ? ORDER BY ord',
            (self.comp['id'],)).fetchall()
        self.assertEqual([(r['ord'], r['sport'], r['laps_default'], r['transit_after'])
                          for r in stages],
                         [(1, 'swim', 2, 1), (2, 'bike', 3, 0)])
        laps = self.conn.execute(
            'SELECT csl.category_id, cs.ord, csl.laps FROM comp_category_stage_laps csl '
            'JOIN comp_stages cs ON cs.id = csl.comp_stage_id '
            'WHERE cs.competition_id = ? ORDER BY cs.ord',
            (self.comp['id'],)).fetchall()
        self.assertEqual([(r['category_id'], r['ord'], r['laps']) for r in laps],
                         [(self.cat_a, 1, 5), (self.cat_b, 2, 4)])
        # существующий старт не изменён
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?', (hid,)).fetchone()[0], 2)

    # ---------- UI ----------
    def test_competition_settings_page_shows_template(self):
        self._save_template([
            _stage(1, sport='swim', label='', length_km='0.75', laps_default=2),
            _stage(2, sport='bike', label='', length_km='20', laps_default=3),
        ], {'1': {str(self.cat_a): '5'}})
        html = self.client.get('/competitions').get_data(as_text=True)
        # Настройки: вид, транзит, авто-старт и ссылка на «Этапы»; конструктора нет.
        self.assertIn('name="transit_mode"', html)
        self.assertIn('name="auto_next_start"', html)
        self.assertIn('/competitions/%s/stages' % self.comp['id'], html)
        self.assertNotIn('comp-stage-count', html)
        self.assertNotIn('matrix_1_%d' % self.cat_a, html)
        # Конструктор и матрица — на отдельной странице «Этапы».
        stages_html = self.client.get(
            '/competitions/%s/stages' % self.comp['id']).get_data(as_text=True)
        self.assertIn('name="stage_count"', stages_html)
        self.assertIn('matrix_1_%d' % self.cat_a, stages_html)

    def test_single_competition_stays_single(self):
        self._save_template([], kind='single', transit_mode='skip', auto_next_start='0')
        self._create_heat()
        heat = self._last_heat()
        self.assertEqual((heat['kind'], heat['transit_mode'], heat['auto_next_start']),
                         ('single', 'skip', 0))
