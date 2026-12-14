# -*- coding: utf-8 -*-
"""Задача D (1.8.1): живой фильтр источников журнала + аудит селектов."""
from tests.support import ChronoTestCase


class LogsSourceFilterTest(ChronoTestCase):
    def _seed_logs(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        # manual-запись: старт через табло
        self.board('begin')
        self.board('start')
        # races-запись: DNS до старта во втором старте
        hid2 = self.add_heat(2, 'itt')
        self.add_to_heat(hid2, [p2])
        resp = self.client.post(f'/heats/{hid2}/set_dns', data={'pid': str(p2)})
        self.assertTrue(resp.get_json()['ok'])
        return hid, hid2

    def test_sources_list_contains_manual_and_races(self):
        self._seed_logs()
        html = self.client.get('/logs').get_data(as_text=True)
        self.assertIn('<option value="manual"', html)
        self.assertIn('<option value="races"', html)
        self.assertIn('Ручной', html)
        self.assertIn('Старты', html)

    def test_filter_races_returns_only_races(self):
        self._seed_logs()
        html = self.client.get('/logs?source=races').get_data(as_text=True)
        self.assertIn('DNS (до старта)', html)
        self.assertNotIn('>круг<', html)
        # все строки таблицы — источник «старты»
        rows = self.conn.execute(
            "SELECT * FROM timing_log WHERE competition_id = ? AND source = 'races'",
            (self.comp['id'],)).fetchall()
        self.assertTrue(rows)
        total = self.conn.execute(
            "SELECT COUNT(*) FROM timing_log WHERE competition_id = ?",
            (self.comp['id'],)).fetchone()[0]
        self.assertLess(len(rows), total)

    def test_filter_manual_returns_only_manual(self):
        self._seed_logs()
        html = self.client.get('/logs?source=manual').get_data(as_text=True)
        self.assertNotIn('DNS (до старта)', html)

    def test_unknown_source_ignored(self):
        self._seed_logs()
        all_html = self.client.get('/logs').get_data(as_text=True)
        bad_html = self.client.get('/logs?source=nonexistent').get_data(as_text=True)
        # неизвестный источник не фильтрует (не входит в список реальных)
        import re
        def total(html):
            m = re.search(r'Всего записей: <b>(\d+)</b>', html)
            return int(m.group(1)) if m else -1
        self.assertEqual(total(all_html), total(bad_html))

    def test_reset_link_present_with_source(self):
        self._seed_logs()
        html = self.client.get('/logs?source=races').get_data(as_text=True)
        self.assertIn('Сбросить', html)

    def test_source_badge_labels(self):
        self._seed_logs()
        html = self.client.get('/logs').get_data(as_text=True)
        # источники теперь единый .badge с модификаторами (src-* удалены)
        self.assertIn('badge--warn', html)
        self.assertIn('старты', html)
        self.assertIn('badge--info', html)
        self.assertIn('ручной', html)
