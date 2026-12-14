# -*- coding: utf-8 -*-
"""Штрафы: добавление, DSQ, влияние на итог, права, справочник причин."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase

from chrono.timing import _build_results_detail


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class PenaltyTest(ChronoTestCase):
    def _setup_race(self, status='ok', finish_offset=120):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', 2, 1)
        pid = self.add_participant(7, 'Штрафной Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(minutes=10)
        finish = start + timedelta(seconds=finish_offset) if status == 'ok' else None
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'finished', format = 'itt', min_lap_time = 0 WHERE id = ?",
                              (hid,))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status, finish_time) VALUES (?, ?, ?, 2, 2, ?, ?, ?)",
                (pid, cid, hid, _iso(start), status, _iso(finish) if finish else None))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        with self.conn:
            for n in range(1, 3):
                self.conn.execute('INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                                  (rid, n, _iso(start + timedelta(seconds=60 * n))))
        return rid, hid

    def _add(self, race_id, typ='time', value=10, reason=None):
        data = {'race_id': race_id, 'type': typ, 'value_seconds': value, 'note': ''}
        if reason:
            data['reason_id'] = reason
        return self.client.post('/penalties/add', data=data)

    def _row(self, hid, rid):
        blocks = _build_results_detail(self.conn, hid)
        for block in blocks:
            for row in block['rows']:
                if row['race']['id'] == rid:
                    return row
        return None

    def test_time_penalty_added_to_total(self):
        rid, hid = self._setup_race()
        before = self._row(hid, rid)['race']['sort_time']
        self._add(rid, 'time', 10)
        row = self._row(hid, rid)
        self.assertEqual(row['race']['penalty_display'], '+10')
        self.assertEqual(row['race']['sort_time'], before + 10)
        self.assertEqual(row['total_display'], '02:10')

    def test_dsq_removes_place(self):
        rid, hid = self._setup_race()
        self._add(rid, 'dsq', 0)
        row = self._row(hid, rid)
        self.assertEqual(row['race']['status'], 'dsq')
        self.assertEqual(row['total_display'], 'DSQ')
        self.assertEqual(row['place'], 0)
        self.assertEqual(row['gap_display'], '')

    def test_edit_and_delete_admin_only(self):
        rid, hid = self._setup_race()
        self._add(rid, 'time', 10)
        pid = self.conn.execute('SELECT MAX(id) FROM penalties').fetchone()[0]
        # судья не может править
        from werkzeug.security import generate_password_hash
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                "VALUES ('judge', ?, 0, 'judge', '2026-01-01T00:00:00')",
                (generate_password_hash('judge'),))
        self.client.get('/logout')
        self.client.post('/login', data={'username': 'judge', 'password': 'judge'})
        self.client.post(f'/penalties/{pid}/edit',
                         data={'type': 'time', 'value_seconds': 20})
        self.assertEqual(self.conn.execute(
            'SELECT value_seconds FROM penalties WHERE id = ?', (pid,)).fetchone()[0], 10)
        self.client.post(f'/penalties/{pid}/delete')
        self.assertIsNotNone(self.conn.execute(
            'SELECT id FROM penalties WHERE id = ?', (pid,)).fetchone())
        # админ может
        self.client.get('/logout')
        self.client.post('/login', data={'username': 'admin', 'password': 'admin'})
        self.client.post(f'/penalties/{pid}/edit',
                         data={'type': 'time', 'value_seconds': 20})
        self.assertEqual(self.conn.execute(
            'SELECT value_seconds FROM penalties WHERE id = ?', (pid,)).fetchone()[0], 20)
        self.client.post(f'/penalties/{pid}/delete')
        self.assertIsNone(self.conn.execute(
            'SELECT id FROM penalties WHERE id = ?', (pid,)).fetchone())
        log = self.conn.execute(
            "SELECT COUNT(*) FROM timing_log WHERE action IN ('penalty_add','penalty_edit','penalty_delete')").fetchone()[0]
        self.assertGreaterEqual(log, 3)

    def _xlsx_headers(self, hid):
        from io import BytesIO
        from openpyxl import load_workbook
        resp = self.client.get(
            f'/results/export?cid={self.comp["id"]}&target=heat:{hid}')
        wb = load_workbook(BytesIO(resp.data))
        return [c.value for c in wb.worksheets[0][1]]

    def test_penalty_columns_hidden_without_penalties(self):
        rid, hid = self._setup_race()
        details = self.client.get(f'/results?target=heat:{hid}').get_data(as_text=True)
        self.assertNotIn('>Штраф, с</th>', details)
        self.assertFalse(any(str(h).startswith('Штраф') for h in self._xlsx_headers(hid)))
        proto = self.client.get('/protocol').get_data(as_text=True)
        self.assertNotIn('>Штраф, с</th>', proto)
        self.assertEqual(self.client.get('/protocol.pdf').status_code, 200)

    def test_penalty_columns_shown_with_penalty(self):
        rid, hid = self._setup_race()
        self._add(rid, 'time', 10)
        details = self.client.get(f'/results?target=heat:{hid}').get_data(as_text=True)
        self.assertIn('>Штраф, с</th>', details)
        self.assertTrue(any(str(h).startswith('Штраф') for h in self._xlsx_headers(hid)))
        proto = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('>Штраф, с</th>', proto)
        self.assertEqual(self.client.get('/protocol.pdf').status_code, 200)

    def test_results_row_matches_header_columns(self):
        import re
        rid, hid = self._setup_race()
        self._add(rid, 'time', 10)
        html = self.client.get(f'/results?target=heat:{hid}').get_data(as_text=True)
        table = re.search(r'<table class="results-table">.*?</table>', html, re.S).group(0)
        heads = len(re.findall(r'<th\b', table))
        first_row = re.search(r'<tbody>.*?</tr>', table, re.S).group(0)
        cells = len(re.findall(r'<td\b', first_row))
        self.assertEqual(heads, cells)
        self.assertEqual(heads, 10)  # ITT + штраф

    def test_penalties_page_with_penalty_renders(self):
        rid, hid = self._setup_race()
        self._add(rid, 'time', 10)
        html = self.client.get(f'/penalties?heat={hid}').get_data(as_text=True)
        self.assertIn('+10', html)
        self.assertIn('data-table--cards', html)
        self.assertIn('data-label="Штрафы"', html)
        self.assertIn('Штрафной Спортсмен', html)
        pid = self.conn.execute('SELECT MAX(id) FROM penalties').fetchone()[0]
        edit_html = self.client.get(f'/penalties?heat={hid}&edit={pid}').get_data(as_text=True)
        self.assertIn('Изменить штраф', edit_html)

    def test_penalties_page_and_reasons(self):
        rid, hid = self._setup_race()
        html = self.client.get(f'/penalties?heat={hid}').get_data(as_text=True)
        self.assertIn('Штраф', html)
        self.assertIn('Причины штрафов', html)
        reasons = self.client.get('/penalties/reasons').get_data(as_text=True)
        self.assertIn('Нарушение разметки трассы', reasons)
        self.assertIn('class="data-table"', reasons)
        self.client.post('/penalties/reasons/add', data={'name': 'Новая причина'})
        self.assertIn('Новая причина', self.client.get('/penalties/reasons').get_data(as_text=True))

    def test_penalty_ignored_for_running_race_time(self):
        rid, hid = self._setup_race(status='running')
        self._add(rid, 'time', 5)
        row = self._row(hid, rid)
        self.assertEqual(row['race']['penalty_display'], '+5')
        self.assertIsNone(row['total_display'] if row['total_display'] != '—' else None)

    def test_reasons_are_global_and_seeded(self):
        self.login_admin()
        reasons = self.client.get('/penalties/reasons').get_data(as_text=True)
        for name in ('Срез трассы', 'Опасное вождение', 'Помощь извне'):
            self.assertIn(name, reasons)
