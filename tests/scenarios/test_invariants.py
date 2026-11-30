# -*- coding: utf-8 -*-
"""T11: инварианты данных на каждом этапе гонки."""
from tests.scenarios.base import ScenarioTest


class InvariantsTest(ScenarioTest):
    def test_invariants_hold_after_each_stage(self):
        ev = self.mass_event((1, 2), laps=2)
        self.assert_consistent(ev.cid)

        self.start_event(ev)
        self.assert_consistent(ev.cid)

        self.assertTrue(self.action(1)['ok'])
        self.assert_consistent(ev.cid)

        self.finish_all((1,), laps=1)   # у №1 уже был один круг
        self.finish_all((2,), laps=2)
        self.assert_consistent(ev.cid)
        self.assertEqual(self.heat(ev.hid)['status'], 'finished')
