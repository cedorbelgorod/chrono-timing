# -*- coding: utf-8 -*-
"""Ф7: именованные дистанции (варианты этапов), категории, старт и итоги по дистанции."""
import io
from datetime import datetime

from openpyxl import load_workbook

from tests.support import ChronoTestCase

from chrono import db as chrono_db
from chrono.results_helpers import (_build_chart_data, _build_protocol, _hub_data,
                                    _prepare_results_data)
from chrono.timing import _build_results_detail


def _iso(hms, day='2026-12-14T'):
    return day + hms


class DistancesTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()

    # ---------- помощники ----------
    def _set_tri(self, kind='triathlon', transit='record', auto='1'):
        self.client.post('/competition/triathlon', data={
            'kind': kind, 'transit_mode': transit, 'auto_next_start': auto})

    def _add_lap(self, name, length='', sports=()):
        data = {'action': 'add', 'name': name, 'length_km': length}
        if sports:
            data['sports'] = list(sports)
        resp = self.client.post('/competitions/%s/laps' % self.comp['id'], data=data)
        self.assertEqual(resp.status_code, 302)
        return self.conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? AND name = ?',
            (self.comp['id'], name)).fetchone()

    def _create_distance(self, name):
        resp = self.client.post('/competitions/%s/distances' % self.comp['id'], data={
            'action': 'create', 'name': name})
        self.assertEqual(resp.status_code, 302)
        return self.conn.execute(
            'SELECT * FROM distances WHERE competition_id = ? AND name = ?',
            (self.comp['id'], name)).fetchone()

    def _save_stages(self, did, stages):
        data = {'action': 'save_stages', 'distance_id': str(did),
                'stage_count': str(len(stages))}
        for i, s in enumerate(stages, 1):
            data['stage%d_lap_type_id' % i] = str(s['lap_type_id'])
            data['stage%d_sport' % i] = s['sport']
            data['stage%d_laps' % i] = str(s.get('laps', 1))
            if s.get('transit_after', 1):
                data['stage%d_transit_after' % i] = '1'
        return self.client.post('/competitions/%s/distances' % self.comp['id'], data=data)

    def _distance_stages(self, did):
        return self.conn.execute(
            'SELECT * FROM distance_stages WHERE distance_id = ? ORDER BY ord', (did,)).fetchall()

    def _db_distance(self, name, stages, cat_ids=()):
        """Дистанция напрямую в БД: stages = [(ord, sport, laps, transit_after)]."""
        with self.conn:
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

    # ---------- несколько именованных дистанций ----------
    def test_multiple_named_distances_with_different_laps(self):
        self._set_tri()
        swim = self._add_lap('Плавание 750', '0.75', ('swim',))
        bike = self._add_lap('Велосипед 20', '20', ('bike',))
        run = self._add_lap('Бег 5', '5', ('run',))
        women = self._create_distance('Женщины любители')
        men = self._create_distance('Мужчины')
        self.assertEqual(self._save_stages(women['id'], [
            {'lap_type_id': swim['id'], 'sport': 'swim', 'laps': 1, 'transit_after': 1},
            {'lap_type_id': bike['id'], 'sport': 'bike', 'laps': 2, 'transit_after': 1},
            {'lap_type_id': run['id'], 'sport': 'run', 'laps': 1, 'transit_after': 0},
        ]).status_code, 302)
        self.assertEqual(self._save_stages(men['id'], [
            {'lap_type_id': swim['id'], 'sport': 'swim', 'laps': 2, 'transit_after': 1},
            {'lap_type_id': bike['id'], 'sport': 'bike', 'laps': 4, 'transit_after': 0},
        ]).status_code, 302)
        stages_w = self._distance_stages(women['id'])
        stages_m = self._distance_stages(men['id'])
        self.assertEqual([s['laps'] for s in stages_w], [1, 2, 1])
        self.assertEqual([s['laps'] for s in stages_m], [2, 4])
        self.assertEqual([s['sport'] for s in stages_w], ['swim', 'bike', 'run'])
        self.assertEqual([s['sport'] for s in stages_m], ['swim', 'bike'])
        self.assertEqual([s['transit_after'] for s in stages_w], [1, 1, 0])
        self.assertEqual([s['lap_type_id'] for s in stages_w],
                         [swim['id'], bike['id'], run['id']])
        html = self.client.get('/competitions/%s/distances' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Женщины любители', html)
        self.assertIn('Мужчины', html)
        self.assertIn('Э1: Плавание · Плавание 750', html)

    def test_distance_page_rename_reorder_delete(self):
        self._set_tri()
        a = self._create_distance('А')
        b = self._create_distance('Б')
        c = self._create_distance('В')
        url = '/competitions/%s/distances' % self.comp['id']
        self.client.post(url, data={'action': 'update', 'distance_id': str(b['id']),
                                    'name': 'Б2', 'sort_order': '5'})
        self.assertEqual(self.conn.execute(
            'SELECT name, sort_order FROM distances WHERE id = ?', (b['id'],)).fetchone()['name'],
            'Б2')
        self.client.post(url, data={'action': 'move_up', 'distance_id': str(b['id']),
                                    'name': 'Б2', 'sort_order': '5'})
        names = [r['name'] for r in self.conn.execute(
            'SELECT name FROM distances WHERE competition_id = ? '
            'ORDER BY sort_order, id', (self.comp['id'],)).fetchall()]
        self.assertEqual(names, ['А', 'Б2', 'В'])
        self.client.post(url, data={'action': 'delete', 'distance_id': str(c['id'])})
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM distances WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0], 2)
        # удаление дистанции снимает привязку категории (SET NULL)
        cat = self.add_category('Ж', 1, 1)
        with self.conn:
            self.conn.execute('UPDATE categories SET distance_id = ? WHERE id = ?',
                              (a['id'], cat))
        self.client.post(url, data={'action': 'delete', 'distance_id': str(a['id'])})
        self.assertIsNone(self.conn.execute(
            'SELECT id FROM distances WHERE id = ?', (a['id'],)).fetchone())
        self.assertIsNone(self.conn.execute(
            'SELECT distance_id FROM categories WHERE id = ?', (cat,)).fetchone()[0])

    # ---------- категория.дистанция ----------
    def test_category_assigned_to_distance_and_single_keeps_lap(self):
        self._set_tri()
        lap = self._add_lap('Круг', '2', ('run',))
        d1 = self._create_distance('Женщины любители')
        d2 = self._create_distance('Женщины профи')
        resp = self.client.post('/competitions/%s/categories' % self.comp['id'], data={
            'name': 'Женщины 18+', 'gender': 'F', 'age_range': '18-',
            'distance_id': str(d1['id'])})
        self.assertEqual(resp.status_code, 302)
        cat = self.conn.execute(
            'SELECT * FROM categories WHERE competition_id = ? AND name = ?',
            (self.comp['id'], 'Женщины 18+')).fetchone()
        self.assertEqual(cat['distance_id'], d1['id'])
        html = self.client.get('/competitions/%s/categories' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Женщины любители', html)
        self.assertIn('name="cat_%d_distance_id"' % cat['id'], html)
        # смена дистанции строкой категории
        resp = self.client.post('/competitions/%s/categories/row' % self.comp['id'], data={
            'cat_id': str(cat['id']), 'name': cat['name'], 'gender': 'F',
            'age_range': '18-', 'sort': '1', 'distance_id': str(d2['id'])})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'], data)
        self.assertEqual(data['distance_name'], 'Женщины профи')
        self.assertEqual(self.conn.execute(
            'SELECT distance_id FROM categories WHERE id = ?', (cat['id'],)).fetchone()[0],
            d2['id'])
        # single: круг + круги как раньше
        self._set_tri(kind='single', transit='skip', auto='0')
        resp = self.client.post('/competitions/%s/categories' % self.comp['id'], data={
            'name': 'Обычная', 'gender': 'M', 'age_range': '',
            'laps_total': '3', 'lap_type_id': str(lap['id'])})
        self.assertEqual(resp.status_code, 302)
        single = self.conn.execute(
            'SELECT * FROM categories WHERE competition_id = ? AND name = ?',
            (self.comp['id'], 'Обычная')).fetchone()
        self.assertEqual((single['laps_total'], single['lap_type_id']), (3, lap['id']))

    # ---------- старт по дистанции категории ----------
    def test_start_creates_race_stages_from_category_distance(self):
        self._set_tri()
        cat = self.add_category('Женщины', 9, 1)
        did = self._db_distance('Женщины любители', [
            (1, 'run', 3, 1), (2, 'bike', 2, 0),
        ], [cat])
        stage_ids = [s['id'] for s in self._distance_stages(did)]
        pid = self.add_participant(1, 'Участница', cat)
        resp = self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']), 'participant_ids': [str(pid)],
            'name': 'Старт', 'min_lap_time': '0', 'start_now': '0'})
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        resp = self.client.post('/heats/%s/start' % heat['id'])
        self.assertEqual(resp.status_code, 302)
        race = self.race_row(pid)
        rows = self.conn.execute(
            'SELECT rs.*, ds.ord FROM race_stages rs '
            'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE rs.race_id = ? ORDER BY ds.ord', (race['id'],)).fetchall()
        self.assertEqual([r['ord'] for r in rows], [1, 2])
        self.assertEqual([r['distance_stage_id'] for r in rows], stage_ids)
        self.assertEqual(rows[0]['status'], 'running')
        self.assertEqual(rows[0]['start_time'], race['start_time'])
        self.assertEqual(rows[1]['status'], 'pending')
        self.assertIsNone(rows[1]['start_time'])
        self.assertEqual((race['laps_total'], race['planned_laps']), (5, 5))
        # legacy heat_stages для нового старта не создаются
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_stages WHERE heat_id = ?', (heat['id'],)).fetchone()[0], 0)

    def test_same_heat_categories_get_different_stage_sets(self):
        self._set_tri()
        cat_a = self.add_category('Любители', 9, 1)
        cat_b = self.add_category('Профи', 9, 2)
        self._db_distance('Любители', [(1, 'run', 2, 1), (2, 'bike', 1, 0)], [cat_a])
        self._db_distance('Профи', [(1, 'swim', 1, 1), (2, 'bike', 3, 1), (3, 'run', 2, 0)],
                          [cat_b])
        pa = self.add_participant(1, 'Любитель', cat_a)
        pb = self.add_participant(2, 'Профи', cat_b)
        resp = self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(pa), str(pb)],
            'name': 'Общий', 'min_lap_time': '0', 'start_now': '0'})
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.client.post('/heats/%s/start' % heat['id'])
        race_a = self.race_row(pa)
        race_b = self.race_row(pb)
        rows_a = self.conn.execute(
            'SELECT rs.*, ds.ord, ds.sport, ds.laps FROM race_stages rs '
            'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE rs.race_id = ? ORDER BY ds.ord', (race_a['id'],)).fetchall()
        rows_b = self.conn.execute(
            'SELECT rs.*, ds.ord, ds.sport, ds.laps FROM race_stages rs '
            'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE rs.race_id = ? ORDER BY ds.ord', (race_b['id'],)).fetchall()
        self.assertEqual([r['sport'] for r in rows_a], ['run', 'bike'])
        self.assertEqual([r['sport'] for r in rows_b], ['swim', 'bike', 'run'])
        self.assertEqual((race_a['laps_total'], race_b['laps_total']), (3, 6))

    def test_hub_stage_count_uses_participant_distance(self):
        """Хаб: «этап k/N» по дистанции участника, а не union всех дистанций старта."""
        self._set_tri()
        cat_short = self.add_category('Короткая', 9, 1)
        cat_long = self.add_category('Длинная', 1, 2)
        self._db_distance('Короткая', [(1, 'run', 1, 0), (2, 'bike', 1, 0)], [cat_short])
        self._db_distance('Длинная', [(1, 'swim', 1, 1), (2, 'bike', 2, 1), (3, 'run', 1, 0)],
                          [cat_long])
        p1 = self.add_participant(1, 'Короткий Один', cat_short)
        p2 = self.add_participant(2, 'Короткий Два', cat_short)
        p3 = self.add_participant(3, 'Длинный Один', cat_long)
        resp = self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(p1), str(p2), str(p3)],
            'name': 'Общий', 'min_lap_time': '0', 'start_now': '0'})
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.client.post('/heats/%s/start' % heat['id'])
        data = _hub_data(self.conn, self.comp['entry'])
        item = next(h for h in data['heats'] if h['id'] == heat['id'])
        # у выбранного (два бегущих в «Короткой») — 2 этапа, а не 2+3=5
        self.assertEqual(item['stage_summary'], 'этап 1/2 · Бег')

    def test_protocol_head_laps_is_distance_total(self):
        """Протокол: «КРУГОВ» = Σ кругов этапов дистанции категории."""
        self._set_tri()
        cat = self.add_category('Триатлон', 1, 1)
        self._db_distance('Дистанция', [
            (1, 'swim', 1, 1), (2, 'bike', 2, 1), (3, 'run', 1, 0)], [cat])
        pid = self.add_participant(1, 'Участник', cat)
        self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']), 'participant_ids': [str(pid)],
            'name': 'Старт', 'min_lap_time': '0', 'start_now': '0'})
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.client.post('/heats/%s/start' % heat['id'])
        data = _build_protocol(self.conn, self.comp['id'])
        block = next(b for b in data['blocks'] if b['category']['name'] == 'Триатлон')
        self.assertEqual(block['laps_total'], 4)
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('КРУГОВ:</span><b>4</b>', html)

    def test_excel_export_gender_w_is_female(self):
        """Excel: gender='W' выводится как «Ж» (как в HTML)."""
        self._set_tri()
        cat = self.add_category('Женщины', 1, 1)
        self._db_distance('Женщины', [
            (1, 'swim', 1, 1), (2, 'bike', 2, 1), (3, 'run', 1, 0)], [cat])
        pid = self.add_participant(1, 'Анна Смирнова', cat)
        with self.conn:
            self.conn.execute("UPDATE participants SET gender = 'W' WHERE id = ?", (pid,))
        self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']), 'participant_ids': [str(pid)],
            'name': 'Старт', 'min_lap_time': '0', 'start_now': '1'})
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        resp = self.client.get('/results/export?cid=%s&target=heat:%s'
                               % (self.comp['id'], heat['id']))
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.data), data_only=True)
        ws = wb['Женщины']
        headers = [c.value for c in ws[1]]
        row = {headers[i]: c.value for i, c in enumerate(ws[2])}
        self.assertEqual(row['Пол'], 'Ж')

    # ---------- итоги/колонки/Excel/график по дистанции категории ----------
    def test_results_columns_and_chart_per_category_distance(self):
        cat_a = self.add_category('Категория А', 9, 1)
        cat_b = self.add_category('Категория Б', 9, 2)
        d_a = self._db_distance('Короткая', [
            (1, 'run', 1, 0), (2, 'bike', 1, 0)], [cat_a])
        d_b = self._db_distance('Длинная', [
            (1, 'run', 1, 1), (2, 'bike', 1, 1), (3, 'run', 1, 0)], [cat_b])
        pa = self.add_participant(1, 'Первый Участник', cat_a)
        pb = self.add_participant(2, 'Второй Участник', cat_b)
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET kind = 'triathlon', transit_mode = 'record', "
                "status = 'finished', started_at = ?, finished_at = ? WHERE id = ?",
                (_iso('10:00:00'), _iso('10:30:00'), hid))
        self.add_to_heat(hid, [pa, pb])
        with self.conn:
            race_a = self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                "planned_laps, start_time, finish_time, status) VALUES (?, ?, ?, 1, 1, ?, ?, 'ok')",
                (pa, self.comp['id'], hid, _iso('10:00:00'), _iso('10:20:00'))).lastrowid
            race_b = self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                "planned_laps, start_time, finish_time, status) VALUES (?, ?, ?, 1, 1, ?, ?, 'ok')",
                (pb, self.comp['id'], hid, _iso('10:00:00'), _iso('10:30:00'))).lastrowid
            a1, a2 = [r['id'] for r in self.conn.execute(
                'SELECT id FROM distance_stages WHERE distance_id = ? ORDER BY ord',
                (d_a,)).fetchall()]
            b1, b2, b3 = [r['id'] for r in self.conn.execute(
                'SELECT id FROM distance_stages WHERE distance_id = ? ORDER BY ord',
                (d_b,)).fetchall()]
            self.conn.execute(
                "INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, "
                "finish_time) VALUES (?, ?, 'finished', ?, ?)",
                (race_a, a1, _iso('10:00:00'), _iso('10:10:00')))
            self.conn.execute(
                "INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, "
                "finish_time) VALUES (?, ?, 'finished', ?, ?)",
                (race_a, a2, _iso('10:10:00'), _iso('10:20:00')))
            self.conn.execute(
                "INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, "
                "finish_time, transit_in_time, transit_out_time) VALUES (?, ?, 'finished', ?, ?, ?, ?)",
                (race_b, b1, _iso('10:00:00'), _iso('10:10:00'),
                 _iso('10:10:00'), _iso('10:10:30')))
            self.conn.execute(
                "INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, "
                "finish_time, transit_in_time, transit_out_time) VALUES (?, ?, 'finished', ?, ?, ?, ?)",
                (race_b, b2, _iso('10:10:30'), _iso('10:20:30'),
                 _iso('10:20:30'), _iso('10:20:50')))
            self.conn.execute(
                "INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, "
                "finish_time) VALUES (?, ?, 'finished', ?, ?)",
                (race_b, b3, _iso('10:20:50'), _iso('10:30:00')))

        blocks = _build_results_detail(self.conn, hid)
        by_name = {b['category']['name']: b for b in blocks}
        self.assertEqual([c['label'] for c in by_name['Категория А']['triathlon_columns']],
                         ['Э1', 'Э2'])
        self.assertEqual([c['label'] for c in by_name['Категория Б']['triathlon_columns']],
                         ['Э1', 'T1', 'Э2', 'T2', 'Э3'])
        self.assertEqual(by_name['Категория А']['rows'][0]['triathlon_cells'],
                         ['10:00', '10:00'])
        self.assertEqual(by_name['Категория Б']['rows'][0]['triathlon_cells'],
                         ['10:00', '00:30', '10:00', '00:20', '09:10'])

        _, _, _, details, info, _, _ = _prepare_results_data(
            self.conn, self.comp['id'], 'heat:%s' % hid)
        chart = _build_chart_data(self.conn, details, info)
        self.assertTrue(chart.get('triathlon'))
        cat_a_chart = next(c for c in chart['categories'] if c['name'] == 'Категория А')
        cat_b_chart = next(c for c in chart['categories'] if c['name'] == 'Категория Б')
        self.assertEqual(cat_a_chart['stage_labels'], ['Э1', 'Э2'])
        self.assertEqual(cat_b_chart['stage_labels'], ['Э1', 'T1', 'Э2', 'T2', 'Э3'])
        self.assertEqual(len(cat_a_chart['rows'][0]['split']), 2)
        self.assertEqual(len(cat_b_chart['rows'][0]['split']), 5)

        # Excel: колонки на листе каждой категории — по её дистанции
        resp = self.client.get('/results/export?cid=%s&target=heat:%s'
                               % (self.comp['id'], hid))
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.data), data_only=True)
        header_a = [c.value for c in wb['Категория А'][1]]
        header_b = [c.value for c in wb['Категория Б'][1]]
        self.assertNotIn('T1', header_a)
        for label in ('Э1', 'T1', 'Э2', 'T2', 'Э3'):
            self.assertIn(label, header_b)

        # протокол: у каждого блока категории свои колонки
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('Э1', html)
        self.assertIn('T2', html)

    # ---------- спорт круга и защита круга ----------
    def test_lap_sports_limit_and_used_lap_cannot_be_deleted(self):
        self._set_tri()
        lap = self._add_lap('Бег-вело', '5', ('run', 'bike'))
        did = self._create_distance('Дистанция')['id']
        # вид swim не входит в sports круга — этапы не сохраняются
        self.assertEqual(self._save_stages(did, [
            {'lap_type_id': lap['id'], 'sport': 'swim'},
            {'lap_type_id': lap['id'], 'sport': 'run'},
        ]).status_code, 302)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM distance_stages WHERE distance_id = ?', (did,)).fetchone()[0], 0)
        self.assertEqual(self._save_stages(did, [
            {'lap_type_id': lap['id'], 'sport': 'run'},
            {'lap_type_id': lap['id'], 'sport': 'bike'},
        ]).status_code, 302)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM distance_stages WHERE distance_id = ?', (did,)).fetchone()[0], 2)
        # круг используется дистанцией — удалить нельзя
        self.client.post('/competitions/%s/laps/%s/delete' % (self.comp['id'], lap['id']))
        self.assertIsNotNone(self.conn.execute(
            'SELECT id FROM lap_types WHERE id = ?', (lap['id'],)).fetchone())

    # ---------- backfill ----------
    def test_backfill_creates_distance_from_legacy_comp_stages(self):
        cat = self.add_category('Старая', 4, 1)
        with self.conn:
            self.conn.execute(
                "UPDATE competitions SET kind = 'triathlon' WHERE id = ?",
                (self.comp['id'],))
            cs1 = self.conn.execute(
                'INSERT INTO comp_stages (competition_id, ord, sport, laps_default, '
                'transit_after) VALUES (?, 1, ?, 2, 1)',
                (self.comp['id'], 'swim')).lastrowid
            self.conn.execute(
                'INSERT INTO comp_stages (competition_id, ord, sport, laps_default, '
                'transit_after) VALUES (?, 2, ?, 3, 0)',
                (self.comp['id'], 'bike'))
            self.conn.execute(
                'INSERT INTO comp_category_stage_laps (category_id, comp_stage_id, laps) '
                'VALUES (?, ?, 5)', (cat, cs1))
        chrono_db.init_db(self.comp['path'])
        chrono_db.init_db(self.comp['path'])
        distances = self.conn.execute(
            'SELECT * FROM distances WHERE competition_id = ?',
            (self.comp['id'],)).fetchall()
        self.assertEqual([d['name'] for d in distances], ['Дистанция 1'])
        stages = self._distance_stages(distances[0]['id'])
        self.assertEqual([(s['ord'], s['sport'], s['laps'], s['transit_after']) for s in stages],
                         [(1, 'swim', 2, 1), (2, 'bike', 3, 0)])
        self.assertEqual(self.conn.execute(
            'SELECT distance_id FROM categories WHERE id = ?', (cat,)).fetchone()[0],
            distances[0]['id'])
