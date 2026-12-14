# -*- coding: utf-8 -*-
"""Ф6: страница «Этапы» — круги мульти-видовые, конструктор этапов и матрица."""
from tests.support import ChronoTestCase


class StagesPageTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cat_a = self.add_category('Категория А', 9, 1)
        self.cat_b = self.add_category('Категория Б', 9, 2)
        self.cid = self.comp['id']

    # ---------- помощники ----------
    def _add_lap(self, name, length='', sports=()):
        data = {'action': 'add', 'name': name, 'length_km': length}
        if sports:
            data['sports'] = list(sports)
        resp = self.client.post('/competitions/%s/laps' % self.cid, data=data)
        self.assertEqual(resp.status_code, 302)
        return self.conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? AND name = ?',
            (self.cid, name)).fetchone()

    def _set_tri_kind(self):
        self.client.post('/competition/triathlon', data={
            'kind': 'triathlon', 'transit_mode': 'record', 'auto_next_start': '1'})

    def _save_stages(self, stages, matrix=None):
        data = {'stage_count': str(len(stages))}
        for i, s in enumerate(stages, 1):
            data['stage%d_lap_type_id' % i] = str(s['lap_type_id'])
            data['stage%d_sport' % i] = s['sport']
            data['stage%d_laps_default' % i] = str(s.get('laps_default', 1))
            if s.get('transit_after', 1):
                data['stage%d_transit_after' % i] = '1'
        for ord_key, row in (matrix or {}).items():
            for cat_id, laps in row.items():
                data['matrix_%s_%s' % (ord_key, cat_id)] = str(laps)
        return self.client.post('/competitions/%s/stages' % self.cid, data=data)

    # ---------- круг: виды спорта ----------
    def test_lap_stores_multiple_sports_and_length(self):
        lap = self._add_lap('Большой круг', '2.5', ('run', 'bike'))
        self.assertEqual(lap['sports'], 'run,bike')
        self.assertEqual(lap['length_km'], '2.5')
        html = self.client.get('/competitions/%s/laps' % self.cid).get_data(as_text=True)
        self.assertIn('Круги — справочник: вид(ы) спорта + длина км', html)
        self.assertIn('name="sports"', html)
        # автосохранение строки не теряет выбранные виды
        self.client.post('/competitions/%s/laps/row' % self.cid, data={
            'lap_id': str(lap['id']), 'name': 'Большой круг', 'length_km': '3',
            'sports': ['run', 'swim']})
        row = self.conn.execute(
            'SELECT * FROM lap_types WHERE id = ?', (lap['id'],)).fetchone()
        self.assertEqual(row['sports'], 'run,swim')
        self.assertEqual(row['length_km'], '3')

    # ---------- навигация ----------
    def test_stages_page_available_after_laps_in_nav(self):
        html = self.client.get('/competitions/%s/laps' % self.cid).get_data(as_text=True)
        laps_url = '/competitions/%s/laps' % self.cid
        stages_url = '/competitions/%s/stages' % self.cid
        self.assertIn('href="%s"' % laps_url, html)
        self.assertIn('href="%s"' % stages_url, html)
        self.assertLess(html.index('href="%s"' % laps_url),
                        html.index('href="%s"' % stages_url))
        resp = self.client.get(stages_url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Этапы', resp.get_data(as_text=True))

    # ---------- конструктор этапов ----------
    def test_create_stages_through_lap_and_sport(self):
        self._set_tri_kind()
        swim = self._add_lap('Плавание 750', '0.75', ('swim',))
        bike = self._add_lap('Велосипед 20', '20', ('bike', 'run'))
        # Показываем страницу с кругами в выборе
        html = self.client.get('/competitions/%s/stages' % self.cid).get_data(as_text=True)
        self.assertIn('Плавание 750', html)
        self.assertIn('Велосипед 20', html)

        resp = self._save_stages([
            {'lap_type_id': swim['id'], 'sport': 'swim', 'laps_default': 1,
             'transit_after': 1},
            {'lap_type_id': bike['id'], 'sport': 'bike', 'laps_default': 2,
             'transit_after': 0},
        ], matrix={'1': {str(self.cat_a): '3'}})
        self.assertEqual(resp.status_code, 302)
        rows = self.conn.execute(
            'SELECT * FROM comp_stages WHERE competition_id = ? ORDER BY ord',
            (self.cid,)).fetchall()
        self.assertEqual([r['ord'] for r in rows], [1, 2])
        self.assertEqual([r['lap_type_id'] for r in rows], [swim['id'], bike['id']])
        self.assertEqual([r['sport'] for r in rows], ['swim', 'bike'])
        # длина и название этапа — из круга
        self.assertEqual([r['length_km'] for r in rows], ['0.75', '20'])
        self.assertEqual([r['label'] for r in rows], ['Плавание 750', 'Велосипед 20'])
        self.assertEqual([r['laps_default'] for r in rows], [1, 2])
        matrix = self.conn.execute(
            'SELECT csl.category_id, cs.ord, csl.laps FROM comp_category_stage_laps csl '
            'JOIN comp_stages cs ON cs.id = csl.comp_stage_id '
            'WHERE cs.competition_id = ? ORDER BY cs.ord', (self.cid,)).fetchall()
        self.assertEqual([(r['category_id'], r['ord'], r['laps']) for r in matrix],
                         [(self.cat_a, 1, 3)])
        # сохранённый шаблон виден на странице
        html = self.client.get('/competitions/%s/stages' % self.cid).get_data(as_text=True)
        self.assertIn('matrix_1_%d' % self.cat_a, html)
        self.assertIn('value="3"', html)

    def test_sport_limited_by_lap_sports(self):
        self._set_tri_kind()
        lap = self._add_lap('Бег-вело', '5', ('run', 'bike'))
        # вид swim не входит в sports круга
        resp = self._save_stages([
            {'lap_type_id': lap['id'], 'sport': 'swim'},
            {'lap_type_id': lap['id'], 'sport': 'run'},
        ])
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM comp_stages').fetchone()[0], 0)
        # допустимый вид сохраняется
        resp = self._save_stages([
            {'lap_type_id': lap['id'], 'sport': 'run'},
            {'lap_type_id': lap['id'], 'sport': 'bike'},
        ])
        self.assertEqual(resp.status_code, 302)
        rows = self.conn.execute(
            'SELECT sport FROM comp_stages ORDER BY ord').fetchall()
        self.assertEqual([r['sport'] for r in rows], ['run', 'bike'])

    def test_empty_lap_sports_allows_any_sport(self):
        self._set_tri_kind()
        lap = self._add_lap('Универсальный', '1', ())
        resp = self._save_stages([
            {'lap_type_id': lap['id'], 'sport': 'ski'},
            {'lap_type_id': lap['id'], 'sport': 'rollers'},
        ])
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM comp_stages').fetchone()[0], 2)

    def test_lap_used_in_stage_cannot_be_deleted(self):
        lap = self._add_lap('Круг', '1', ('run',))
        self._save_stages([
            {'lap_type_id': lap['id'], 'sport': 'run'},
            {'lap_type_id': lap['id'], 'sport': 'run'},
        ])
        self.client.post('/competitions/%s/laps/%s/delete' % (self.cid, lap['id']))
        self.assertIsNotNone(self.conn.execute(
            'SELECT id FROM lap_types WHERE id = ?', (lap['id'],)).fetchone())

    # ---------- настройки ----------
    def test_settings_have_no_stage_constructor(self):
        self._add_lap('Круг', '1', ('run',))
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertNotIn('comp-stage-count', html)
        self.assertNotIn('stage1_sport', html)
        self.assertNotIn('matrix_1_', html)
        self.assertIn('name="transit_mode"', html)
        self.assertIn('name="auto_next_start"', html)
        self.assertIn('/competitions/%s/stages' % self.cid, html)
        self.assertIn('Этапы →', html)

    # ---------- категории ----------
    def test_triathlon_category_shows_distance_summary(self):
        self._set_tri_kind()
        self._add_lap('Круг', '1', ('run',))
        html = self.client.get(
            '/competitions/%s/categories' % self.cid).get_data(as_text=True)
        self.assertIn('Дистанция = этапы', html)
        self.assertIn('/competitions/%s/stages' % self.cid, html)
        self.assertNotIn('cat_%d_laps' % self.cat_a, html)
        # Сохранение названия категории-триатлона не требует круга и кругов.
        resp = self.client.post('/competitions/%s/categories/row' % self.cid, data={
            'cat_id': str(self.cat_a), 'name': 'Новая А', 'age_range': '',
            'sort': '1', 'gender': 'M'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'])
        cat = self.conn.execute(
            'SELECT * FROM categories WHERE id = ?', (self.cat_a,)).fetchone()
        self.assertEqual(cat['name'], 'Новая А')
        self.assertEqual(cat['laps_total'], 9)  # круги категории не трогаем

    def test_single_category_keeps_laps_and_lap(self):
        lap = self._add_lap('Круг', '2', ('run',))
        html = self.client.get(
            '/competitions/%s/categories' % self.cid).get_data(as_text=True)
        self.assertIn('cat_%d_laps' % self.cat_a, html)
        self.assertIn('name="lap_type_id"', html)
        resp = self.client.post(
            '/competitions/%s/categories/save_all' % self.cid, data={
                'cat_%d_name' % self.cat_a: 'Категория А',
                'cat_%d_sort' % self.cat_a: '1',
                'cat_%d_laps' % self.cat_a: '4',
                'cat_%d_lap_id' % self.cat_a: str(lap['id']),
                'cat_%d_gender' % self.cat_a: 'M',
                'cat_%d_age_range' % self.cat_a: '',
            })
        self.assertEqual(resp.status_code, 302)
        cat = self.conn.execute(
            'SELECT * FROM categories WHERE id = ?', (self.cat_a,)).fetchone()
        self.assertEqual(cat['laps_total'], 4)
        self.assertEqual(cat['lap_type_id'], lap['id'])
