# -*- coding: utf-8 -*-
"""Табло финиша: автоперелистывание групп и настройка интервала."""
from tests.support import ChronoTestCase

from chrono.settings import get_cached_setting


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
