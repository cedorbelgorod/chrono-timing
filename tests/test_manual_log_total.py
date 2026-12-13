# -*- coding: utf-8 -*-
"""Регресс: счётчик «В журнале» показывает реальное число записей, а не обрезанные 12.

Сессионный список «Последние отметки» ограничен LOG_SIZE=12, но счётчик должен
расти по мере отметок (читает timing_log). Баг: всегда показывал 12.
"""
import re

from tests.support import ChronoTestCase


class ManualLogTotalTest(ChronoTestCase):
    def _seed_log(self, n):
        with self.conn:
            for i in range(n):
                self.conn.execute(
                    'INSERT INTO timing_log (created_at, competition_id, source, action, ok, number) '
                    "VALUES (?, ?, 'manual', 'lap', 1, ?)",
                    (f'2026-12-13T10:00:{i % 60:02d}', self.comp['id'], str(i + 1)))

    def _counter(self, html):
        m = re.search(r'<span>В журнале</span><b>(\d+)</b>', html)
        self.assertIsNotNone(m, 'счётчик «В журнале» не найден')
        return int(m.group(1))

    def test_counter_shows_real_total_above_cap(self):
        self.login_admin()
        self._seed_log(15)
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertEqual(self._counter(html), 15)

    def test_fragment_counter_shows_real_total(self):
        self.login_admin()
        self._seed_log(20)
        html = self.client.get('/manual/active?cid=%s' % self.comp['id']).get_data(as_text=True)
        self.assertEqual(self._counter(html), 20)

    def test_counter_zero_when_empty(self):
        self.login_admin()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertEqual(self._counter(html), 0)

    def test_counter_grows_with_marks(self):
        self.login_admin()
        self._seed_log(5)
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertEqual(self._counter(html), 5)
        self._seed_log(9)  # ещё 9 → всего 14 (>12)
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertEqual(self._counter(html), 14)
