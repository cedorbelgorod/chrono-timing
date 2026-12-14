# -*- coding: utf-8 -*-
"""PERF-08: SQL-запросы, индексы и неизменность результатов/графика.

Проверяем:
* число SQL-запросов на подготовку результатов ≤ 5 (trace-callback SQLite);
* пакетная загрузка штрафов/отсечек вместо N+1;
* индексы PERF-08 присутствуют в схеме и используются планировщиком;
* места/отставание/DNS и JSON графика не изменились.
"""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase

from chrono.penalties import ensure_penalties_table
from chrono.results_helpers import _build_chart_data, _prepare_results_data
from chrono.timing import _build_results_detail


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class PerfSqlTest(ChronoTestCase):
    # ---------- фикстура ----------
    def _setup_results(self):
        """Две категории, финиши, DNS и штраф +10 с у второго участника."""
        self.login_admin()
        cid = self.comp['id']
        cat_a = self.add_category('Элита', laps=2, sort_order=1)
        cat_b = self.add_category('Юниоры', laps=1, sort_order=2)
        p1 = self.add_participant(1, 'Первый', cat_a)
        p2 = self.add_participant(2, 'Второй', cat_a)
        p3 = self.add_participant(3, 'Третий', cat_b)
        p4 = self.add_participant(4, 'Четвёртый', cat_a)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2, p3, p4])
        base = datetime(2026, 12, 1, 10, 0, 0)
        rows = [
            # pid, start, laps_secs, status, finish_secs
            (p1, base, [60, 120], 'ok', 120),
            (p2, base + timedelta(seconds=30), [80, 160], 'ok', 160),
            (p3, base + timedelta(minutes=5), [70], 'ok', 70),
            (p4, base + timedelta(minutes=9), [], 'dns', None),
        ]
        with self.conn:
            self.conn.execute(
                'INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?), (?, ?)',
                (hid, cat_a, hid, cat_b))
            self.conn.execute("UPDATE heats SET status = 'finished' WHERE id = ?", (hid,))
            cp1 = self.conn.execute(
                'INSERT INTO checkpoints (competition_id, name, sort_order, relative_pct, '
                'created_at) VALUES (?, ?, ?, ?, ?)',
                (cid, 'Отсечка 1', 1, 30, _iso(base))).lastrowid
            cp2 = self.conn.execute(
                'INSERT INTO checkpoints (competition_id, name, sort_order, relative_pct, '
                'created_at) VALUES (?, ?, ?, ?, ?)',
                (cid, 'Отсечка 2', 2, 70, _iso(base))).lastrowid
            self.conn.execute(
                'INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?), (?, ?)',
                (hid, cp1, hid, cp2))
            for pid, start, laps, status, finish in rows:
                laps_total = len(laps) if laps else 2
                rid = self.conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
                    'planned_laps, start_time, finish_time, status) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (pid, cid, hid, laps_total, laps_total, _iso(start),
                     _iso(start + timedelta(seconds=finish)) if finish else None,
                     status)).lastrowid
                for n, secs in enumerate(laps, start=1):
                    self.conn.execute(
                        'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                        (rid, n, _iso(start + timedelta(seconds=secs))))
            ensure_penalties_table(self.conn)
            rid2 = self.conn.execute(
                'SELECT id FROM races WHERE participant_id = ?', (p2,)).fetchone()['id']
            self.conn.execute(
                'INSERT INTO penalties (competition_id, race_id, type, value_seconds, '
                'created_at) VALUES (?, ?, ?, ?, ?)',
                (cid, rid2, 'time', 10, _iso(base)))
        return cid, hid

    def _count_queries(self, func):
        statements = []
        self.conn.set_trace_callback(statements.append)
        try:
            result = func()
        finally:
            self.conn.set_trace_callback(None)
        return result, statements

    # ---------- число запросов ----------
    def test_results_data_uses_at_most_five_queries(self):
        cid, hid = self._setup_results()
        _, statements = self._count_queries(
            lambda: _prepare_results_data(self.conn, cid, 'heat:%d' % hid))
        self.assertLessEqual(
            len(statements), 5,
            'на подготовку результатов ушло %d запросов: %r'
            % (len(statements), statements))
        joined = ' '.join(statements)
        self.assertNotIn('penalties WHERE race_id = ?', joined,
                         'штрафы всё ещё грузятся запросом на заезд')
        self.assertNotIn('race_splits WHERE race_id = ?', joined,
                         'отсечки всё ещё грузятся запросом на заезд')

    def test_results_detail_uses_at_most_four_queries(self):
        cid, hid = self._setup_results()
        _, statements = self._count_queries(
            lambda: _build_results_detail(self.conn, hid))
        self.assertLessEqual(len(statements), 4,
                             'N+1 в _build_results_detail: %r' % (statements,))

    def test_chart_batches_splits(self):
        cid, hid = self._setup_results()
        _, heats, _, details, info, _, _ = _prepare_results_data(
            self.conn, cid, 'heat:%d' % hid)
        self.assertTrue(details)
        _, statements = self._count_queries(
            lambda: _build_chart_data(self.conn, details, info))
        self.assertLessEqual(len(statements), 3,
                             'отсечки графика грузятся по строке: %r' % (statements,))
        self.assertFalse(
            [s for s in statements if 'race_splits WHERE race_id = ?' in s],
            'найден per-row запрос отсечек')

    # ---------- индексы ----------
    def test_perf_indexes_present(self):
        self._setup_results()
        expected = {
            'idx_races_heat_status': ('races', ['heat_id', 'status']),
            'idx_races_comp_status': ('races', ['competition_id', 'status']),
            'idx_laps_race': ('laps', ['race_id']),
            'idx_race_splits_race': ('race_splits', ['race_id']),
            'idx_race_splits_checkpoint': ('race_splits', ['checkpoint_id']),
            'idx_participants_comp_category': ('participants',
                                               ['competition_id', 'category_id']),
            'idx_heat_participants_participant': ('heat_participants',
                                                  ['participant_id']),
        }
        for name, (table, columns) in expected.items():
            row = self.conn.execute(
                "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND name = ?",
                (name,)).fetchone()
            self.assertIsNotNone(row, 'нет индекса %s' % name)
            self.assertEqual(row['tbl_name'], table)
            actual = [r['name'] for r in self.conn.execute(
                'PRAGMA index_info(%s)' % name).fetchall()]
            # составной индекс покрывает запрос, если нужные колонки — его префикс
            self.assertEqual(actual[:len(columns)], columns,
                             'колонки индекса %s: %r' % (name, actual))

    def test_indexes_used_by_planner(self):
        cid, hid = self._setup_results()
        plans = {
            'races': ('SELECT r.id FROM races r WHERE r.heat_id = ? AND r.status = ?',
                      (hid, 'ok')),
            'laps': ('SELECT * FROM laps WHERE race_id = ?', (1,)),
            'splits': ('SELECT * FROM race_splits WHERE race_id = ?', (1,)),
        }
        for label, (sql, params) in plans.items():
            plan = ' '.join(str(tuple(r)) for r in self.conn.execute(
                'EXPLAIN QUERY PLAN ' + sql, params).fetchall())
            self.assertIn('USING', plan, 'план %s не использует индекс: %s' % (label, plan))
            self.assertIn('INDEX', plan, 'план %s не использует индекс: %s' % (label, plan))

    # ---------- семантика результатов ----------
    def test_results_places_and_gaps_unchanged(self):
        cid, hid = self._setup_results()
        blocks = _build_results_detail(self.conn, hid)
        rows = {row['race']['number']: row for block in blocks for row in block['rows']}
        # штраф +10 с: второй финишировал на 40 с позже, отставание 50 с
        self.assertEqual(rows[1]['place'], 1)
        self.assertEqual(rows[2]['place'], 2)
        self.assertEqual(rows[1]['gap_display'], '—')
        self.assertEqual(rows[2]['gap_display'], '+00:50')
        self.assertEqual(rows[2]['total_display'], '02:50')
        self.assertEqual(rows[2]['race']['penalty_display'], '+10')
        # DNS остаётся DNS и не получает место
        self.assertEqual(rows[4]['race']['status'], 'dns')
        self.assertEqual(rows[4]['total_display'], 'DNS')
        # третья категория считается отдельно — у неё свой лидер
        self.assertEqual(rows[3]['place'], 1)

    def test_results_same_via_prepare_results_data(self):
        cid, hid = self._setup_results()
        comp, heats, cats, details, info, sh, sc = _prepare_results_data(
            self.conn, cid, 'heat:%d' % hid)
        self.assertIsNotNone(comp)
        self.assertEqual(sh, hid)
        self.assertIsNone(sc)
        self.assertTrue(info.get('has_penalties'))
        self.assertEqual(heats[0]['id'], hid)
        self.assertIn('Элита', [c['name'] for c in cats])
        place2 = [row['place'] for block in details for row in block['rows']
                  if row['race']['number'] == 2]
        self.assertEqual(place2, [2])

    # ---------- форма JSON графика ----------
    def test_chart_json_shape(self):
        cid, hid = self._setup_results()
        with self.conn:
            cp1 = self.conn.execute(
                'SELECT id FROM checkpoints WHERE competition_id = ? ORDER BY sort_order',
                (cid,)).fetchone()['id']
            race = self.conn.execute(
                'SELECT id, start_time FROM races WHERE participant_id = 1').fetchone()
            self.conn.execute(
                'INSERT INTO race_splits (race_id, checkpoint_id, lap_number, time, '
                'source, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                (race['id'], cp1, 1,
                 _iso(datetime.fromisoformat(race['start_time']) + timedelta(seconds=30)),
                 'manual', _iso(datetime(2026, 12, 1, 9, 0, 0))))
        _, _, _, details, info, _, _ = _prepare_results_data(
            self.conn, cid, 'heat:%d' % hid)
        data = _build_chart_data(self.conn, details, info)
        self.assertEqual(set(data.keys()),
                         {'title', 'mode', 'checkpoints', 'categories', 'hidden_rows'})
        self.assertEqual(data['mode'], 'heat')
        self.assertTrue(data['categories'])
        cat = data['categories'][0]
        self.assertEqual(set(cat.keys()), {'name', 'laps', 'rows'})
        row = cat['rows'][0]
        self.assertEqual(set(row.keys()),
                         {'number', 'name', 'status', 'split', 'finish', 'splits'})
        self.assertIsInstance(row['split'], list)
        self.assertIsInstance(row['splits'], list)
        mark = next(r for c in data['categories'] for r in c['rows'] if r['splits'])
        self.assertEqual(set(mark['splits'][0].keys()),
                         {'checkpoint_id', 'lap', 'time'})
        self.assertEqual(data['checkpoints'][0]['id'], cp1)

    def test_chart_http_json_shape(self):
        cid, hid = self._setup_results()
        self.login_admin()
        resp = self.client.get('/results/chart?cid=%d&target=heat:%d' % (cid, hid))
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(set(data.keys()),
                         {'title', 'mode', 'checkpoints', 'categories', 'hidden_rows'})
        self.assertIn('categories', data)
        self.assertIn('checkpoints', data)
