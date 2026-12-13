# -*- coding: utf-8 -*-
"""T13–T15: корректность отображения результатов, табло и публичных страниц."""
import io
from datetime import datetime, timedelta

from openpyxl import load_workbook

from tests.scenarios.base import ScenarioTest


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class DisplayTest(ScenarioTest):
    def _seeded_itt(self, running=False):
        self.login_admin()
        self.set_format('itt')
        cid = self.comp['id']
        cat = self.add_category('Юноши', 2, 1)
        p1 = self.add_participant(1, 'Первый Гонщик', cat)
        p2 = self.add_participant(2, 'Второй Гонщик', cat)
        hid = self.add_heat(1, 'itt')
        self.add_to_heat(hid, [p1, p2])
        start = datetime(2026, 11, 30, 10, 0, 0)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = ? WHERE id = ?",
                              ('running' if running else 'finished', hid))
            r1 = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, finish_time, status) VALUES (?, ?, ?, 2, 2, ?, ?, ?)",
                (p1, cid, hid, _iso(start),
                 None if running else _iso(start + timedelta(minutes=2)),
                 'running' if running else 'ok')).lastrowid
            for n, sec in ((1, 60), (2, 120)):
                if n == 2 and running:
                    break
                self.conn.execute(
                    'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                    (r1, n, _iso(start + timedelta(seconds=sec))))
            r2 = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, finish_time, status) VALUES (?, ?, ?, 2, 2, ?, ?, ?)",
                (p2, cid, hid, _iso(start),
                 None if running else _iso(start + timedelta(minutes=3)),
                 'running' if running else 'ok')).lastrowid
            for n, sec in ((1, 90), (2, 180)):
                if n == 2 and running:
                    break
                self.conn.execute(
                    'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                    (r2, n, _iso(start + timedelta(seconds=sec))))
        return cid, hid, p1, p2

    def test_results_html_places_times_gaps(self):
        cid, hid, _p1, _p2 = self._seeded_itt()
        html = self.client.get(f'/results?cid={cid}&target=heat:{hid}').get_data(as_text=True)
        self.assertIn('Первый Гонщик', html)
        self.assertIn('Второй Гонщик', html)
        self.assertIn('02:00', html)
        self.assertIn('03:00', html)
        self.assertIn('+01:00', html)
        self.assertIn('2 / 2', html)

    def test_results_export_values(self):
        cid, hid, _p1, _p2 = self._seeded_itt()
        resp = self.client.get(f'/results/export?cid={cid}&target=heat:{hid}')
        self.assertEqual(resp.status_code, 200)
        ws = load_workbook(io.BytesIO(resp.data)).active
        rows = list(ws.iter_rows(values_only=True))
        flat = [str(c) for row in rows for c in row if c is not None]
        self.assertIn('Первый Гонщик', flat)
        self.assertIn('02:00', flat)

    def test_finish_board_rows_laps_statuses(self):
        cid, hid, _p1, _p2 = self._seeded_itt(running=True)
        with self.conn:
            r2 = self.conn.execute(
                'SELECT id FROM races WHERE participant_id = ?', (_p2,)).fetchone()['id']
            self.conn.execute("UPDATE races SET status = 'dnf' WHERE id = ?", (r2,))
        html = self.client.get('/finish-screen/data').get_data(as_text=True)
        self.assertIn('Первый Гонщик', html)
        self.assertIn('Второй Гонщик', html)
        self.assertIn('1 / 2', html)
        self.assertIn('title="Последний круг"', html)
        self.assertIn('00:01:00', html)
        self.assertIn('DNF', html)
        self.assertIn('Ожидание', html)
        self.assertTrue('через ' in html or 'сейчас' in html, html)

    def test_public_results_and_live_match_admin(self):
        cid, hid, _p1, _p2 = self._seeded_itt()
        admin = self.client.get(f'/results?cid={cid}&target=heat:{hid}').get_data(as_text=True)
        public = self.public_client().get(
            f'/p/{self.comp["slug"]}/results?target=heat:{hid}').get_data(as_text=True)
        for text in ('Первый Гонщик', '02:00', '03:00'):
            self.assertIn(text, admin)
            self.assertIn(text, public)

        live = self.public_client().get(
            f'/p/{self.comp["slug"]}/live/data').get_data(as_text=True)
        self.assertIn('Первый Гонщик', live)
        self.assertIn('2 / 2', live)
