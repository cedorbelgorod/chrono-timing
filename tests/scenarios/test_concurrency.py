# -*- coding: utf-8 -*-
"""T9: одновременные действия двух судей."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests.scenarios.base import ScenarioTest
from tests.support import chrono


class ConcurrencyTest(ScenarioTest):
    def _second_client(self):
        client = chrono.app.test_client()
        client.get('/c/' + self.comp['slug'])
        resp = client.post('/login', data={'username': 'admin', 'password': 'admin'})
        self.assertIn(resp.status_code, (200, 302))
        return client

    def _post_action(self, client, cid, number):
        return client.post('/manual/action', data={
            'competition_id': str(cid), 'number': str(number), 'json': '1'})

    def test_two_judges_finish_same_number_once(self):
        ev = self.mass_event((1,), laps=1)
        self.start_event(ev)
        other = self._second_client()
        barrier = Barrier(2)

        def hit(client):
            barrier.wait()
            return self._post_action(client, ev.cid, 1).get_json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(hit, (self.client, other)))

        applied = [r for r in results if r.get('ok')]
        self.assertEqual(len(applied), 1, results)
        self.assertEqual(len(self.laps_by_number(1)), 1)
        self.assert_consistent(ev.cid)

    def test_two_judges_finish_different_numbers(self):
        ev = self.mass_event((1, 2), laps=1)
        self.start_event(ev)
        other = self._second_client()
        barrier = Barrier(2)

        def hit(pair):
            client, number = pair
            barrier.wait()
            return self._post_action(client, ev.cid, number).get_json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(hit, ((self.client, 1), (other, 2))))

        self.assertTrue(all(r.get('ok') for r in results), results)
        self.assertEqual(len(self.laps_by_number(1)), 1)
        self.assertEqual(len(self.laps_by_number(2)), 1)
        self.assert_consistent(ev.cid)
