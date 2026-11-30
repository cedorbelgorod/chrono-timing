# -*- coding: utf-8 -*-
"""Общие помощники сценарных e2e-тестов."""
from types import SimpleNamespace

from tests.support import ChronoTestCase


class ScenarioTest(ChronoTestCase):
    """Полное соревнование + действия через реальные HTTP-маршруты."""

    def mass_event(self, numbers=(1, 2, 3), laps=1, min_lap=0, finish_on_leader=0):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Сценарий', laps, 1)
        pids = {n: self.add_participant(n, f'Гонщик {n}', cat) for n in numbers}
        hid = self.add_heat(1, 'mass', min_lap=min_lap,
                            finish_on_leader=finish_on_leader)
        self.add_to_heat(hid, list(pids.values()))
        return SimpleNamespace(cid=self.comp['id'], hid=hid, pids=pids, numbers=list(numbers))

    def itt_event(self, laps=(2, 2)):
        hid, p1, p2 = self.itt_heat(laps=laps)
        return SimpleNamespace(cid=self.comp['id'], hid=hid, pids={1: p1, 2: p2},
                               numbers=[1, 2])

    def start_event(self, event):
        resp = self.client.post(f'/heats/{event.hid}/start')
        self.assertEqual(resp.status_code, 302)
        return resp

    def race_by_number(self, number):
        return self.conn.execute(
            'SELECT r.* FROM races r JOIN participants p ON p.id = r.participant_id '
            'WHERE p.number = ? ORDER BY r.id DESC LIMIT 1', (number,)).fetchone()

    def laps_by_number(self, number):
        return self.conn.execute(
            'SELECT l.* FROM laps l JOIN races r ON r.id = l.race_id '
            'JOIN participants p ON p.id = r.participant_id '
            'WHERE p.number = ? ORDER BY l.lap_number', (number,)).fetchall()

    def action(self, number):
        return self.lap(number)

    def finish_all(self, numbers, laps=1):
        for n in numbers:
            for _ in range(laps):
                result = self.action(n)
                self.assertTrue(result['ok'], result)

    def assert_consistent(self, cid=None):
        from tests.scenarios.invariants import assert_consistent
        assert_consistent(self, cid or self.comp['id'])
