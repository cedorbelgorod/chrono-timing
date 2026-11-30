# -*- coding: utf-8 -*-
"""T1/T2: каркас и полный жизненный цикл групповой гонки."""
from tests.scenarios.base import ScenarioTest


class LifecycleTest(ScenarioTest):
    def test_factory_builds_full_mass_event(self):
        ev = self.mass_event((1, 2, 3), laps=2)
        self.assertEqual(self.heat(ev.hid)['status'], 'pending')
        self.assertEqual(len(ev.pids), 3)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM heat_participants WHERE heat_id = ?', (ev.hid,)).fetchone()[0], 3)

    def test_full_mass_race_to_results(self):
        ev = self.mass_event((1, 2, 3), laps=2)
        self.start_event(ev)
        self.assertEqual(self.heat(ev.hid)['status'], 'running')

        self.finish_all((1, 2, 3), laps=2)

        for n in (1, 2, 3):
            race = self.race_by_number(n)
            self.assertEqual(race['status'], 'ok')
            self.assertEqual(len(self.laps_by_number(n)), 2)
            self.assertTrue(race['finish_time'])
        self.assertEqual(self.heat(ev.hid)['status'], 'finished')

        results = self.client.get(f'/results?cid={ev.cid}')
        self.assertEqual(results.status_code, 200)
        self.assertIn('Гонщик 1', results.get_data(as_text=True))

        protocol = self.client.get(f'/protocol?cid={ev.cid}')
        self.assertEqual(protocol.status_code, 200)

        export = self.client.get(f'/results/export?cid={ev.cid}&target=heat:{ev.hid}')
        self.assertEqual(export.status_code, 200)
        self.assertEqual(self.assert_consistent(ev.cid), None)
