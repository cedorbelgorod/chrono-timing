# -*- coding: utf-8 -*-
"""Задача C (1.8.1): единый шаблон округления таймеров static/timers.js."""
import os

from tests.support import ChronoTestCase, BASE


class TimersUnifiedTest(ChronoTestCase):
    def test_timers_js_exists_and_uses_round(self):
        path = os.path.join(BASE, 'static', 'timers.js')
        self.assertTrue(os.path.exists(path))
        js = open(path, encoding='utf-8').read()
        self.assertIn('window.ChronoTimers', js)
        self.assertIn('fmtElapsedMs', js)
        self.assertIn('fmtElapsedSecs', js)
        self.assertIn('tickAll', js)
        self.assertIn('Math.round(ms / 1000)', js)
        self.assertNotIn('Math.floor(ms / 1000)', js)

    def test_base_includes_timers_js(self):
        self.login_admin()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('timers.js', html)

    def test_finish_screen_includes_timers_js(self):
        self.login_admin()
        html = self.client.get('/finish-screen').get_data(as_text=True)
        self.assertIn('timers.js', html)
        # анти-мигание сохранено
        self.assertIn('timerState', html)
        self.assertIn('performance.now()', html)
        self.assertIn('ChronoTimers.fmtElapsedMs', html)

    def test_no_local_floor_fmt_in_races_dashboard(self):
        self.login_admin()
        for url in ('/races', '/dashboard'):
            html = self.client.get(url).get_data(as_text=True)
            self.assertNotIn('Math.floor(ms / 1000)', html, url)
            self.assertIn('ChronoTimers.tickAll', html, url)

    def test_manual_uses_chrono_timers(self):
        self.login_admin()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('ChronoTimers.fmtElapsedSecs', html)
        self.assertNotIn('Math.max(0, Math.floor(secs))', html)

    def test_server_format_secs_matches_round(self):
        from chrono.utils import format_secs
        self.assertEqual(format_secs(260.6), '00:04:21')
        self.assertEqual(format_secs(260.4), '00:04:20')
        self.assertEqual(format_secs(-5), '00:00:00')
