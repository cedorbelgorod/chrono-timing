# -*- coding: utf-8 -*-
"""Массовый финиш: несколько номеров через запятую/точку, шаг 0,1 с."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class MassFinishTest(ChronoTestCase):
    def _setup(self, numbers=(8, 15)):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', 1, 1)
        pid_by_num = {}
        for n in numbers:
            pid_by_num[n] = self.add_participant(n, f'Спортсмен {n}', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, list(pid_by_num.values()))
        start = datetime.now() - timedelta(minutes=5)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running', format = 'itt', min_lap_time = 0 WHERE id = ?",
                              (hid,))
            for n, pid in pid_by_num.items():
                self.conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                    "start_time, status) VALUES (?, ?, ?, 1, 1, ?, 'running')",
                    (pid, cid, hid, _iso(start)))
        self.conn.commit()
        return cid, hid

    def _race_by_number(self, number):
        return self.conn.execute(
            'SELECT r.* FROM races r JOIN participants p ON p.id = r.participant_id '
            'WHERE p.number = ? ORDER BY r.id DESC LIMIT 1', (number,)).fetchone()

    def _laps(self, rid):
        return self.conn.execute(
            'SELECT * FROM laps WHERE race_id = ? ORDER BY lap_number', (rid,)).fetchall()

    def test_mass_finish_two_numbers_step_01(self):
        cid, hid = self._setup((8, 15))
        resp = self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8,15', 'json': '1'})
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertTrue(data['mass'])
        self.assertEqual(data['applied'], [8, 15])

        r8 = self._race_by_number(8)
        r15 = self._race_by_number(15)
        self.assertEqual(r8['status'], 'ok')
        self.assertEqual(r15['status'], 'ok')
        l8 = self._laps(r8['id'])
        l15 = self._laps(r15['id'])
        self.assertEqual(len(l8), 1)
        self.assertEqual(len(l15), 1)
        delta = (datetime.fromisoformat(l15[0]['lap_time'])
                 - datetime.fromisoformat(l8[0]['lap_time'])).total_seconds()
        self.assertAlmostEqual(delta, 0.1, places=2)

    def test_mass_finish_dot_separator(self):
        cid, hid = self._setup((8, 15))
        resp = self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8.15', 'json': '1'})
        self.assertTrue(resp.get_json()['ok'])
        self.assertEqual(self._race_by_number(8)['status'], 'ok')
        self.assertEqual(self._race_by_number(15)['status'], 'ok')

    def test_mass_finish_three_numbers_step_accumulates(self):
        cid, hid = self._setup((8, 15, 20))
        self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8,15,20', 'json': '1'})
        t8 = datetime.fromisoformat(self._laps(self._race_by_number(8)['id'])[0]['lap_time'])
        t15 = datetime.fromisoformat(self._laps(self._race_by_number(15)['id'])[0]['lap_time'])
        t20 = datetime.fromisoformat(self._laps(self._race_by_number(20)['id'])[0]['lap_time'])
        self.assertAlmostEqual((t15 - t8).total_seconds(), 0.1, places=2)
        self.assertAlmostEqual((t20 - t8).total_seconds(), 0.2, places=2)

    def test_mass_finish_journal_has_both(self):
        cid, hid = self._setup((8, 15))
        self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8,15', 'json': '1'})
        html = self.client.get('/logs').get_data(as_text=True)
        self.assertIn('Спортсмен 8', html)
        self.assertIn('Спортсмен 15', html)
        log = self.conn.execute(
            "SELECT COUNT(*) FROM timing_log WHERE action IN ('lap','finish') AND number IN (8, 15)").fetchone()[0]
        self.assertEqual(log, 2)

    def test_invalid_token_applies_nothing(self):
        cid, hid = self._setup((8, 15))
        resp = self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8,x', 'json': '1'})
        data = resp.get_json()
        self.assertFalse(data['ok'])
        self.assertIn('не число', data['message'])
        self.assertEqual(self._race_by_number(8)['status'], 'running')
        self.assertEqual(self._race_by_number(15)['status'], 'running')

    def test_mass_finish_skips_unknown_number(self):
        cid, hid = self._setup((8, 15))
        resp = self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8,999', 'json': '1'})
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['applied'], [8])
        self.assertEqual(data['failed'], [999])
        self.assertEqual(self._race_by_number(8)['status'], 'ok')
        self.assertEqual(self._race_by_number(15)['status'], 'running')

    def test_single_number_still_works(self):
        cid, hid = self._setup((8, 15))
        resp = self.client.post('/manual/action', data={
            'competition_id': cid, 'number': '8', 'json': '1'})
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertFalse(data.get('mass'))
        self.assertEqual(self._race_by_number(8)['status'], 'ok')
        self.assertEqual(self._race_by_number(15)['status'], 'running')

    def test_page_has_mass_hint_and_highlight(self):
        cid, hid = self._setup((8, 15))
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('массовый финиш', html.lower())
        self.assertIn('m-just-finished', html)
        self.assertIn('highlightFinished', html)
        self.assertIn('8,15', html)  # placeholder
