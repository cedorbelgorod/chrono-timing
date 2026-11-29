# -*- coding: utf-8 -*-
"""Табло финиша: автоперелистывание групп и настройка интервала."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase

from chrono.settings import get_cached_setting
from chrono.utils import _fmt_eta_10


class BoardPagingTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()

    def _save(self, value):
        return self.client.post('/competition/board',
                                data={'board_page_seconds': value},
                                headers={'X-Requested-With': 'fetch'})

    def test_default_seconds_on_finish_screen(self):
        html = self.client.get('/finish-screen').get_data(as_text=True)
        self.assertIn('PAGE_SECONDS = 10', html)
        self.assertIn('applyPage', html)
        self.assertIn('nextPage', html)

    def test_page_badge_present(self):
        html = self.client.get('/finish-screen').get_data(as_text=True)
        self.assertIn('id="fs-page"', html)
        self.assertIn('экран ', html)
        self.assertIn(' из ', html)

    def test_eta_rounds_to_ten_seconds(self):
        self.assertEqual(_fmt_eta_10(5), 'сейчас')
        self.assertEqual(_fmt_eta_10(10), 'сейчас')
        self.assertEqual(_fmt_eta_10(10.5), '20 с')
        self.assertEqual(_fmt_eta_10(19), '20 с')
        self.assertEqual(_fmt_eta_10(21), '30 с')
        self.assertEqual(_fmt_eta_10(61), '1:10')

    def test_eta_shown_only_after_first_lap(self):
        cid = self.comp['id']
        cat = self.add_category('Категория', 2, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(seconds=60)
        lap = datetime.now() - timedelta(seconds=5)
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET status = 'running', format = 'itt', min_lap_time = 0 WHERE id = ?",
                (hid,))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status) VALUES (?, ?, ?, ?, ?, ?, 'running')",
                (pid, cid, hid, 2, 2, start.isoformat(timespec='seconds')))
            rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
            self.conn.execute(
                'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, 1, ?)',
                (rid, lap.isoformat(timespec='seconds')))
        html = self.client.get('/finish-screen/data').get_data(as_text=True)
        self.assertIn('Ожидание', html)
        self.assertIn('через ', html)

    def test_qr_removed_from_board_header(self):
        html = self.client.get('/finish-screen').get_data(as_text=True)
        self.assertNotIn('fs-qr', html)
        self.assertNotIn('Текущие<br>результаты', html)

    def test_seconds_saved_and_used(self):
        resp = self._save('7')
        self.assertEqual(resp.get_json()['ok'], True)
        self.assertEqual(get_cached_setting('board_page_seconds', '10'), '7')
        html = self.client.get('/finish-screen').get_data(as_text=True)
        self.assertIn('PAGE_SECONDS = 7', html)

    def test_seconds_clamped(self):
        self._save('1')
        self.assertEqual(get_cached_setting('board_page_seconds', '10'), '3')
        self._save('999')
        self.assertEqual(get_cached_setting('board_page_seconds', '10'), '120')

    def test_settings_page_has_input(self):
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertIn('name="board_page_seconds"', html)
        self.assertIn('board-status', html)
