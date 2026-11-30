# -*- coding: utf-8 -*-
"""T4: правки участника и старта во время гонки."""
from datetime import datetime, timedelta

from tests.scenarios.base import ScenarioTest


class EditDuringRaceTest(ScenarioTest):
    def _row_edit(self, pid, **fields):
        data = {'pid': str(pid), 'number': str(fields.get('number', '')),
                'full_name': fields.get('full_name', ''),
                'gender': fields.get('gender', 'M'),
                'category_id': str(fields.get('category_id', '')),
                'fee_paid': '0'}
        for key in ('city', 'team'):
            if key in fields:
                data[key] = fields[key]
        return self.client.post(
            f"/competitions/{self.comp['id']}/participants/row", data=data)

    def test_rename_and_category_change_while_running(self):
        ev = self.mass_event((1,), laps=1)
        pid = ev.pids[1]
        cat2 = self.add_category('Другая', 1, 2)
        self.start_event(ev)

        resp = self._row_edit(pid, number=1, full_name='Новое Имя',
                              category_id=cat2)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'], resp.get_json())

        finish = self.action(1)
        self.assertTrue(finish['ok'], finish)
        race = self.race_by_number(1)
        self.assertEqual(race['status'], 'ok')
        person = self.conn.execute(
            'SELECT category_id FROM participants WHERE id = ?', (pid,)).fetchone()
        self.assertEqual(person['category_id'], cat2)
        self.assert_consistent(ev.cid)

    def test_edit_start_time_while_running(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        new_start = (datetime.now() - timedelta(minutes=2)).replace(microsecond=0)
        resp = self.client.post(
            f'/heats/{ev.hid}/edit_start',
            data={'start_time': new_start.isoformat()})
        self.assertTrue(resp.get_json()['ok'])
        race = self.race_by_number(1)
        self.assertEqual(datetime.fromisoformat(race['start_time']), new_start)
        self.assertTrue(self.action(1)['ok'])
        self.assert_consistent(ev.cid)

    def test_delete_participant_with_lap_removes_race_and_laps(self):
        ev = self.mass_event((1, 2), laps=2)
        pid = ev.pids[1]
        self.start_event(ev)
        self.assertTrue(self.action(1)['ok'])
        self.assertEqual(len(self.laps_by_number(1)), 1)

        resp = self.client.post(f'/participants/{pid}/delete')
        self.assertIn(resp.status_code, (200, 302))
        race = self.race_by_number(1)
        self.assertIsNone(race)
        self.assertEqual(len(self.laps_by_number(1)), 0)
        self.assert_consistent(ev.cid)
