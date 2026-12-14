# -*- coding: utf-8 -*-
"""Ф3 триатлона: итог/места, результаты/протокол/Excel/график, публичные, кэш."""
import io
from datetime import datetime, timedelta

from openpyxl import load_workbook

from tests.support import ChronoTestCase

from chrono import results_helpers
from chrono.results_helpers import _build_chart_data, _prepare_results_data
from chrono.timing import _build_results_detail


def _iso(hms, day='2026-12-14T'):
    return day + hms


class TriathlonResultsTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        results_helpers._RESULTS_CACHE.clear()
        results_helpers._CHART_CACHE.clear()
        self.login_admin()

    # ---------- данные ----------
    def _setup_triathlon(self, transit='record'):
        cat_a = self.add_category('Элита', 3, 1)
        cat_b = self.add_category('Любители', 3, 2)
        p1 = self.add_participant(1, 'Первый Участник', cat_a)
        p2 = self.add_participant(2, 'Второй Участник', cat_a)
        p3 = self.add_participant(3, 'Третий Участник', cat_b)
        p4 = self.add_participant(4, 'Снятый Участник', cat_a)
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET kind = 'triathlon', transit_mode = ?, auto_next_start = 0, "
                "status = 'finished', started_at = ?, finished_at = ? WHERE id = ?",
                (transit, _iso('10:00:00'), _iso('10:36:40'), hid))
            distance_id = self.conn.execute(
                'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, 0)',
                (self.comp['id'], 'Дистанция 1')).lastrowid
            for ord_, sport, laps, transit_after in (
                    (1, 'run', 1, 1),
                    (2, 'bike', 1, 1),
                    (3, 'run', 1, 0)):
                self.conn.execute(
                    'INSERT INTO distance_stages (distance_id, ord, sport, laps, transit_after) '
                    'VALUES (?, ?, ?, ?, ?)',
                    (distance_id, ord_, sport, laps, transit_after))
            self.conn.execute(
                'UPDATE categories SET distance_id = ? WHERE id IN (?, ?)',
                (distance_id, cat_a, cat_b))
        self.add_to_heat(hid, [p1, p2, p3, p4])
        stage_ids = [r['id'] for r in self.conn.execute(
            'SELECT id FROM distance_stages WHERE distance_id = ? ORDER BY ord',
            (distance_id,)).fetchall()]

        def add_race(pid, status, finish):
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                    "planned_laps, start_time, finish_time, status) VALUES (?, ?, ?, 3, 3, ?, ?, ?)",
                    (pid, self.comp['id'], hid, _iso('10:00:00'),
                     finish, status))
            return cur.lastrowid

        r1 = add_race(p1, 'ok', _iso('10:35:50'))
        r2 = add_race(p2, 'ok', _iso('10:36:40'))
        r3 = add_race(p3, 'ok', _iso('10:35:40'))
        r4 = add_race(p4, 'dnf', None)
        specs = {
            r1: [
                ('finished', '10:00:00', '10:10:00', '10:10:00', '10:10:30'),
                ('finished', '10:10:30', '10:30:30', '10:30:30', '10:30:50'),
                ('finished', '10:30:50', '10:35:50', None, None),
            ],
            r2: [
                ('finished', '10:00:00', '10:10:10', '10:10:10', '10:10:50'),
                ('finished', '10:10:50', '10:31:00', '10:31:00', '10:31:30'),
                ('finished', '10:31:30', '10:36:40', None, None),
            ],
            r3: [
                ('finished', '10:00:00', '10:10:00', '10:10:00', '10:10:30'),
                ('finished', '10:10:30', '10:30:30', '10:30:30', '10:30:50'),
                ('finished', '10:30:50', '10:35:40', None, None),
            ],
            r4: [
                ('finished', '10:00:00', '10:10:00', None, None),
                ('dnf', None, None, None, None),
                ('pending', None, None, None, None),
            ],
        }
        with self.conn:
            for race_id, stage_rows in specs.items():
                for stage_id, (status, start, finish, tin, tout) in zip(stage_ids, stage_rows):
                    self.conn.execute(
                        'INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, '
                        'finish_time, transit_in_time, transit_out_time) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (race_id, stage_id, status,
                         _iso(start) if start else None,
                         _iso(finish) if finish else None,
                         _iso(tin) if tin else None,
                         _iso(tout) if tout else None))
        return {'hid': hid, 'cat_a': cat_a, 'cat_b': cat_b,
                'participants': [p1, p2, p3, p4], 'races': [r1, r2, r3, r4],
                'stage_ids': stage_ids}

    def _rows_by_number(self, hid):
        blocks = _build_results_detail(self.conn, hid)
        out = {}
        for block in blocks:
            for row in block['rows']:
                out[row['race']['number']] = row
        return blocks, out

    # ---------- агрегация ----------
    def test_total_is_stages_plus_recorded_transits(self):
        data = self._setup_triathlon('record')
        blocks, rows = self._rows_by_number(data['hid'])
        self.assertEqual(rows[1]['race']['sort_time'], 2150.0)
        self.assertEqual(rows[1]['total_display'], '35:50')
        self.assertEqual(rows[2]['race']['sort_time'], 2200.0)
        self.assertEqual(rows[3]['race']['sort_time'], 2140.0)
        # места по категории
        self.assertEqual(rows[1]['place'], 1)
        self.assertEqual(rows[2]['place'], 2)
        self.assertEqual(rows[3]['place'], 1)
        # общие места внутри старта (между категориями)
        self.assertEqual(rows[3]['race']['place_overall'], 1)
        self.assertEqual(rows[1]['race']['place_overall'], 2)
        self.assertEqual(rows[2]['race']['place_overall'], 3)
        # отставание от лидера категории по total
        self.assertEqual(rows[1]['gap_display'], '—')
        self.assertEqual(rows[2]['gap_display'], '+00:50')
        # в режиме категории общее место всё равно считается по всем участникам старта
        blocks_cat = _build_results_detail(self.conn, data['hid'],
                                           cat_filter_id=data['cat_a'])
        cat_rows = {row['race']['number']: row for row in blocks_cat[0]['rows']}
        self.assertEqual(cat_rows[1]['race']['place_overall'], 2)
        self.assertEqual(cat_rows[2]['race']['place_overall'], 3)
        # колонки этапов/транзитов
        labels = [c['label'] for c in blocks[0]['triathlon_columns']]
        self.assertEqual(labels, ['Э1', 'T1', 'Э2', 'T2', 'Э3'])
        self.assertEqual(rows[1]['triathlon_cells'],
                         ['10:00', '00:30', '20:00', '00:20', '05:00'])

    def test_skip_excludes_transits(self):
        data = self._setup_triathlon('record')
        with self.conn:
            self.conn.execute("UPDATE heats SET transit_mode = 'skip' WHERE id = ?",
                              (data['hid'],))
        blocks, rows = self._rows_by_number(data['hid'])
        self.assertEqual(rows[1]['race']['sort_time'], 2100.0)
        self.assertEqual(rows[1]['total_display'], '35:00')
        self.assertEqual(rows[2]['race']['sort_time'], 2130.0)
        labels = [c['label'] for c in blocks[0]['triathlon_columns']]
        self.assertEqual(labels, ['Э1', 'Э2', 'Э3'])
        self.assertEqual(rows[1]['triathlon_cells'], ['10:00', '20:00', '05:00'])

    def test_dnf_keeps_finished_stage_times(self):
        data = self._setup_triathlon('record')
        blocks, rows = self._rows_by_number(data['hid'])
        dnf = rows[4]
        self.assertEqual(dnf['race']['status'], 'dnf')
        self.assertEqual(dnf['total_display'], 'DNF')
        self.assertEqual(dnf['race']['stages'][0]['elapsed_seconds'], 600.0)
        self.assertEqual(dnf['race']['stages'][0]['status'], 'finished')
        self.assertEqual(dnf['race']['stages'][1]['status'], 'dnf')
        self.assertEqual(dnf['triathlon_cells'][0], '10:00')
        self.assertEqual(dnf['triathlon_cells'][1], '')
        self.assertEqual(dnf['triathlon_cells'][2], 'DNF')
        self.assertIsNone(dnf['race'].get('place_overall'))

    # ---------- результаты / протокол / Excel ----------
    def test_results_page_has_stage_and_transit_columns(self):
        data = self._setup_triathlon('record')
        html = self.client.get('/results?target=heat:%s' % data['hid']).get_data(as_text=True)
        for label in ('Э1', 'T1', 'Э2', 'T2', 'Э3', 'Место (общ.)'):
            self.assertIn(label, html)
        self.assertIn('35:50', html)
        self.assertIn('Первый Участник', html)
        self.assertIn('DNF', html)
        self.assertIn('res-cards', html)
        self.assertIn('10:00', html)

    def test_protocol_has_stage_and_transit_columns(self):
        data = self._setup_triathlon('record')
        html = self.client.get('/protocol').get_data(as_text=True)
        for label in ('Э1', 'T1', 'Э2', 'T2', 'Э3', 'Место общ.'):
            self.assertIn(label, html)
        self.assertIn('35:50,00', html)
        self.assertIn('DNF', html)
        self.assertIn('Первый Участник', html)

    def test_excel_export_has_triathlon_columns(self):
        data = self._setup_triathlon('record')
        resp = self.client.get('/results/export?cid=%s&target=heat:%s'
                               % (self.comp['id'], data['hid']))
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(io.BytesIO(resp.data), data_only=True)
        self.assertIn('Элита', wb.sheetnames)
        ws = wb['Элита']
        header = [c.value for c in ws[1]]
        for label in ('Место (общ.)', 'Э1', 'T1', 'Э2', 'T2', 'Э3', 'Итог'):
            self.assertIn(label, header)
        col_name = header.index('ФИО') + 1
        row_by_name = {}
        for values in ws.iter_rows(min_row=2, values_only=True):
            row_by_name[values[col_name - 1]] = values
        first = row_by_name['Первый Участник']
        self.assertEqual(first[header.index('Итог')], '35:50')
        self.assertEqual(first[header.index('Э1')], '10:00')
        self.assertEqual(first[header.index('T1')], '00:30')
        self.assertEqual(row_by_name['Снятый Участник'][header.index('Итог')], 'DNF')

    # ---------- график ----------
    def test_chart_triathlon_stage_points_and_summary_default(self):
        data = self._setup_triathlon('record')
        _, _, _, details, info, _, _ = _prepare_results_data(
            self.conn, self.comp['id'], 'heat:%s' % data['hid'])
        chart = _build_chart_data(self.conn, details, info)
        self.assertTrue(chart.get('triathlon'))
        self.assertEqual(chart['stage_labels'], ['Э1', 'T1', 'Э2', 'T2', 'Э3'])
        cat = next(c for c in chart['categories'] if c['name'] == 'Элита')
        self.assertEqual(cat['laps'], 5)
        row = next(r for r in cat['rows'] if r['number'] == '1')
        self.assertEqual(row['split'], [600.0, 630.0, 1830.0, 1850.0, 2150.0])
        self.assertEqual(row['finish'], 2150.0)
        dnf = next(r for r in cat['rows'] if r['number'] == '4')
        self.assertEqual(dnf['split'], [600.0, None, None, None, None])
        # страница: переключатель «суммарный/по этапу», по умолчанию суммарный
        html = self.client.get('/results?target=heat:%s' % data['hid']).get_data(as_text=True)
        self.assertIn('id="race-chart-tri-mode"', html)
        self.assertIn('<option value="total" selected>Суммарный</option>', html)
        self.assertIn('Время этапов', html)
        with open('static/race-chart.js', encoding='utf-8') as fh:
            js = fh.read()
        self.assertIn("race-chart-tri-mode", js)
        self.assertIn("triMode === 'stage'", js)

    def test_single_chart_and_results_unchanged(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        self.board('begin')
        self.board('start')
        self.lap(1)
        resp = self.client.get('/results/chart?cid=%s&target=heat:%s'
                               % (self.comp['id'], hid))
        self.assertEqual(resp.status_code, 200)
        chart = resp.get_json()
        self.assertEqual(set(chart.keys()),
                         {'title', 'mode', 'checkpoints', 'categories', 'hidden_rows'})
        self.assertNotIn('triathlon', chart)
        self.assertEqual(set(chart['categories'][0].keys()), {'name', 'laps', 'rows'})
        self.assertEqual(set(chart['categories'][0]['rows'][0].keys()),
                         {'number', 'name', 'status', 'split', 'finish', 'splits'})
        html = self.client.get('/results?target=heat:%s' % hid).get_data(as_text=True)
        self.assertNotIn('Место (общ.)', html)
        self.assertNotIn('Э1', html)

    # ---------- публичные / кэш ----------
    def test_public_live_board_shows_current_stage(self):
        cat = self.add_category('Триатлон', 2, 1)
        p1 = self.add_participant(1, 'Бегун Сейчас', cat)
        p2 = self.add_participant(2, 'Транзит Сейчас', cat)
        hid = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET kind = 'triathlon', transit_mode = 'record', "
                "status = 'running', started_at = ? WHERE id = ?",
                (_iso('10:00:00'), hid))
            distance_id = self.conn.execute(
                'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, 0)',
                (self.comp['id'], 'Дистанция 1')).lastrowid
            for ord_, sport, ta in ((1, 'run', 1), (2, 'bike', 0)):
                self.conn.execute(
                    'INSERT INTO distance_stages (distance_id, ord, sport, laps, transit_after) '
                    'VALUES (?, ?, ?, 1, ?)', (distance_id, ord_, sport, ta))
            self.conn.execute('UPDATE categories SET distance_id = ? WHERE id = ?',
                              (distance_id, cat))
        self.add_to_heat(hid, [p1, p2])
        start1 = (datetime.now() - timedelta(seconds=120)).replace(microsecond=0)
        start2 = (datetime.now() - timedelta(seconds=300)).replace(microsecond=0)
        with self.conn:
            r1 = self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                "planned_laps, start_time, status) VALUES (?, ?, ?, 2, 2, ?, 'running')",
                (p1, self.comp['id'], hid, start1.isoformat())).lastrowid
            r2 = self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, "
                "planned_laps, start_time, status) VALUES (?, ?, ?, 2, 2, ?, 'running')",
                (p2, self.comp['id'], hid, start2.isoformat())).lastrowid
            stage_ids = [r['id'] for r in self.conn.execute(
                'SELECT id FROM distance_stages WHERE distance_id = ? ORDER BY ord',
                (distance_id,)).fetchall()]
            self.conn.execute(
                'INSERT INTO race_stages (race_id, distance_stage_id, status, start_time) '
                "VALUES (?, ?, 'running', ?)", (r1, stage_ids[0], start1.isoformat()))
            self.conn.execute(
                'INSERT INTO race_stages (race_id, distance_stage_id, status, start_time) '
                "VALUES (?, ?, 'pending', NULL)", (r1, stage_ids[1]))
            self.conn.execute(
                'INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, '
                "finish_time, transit_in_time) VALUES (?, ?, 'finished', ?, ?, ?)",
                (r2, stage_ids[0], start2.isoformat(),
                 (start2 + timedelta(seconds=280)).isoformat(),
                 (start2 + timedelta(seconds=280)).isoformat()))
            self.conn.execute(
                'INSERT INTO race_stages (race_id, distance_stage_id, status) '
                "VALUES (?, ?, 'pending')", (r2, stage_ids[1]))
        html = self.client.get('/finish-screen/data?cid=%s' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Этап 1/2', html)
        self.assertIn('Транзит после этапа 1/2', html)
        self.assertIn('Бегун Сейчас', html)
        self.assertIn('Транзит Сейчас', html)
        self.assertIn('data-elapsed-ms', html)
        self.assertIn('итог', html)
        # хаб: для идущего триатлонного старта показан текущий этап
        hub = self.public_client().get('/p/%s' % self.comp['slug']).get_data(as_text=True)
        self.assertIn('этап ', hub)

    def test_cache_invalidated_when_transit_changes(self):
        data = self._setup_triathlon('record')
        anon = self.public_client()
        url = '/p/%s/results?target=heat:%s' % (self.comp['slug'], data['hid'])
        first = anon.get(url)
        self.assertEqual(first.status_code, 200)
        first_html = first.get_data(as_text=True)
        self.assertIn('35:50', first_html)
        # правка транзита: T1 у первого участника 30 с → 120 с, итог 35:50 → 37:20
        with self.conn:
            self.conn.execute(
                'UPDATE race_stages SET transit_out_time = ? '
                'WHERE race_id = ? AND distance_stage_id = ?',
                (_iso('10:12:00'), data['races'][0], data['stage_ids'][0]))
        second_html = anon.get(url).get_data(as_text=True)
        self.assertIn('37:20', second_html)
        self.assertNotIn('35:50', second_html)
        # кэш графика также видит правку
        chart1 = self.client.get('/results/chart?cid=%s&target=heat:%s'
                                 % (self.comp['id'], data['hid'])).get_json()
        cat = next(c for c in chart1['categories'] if c['name'] == 'Элита')
        row1 = next(r for r in cat['rows'] if r['number'] == '1')
        self.assertEqual(row1['split'][-1], 2240.0)
        with self.conn:
            self.conn.execute(
                'UPDATE race_stages SET transit_out_time = ? '
                'WHERE race_id = ? AND distance_stage_id = ?',
                (_iso('10:11:30'), data['races'][0], data['stage_ids'][0]))
        chart2 = self.client.get('/results/chart?cid=%s&target=heat:%s'
                                 % (self.comp['id'], data['hid'])).get_json()
        cat2 = next(c for c in chart2['categories'] if c['name'] == 'Элита')
        row2 = next(r for r in cat2['rows'] if r['number'] == '1')
        self.assertEqual(row2['split'][-1], 2210.0)
