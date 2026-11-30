# -*- coding: utf-8 -*-
"""T5: правки после гонки, удаление круга и отмена финиша."""
from tests.scenarios.base import ScenarioTest


class EditAfterRaceTest(ScenarioTest):
    def test_delete_last_lap_reopens_finished_race_and_heat(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        self.assertTrue(self.action(1)['ok'])
        self.assertEqual(self.heat(ev.hid)['status'], 'finished')
        lap = self.laps_by_number(1)[0]

        resp = self.client.post(f"/laps/{lap['id']}/delete")
        self.assertIn(resp.status_code, (200, 302))
        race = self.race_by_number(1)
        self.assertEqual(race['status'], 'running')
        self.assertIsNone(race['finish_time'])
        self.assertEqual(self.heat(ev.hid)['status'], 'running')
        self.assertEqual(len(self.laps_by_number(1)), 0)

        self.assertTrue(self.action(1)['ok'])
        self.assertEqual(self.race_by_number(1)['status'], 'ok')

    def test_per_race_undo_removes_finish(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        self.assertTrue(self.action(1)['ok'])
        race = self.race_by_number(1)
        resp = self.client.post(f"/manual/race/{race['id']}/undo")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'], resp.get_json())
        race = self.race_by_number(1)
        self.assertEqual(race['status'], 'running')
        self.assertIsNone(race['finish_time'])

    def test_recalc_after_finish_is_stable(self):
        ev = self.mass_event((1, 2), laps=1)
        self.start_event(ev)
        self.finish_all((1, 2), laps=1)
        self.client.get(f'/results?cid={ev.cid}')  # съедаем flash от запуска
        first = self.client.get(f'/results?cid={ev.cid}').get_data(as_text=True)
        second = self.client.get(f'/results?cid={ev.cid}').get_data(as_text=True)
        self.assertEqual(first, second)
        self.assert_consistent(ev.cid)
