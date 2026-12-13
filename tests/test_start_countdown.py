# -*- coding: utf-8 -*-
"""B12: обратный отсчёт до планового времени группового старта.

Проверяем серверную часть (now_ts, start_at_ts, разметку отсчёта) и наличие
клиентских функций в static/timers.js. Поведение в браузере — в e2e.
"""
import os
import re
import time
from datetime import datetime, timedelta

from tests.support import BASE, ChronoTestCase
from chrono import timing


class StartCountdownServerTest(ChronoTestCase):
    def _mass_heat(self, start_at=None):
        """Групповой старт с двумя участниками; опционально — плановое время."""
        self.login_admin()
        self.set_format('mass')
        cat_a = self.add_category('А', 1, 1)
        cat_b = self.add_category('Б', 1, 2)
        p1 = self.add_participant(5, 'Яковлев Иван', cat_a)
        p2 = self.add_participant(1, 'Абрамов Пётр', cat_b)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2])
        if start_at:
            resp = self.client.post(f'/heats/{hid}/start_at', data={'start_at': start_at})
            self.assertTrue(resp.get_json()['ok'])
        return hid

    def _heat_view(self, hid):
        heats = timing._build_races_heats(self.conn, self.comp['id'])
        return next(h for h in heats if h['id'] == hid)

    # ---------- серверное время ----------
    def test_races_page_has_server_now_ts(self):
        self._mass_heat()
        before = time.time()
        html = self.client.get('/races').get_data(as_text=True)
        after = time.time()
        m = re.search(r'data-now-ts="([0-9.]+)"', html)
        self.assertIsNotNone(m, 'на странице /races нет data-now-ts')
        now_ts = float(m.group(1))
        self.assertLessEqual(before - 10, now_ts)
        self.assertLessEqual(now_ts, after + 10)

    def test_races_data_json_has_now_ts(self):
        self._mass_heat()
        before = time.time()
        resp = self.client.get('/races/data?format=json')
        after = time.time()
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertIsInstance(data['now_ts'], (int, float))
        self.assertLessEqual(before - 10, data['now_ts'])
        self.assertLessEqual(data['now_ts'], after + 10)
        self.assertIn('heat-card', data['html'])

    def test_races_data_default_stays_html(self):
        """Форма ответа по умолчанию не сломана: HTML-фрагмент, не JSON."""
        self._mass_heat()
        resp = self.client.get('/races/data')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('text/html', resp.headers['Content-Type'])
        html = resp.get_data(as_text=True)
        self.assertIn('heat-card', html)
        self.assertTrue(html.lstrip().startswith('<div'))

    # ---------- start_at_ts ----------
    def test_start_at_ts_matches_heat_start_at(self):
        hid = self._mass_heat(start_at='2027-01-02T10:35')
        stored = self.heat(hid)['start_at']
        self.assertTrue(stored)
        view = self._heat_view(hid)
        expected = datetime.fromisoformat(stored).timestamp()
        self.assertAlmostEqual(view['start_at_ts'], expected, places=3)
        self.assertEqual(view['start_at_time'], '10:35:00')

    def test_start_at_ts_none_without_start_at(self):
        hid = self._mass_heat()
        self.assertIsNone(self._heat_view(hid)['start_at_ts'])
        self.assertEqual(self._heat_view(hid)['start_at_time'], '')

    # ---------- разметка ----------
    def test_pending_mass_has_countdown_and_plan_time(self):
        hid = self._mass_heat(start_at='2027-01-02T10:35')
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('data-countdown-ts="', html)
        # абсолютное плановое время выстрела
        self.assertIn('старт в', html)
        self.assertIn('10:35:00', html)
        # кнопка СТАРТ — в том же блоке, что и отсчёт
        block = html[html.index('class="so-countdown"'):html.index('class="so-countdown-hint"')]
        self.assertIn('heat-start-form', block)
        self.assertIn('▶ СТАРТ', block)

    def test_fragment_renders_numeric_countdown_without_flicker(self):
        """now_ts доходит до шаблона и во фрагменте: «—» → числовой отсчёт.

        Иначе при автообновлении каждые 4 с отсчёт на мгновение сбрасывался
        в «—» и мигал на экране судьи.
        """
        hid = self._mass_heat(start_at='2027-01-02T10:35')
        # JSON-фрагмент (его использует refresh() на /races)
        data = self.client.get('/races/data?format=json').get_json()
        self.assertTrue(data['ok'])
        # обычный HTML-фрагмент (другие потребители)
        for fragment in (data['html'], self.client.get('/races/data').get_data(as_text=True)):
            m = re.search(r'data-countdown-ts="[^"]+"[^>]*>([^<]*)</span>', fragment)
            self.assertIsNotNone(m, 'во фрагменте нет блока отсчёта')
            value = m.group(1).strip()
            self.assertNotEqual(value, '—', 'во фрагменте now_ts не дошёл до шаблона')
            self.assertRegex(value, r'^[−+]\d+:\d{2}$')

    def test_pending_mass_without_start_at_shows_hint(self):
        self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('Время старта не задано', html)
        self.assertNotIn('data-countdown-ts', html)

    def test_itt_pending_has_no_countdown(self):
        self.itt_heat(laps=(2, 3))
        html = self.client.get('/races').get_data(as_text=True)
        self.assertNotIn('data-countdown-ts', html)
        self.assertNotIn('Время старта не задано', html)
        self.assertIn('▶ СТАРТ', html)

    # ---------- план / факт ----------
    def _started_page(self, hid):
        self.client.post(f'/heats/{hid}/start', follow_redirects=True)
        self.assertEqual(self.heat(hid)['status'], 'running')
        return self.client.get('/races').get_data(as_text=True)

    def test_plan_fact_after_late_start(self):
        hid = self._mass_heat()
        past = (datetime.now() - timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M')
        resp = self.client.post(f'/heats/{hid}/start_at', data={'start_at': past})
        self.assertTrue(resp.get_json()['ok'])
        html = self._started_page(hid)
        self.assertIn('class="heat-plan-fact"', html)
        self.assertIn('план', html)
        self.assertIn('опоздание', html)

    def test_plan_fact_after_early_start(self):
        hid = self._mass_heat()
        future = (datetime.now() + timedelta(minutes=3)).strftime('%Y-%m-%dT%H:%M')
        resp = self.client.post(f'/heats/{hid}/start_at', data={'start_at': future})
        self.assertTrue(resp.get_json()['ok'])
        html = self._started_page(hid)
        self.assertIn('class="heat-plan-fact"', html)
        self.assertIn('опережение', html)


class StartCountdownTimersJsTest(ChronoTestCase):
    def test_timers_js_has_countdown_api(self):
        path = os.path.join(BASE, 'static', 'timers.js')
        js = open(path, encoding='utf-8').read()
        self.assertIn('tickCountdowns', js)
        self.assertIn('setServerOffset', js)
        self.assertIn('data-countdown-ts', js)
        self.assertIn('fmtCountdown', js)
        # сигнал последних 5 секунд: звук + вибрация
        self.assertIn('navigator.vibrate', js)
        self.assertIn('chrono_vibrate', js)
        self.assertIn('itt_sound', js)
