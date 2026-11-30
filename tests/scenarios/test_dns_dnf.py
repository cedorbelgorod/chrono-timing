# -*- coding: utf-8 -*-
"""T6: DNS/DNF и переходы статусов."""
from tests.scenarios.base import ScenarioTest


class DnsDnfTest(ScenarioTest):
    def test_dns_before_start_and_undns(self):
        ev = self.mass_event((1, 2), laps=1)
        pid = ev.pids[2]
        resp = self.client.post(f'/heats/{ev.hid}/set_dns', data={'pid': str(pid)})
        self.assertTrue(resp.get_json()['ok'])
        self.assertIsNone(self.race_by_number(2))
        row = self.conn.execute(
            'SELECT status FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (ev.hid, pid)).fetchone()
        self.assertEqual(row['status'], 'dns')

        resp = self.client.post(f'/heats/{ev.hid}/undns', data={'pid': str(pid)})
        self.assertTrue(resp.get_json()['ok'])
        self.start_event(ev)
        self.assertIsNotNone(self.race_by_number(2))
        self.finish_all((1, 2), laps=1)
        self.assert_consistent(ev.cid)

    def test_dnf_during_race(self):
        ev = self.mass_event((1, 2), laps=1)
        self.start_event(ev)
        race = self.race_by_number(1)
        resp = self.client.post(f"/manual/race/{race['id']}/dnf")
        self.assertTrue(resp.get_json()['ok'])
        self.assertEqual(self.race_by_number(1)['status'], 'dnf')
        self.assertTrue(self.action(2)['ok'])
        self.assertEqual(self.heat(ev.hid)['status'], 'finished')
        self.assert_consistent(ev.cid)

    def test_mark_dnf_after_finish_and_undnf(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        self.assertTrue(self.action(1)['ok'])
        race = self.race_by_number(1)
        resp = self.client.post(f'/heats/{ev.hid}/mark_dnf',
                                data={'dnf_race_ids': str(race['id'])})
        self.assertIn(resp.status_code, (200, 302))
        self.assertEqual(self.race_by_number(1)['status'], 'dnf')

        resp = self.client.post(f"/races/{race['id']}/undnf")
        self.assertIn(resp.status_code, (200, 302))
        self.assertIn(self.race_by_number(1)['status'], ('ok', 'lapped'))
        self.assert_consistent(ev.cid)

    def test_itt_skip_creates_dns(self):
        ev = self.itt_event(laps=(1, 1))
        self.board('begin')
        skip = self.board('skip').get_json()
        self.assertTrue(skip['ok'], skip)
        dns = self.race_row(ev.pids[1])
        self.assertEqual(dns['status'], 'dns')

        self.board('start')
        self.assertTrue(self.action(2)['ok'])
        self.assertEqual(self.race_row(ev.pids[2])['status'], 'ok')
        self.assert_consistent(ev.cid)
