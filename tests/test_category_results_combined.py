# -*- coding: utf-8 -*-
"""Регресс C9: протокол «по категории» объединяет ВСЕ старты категории.

После разделения группы одна категория живёт в двух стартах. Раньше брался только
последний (ORDER BY h.id DESC LIMIT 1) — участники первого старта пропадали.
"""
from tests.support import ChronoTestCase
from chrono.results_helpers import _prepare_results_data


class CategoryResultsCombinedTest(ChronoTestCase):
    def _setup_two_heats(self):
        self.login_admin()
        cat = self.add_category('Элита', 2, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        h1 = self.add_heat(1, 'mass')
        h2 = self.add_heat(2, 'mass')
        with self.conn:
            for hid in (h1, h2):
                self.conn.execute('INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?)', (hid, cat))
            self.conn.execute("INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, 'active')", (h1, p1))
            self.conn.execute("INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, 'active')", (h2, p2))
            for hid, pid in ((h1, p1), (h2, p2)):
                self.conn.execute(
                    "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, finish_time, status) "
                    "VALUES (?, ?, ?, 2, 2, '2026-12-13T10:00:00', '2026-12-13T10:20:00', 'ok')",
                    (pid, self.comp['id'], hid))
            self.conn.execute("UPDATE heats SET status='finished' WHERE id IN (?, ?)", (h1, h2))
        return cat, p1, p2

    def test_category_results_include_both_heats(self):
        cat, p1, p2 = self._setup_two_heats()
        comp, heats, categories, details, info, sh, sc = _prepare_results_data(
            self.conn, self.comp['id'], 'cat:%s' % cat)
        numbers = set()
        for block in details:
            for row in block['rows']:
                numbers.add(row['race']['number'])
        self.assertIn(1, numbers, 'участник первого старта пропал')
        self.assertIn(2, numbers, 'участник второго старта пропал')

    def test_single_heat_category_still_works(self):
        self.login_admin()
        cat = self.add_category('Одиночная', 1, 1)
        p = self.add_participant(7, 'Один', cat)
        h = self.add_heat(1, 'mass')
        with self.conn:
            self.conn.execute('INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?)', (h, cat))
            self.conn.execute("INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, 'active')", (h, p))
            self.conn.execute(
                "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, finish_time, status) "
                "VALUES (?, ?, ?, 1, 1, '2026-12-13T10:00:00', '2026-12-13T10:10:00', 'ok')",
                (p, self.comp['id'], h))
            self.conn.execute("UPDATE heats SET status='finished' WHERE id=?", (h,))
        comp, heats, categories, details, info, sh, sc = _prepare_results_data(
            self.conn, self.comp['id'], 'cat:%s' % cat)
        numbers = {row['race']['number'] for block in details for row in block['rows']}
        self.assertIn(7, numbers)
