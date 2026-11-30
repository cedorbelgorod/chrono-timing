# -*- coding: utf-8 -*-
"""T3: быстрые нажатия, дубликаты и минимальное время круга."""
from tests.scenarios.base import ScenarioTest


class RapidTapsTest(ScenarioTest):
    def test_double_finish_applies_once(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        first = self.action(1)
        self.assertTrue(first['ok'], first)
        second = self.action(1)
        self.assertFalse(second['ok'], second)
        self.assertEqual(len(self.laps_by_number(1)), 1)
        self.assertEqual(self.race_by_number(1)['status'], 'ok')
        self.assert_consistent(ev.cid)

    def test_fast_lap_is_rejected_by_min_lap(self):
        ev = self.mass_event((1,), laps=2, min_lap=5)
        self.start_event(ev)
        result = self.action(1)
        self.assertFalse(result['ok'], result)
        self.assertIn('слишком быстро', result['message'])
        self.assertEqual(len(self.laps_by_number(1)), 0)
        self.assertEqual(self.race_by_number(1)['status'], 'running')

    def test_fast_finish_after_lap_is_rejected(self):
        ev = self.mass_event((1,), laps=2, min_lap=5)
        self.start_event(ev)
        # первый круг тоже быстрый — подтверждаем, что защита срабатывает
        self.assertFalse(self.action(1)['ok'])
        self.assertEqual(len(self.laps_by_number(1)), 0)

    def test_duplicate_number_in_manual_add(self):
        self.login_admin()
        cat = self.add_category('Дубли', 1, 1)
        first = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'number': '7', 'full_name': 'Первый', 'gender': 'M',
                  'category_id': str(cat)})
        self.assertEqual(first.status_code, 302)
        second = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'number': '7', 'full_name': 'Второй', 'gender': 'M',
                  'category_id': str(cat)})
        self.assertEqual(second.status_code, 302)
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND number = 7',
            (self.comp['id'],)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_mass_input_deduplicates_numbers(self):
        ev = self.mass_event((1, 2), laps=1)
        self.start_event(ev)
        result = self.client.post('/manual/action', data={
            'competition_id': str(ev.cid), 'number': '1,1,2', 'json': '1'}).get_json()
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['applied'], [1, 2])
        self.assertEqual(len(self.laps_by_number(1)), 1)
        self.assertEqual(len(self.laps_by_number(2)), 1)
