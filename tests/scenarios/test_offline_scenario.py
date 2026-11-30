# -*- coding: utf-8 -*-
"""T8: офлайн-очередь в связке с полным стартом."""
from datetime import datetime, timedelta

from tests.scenarios.base import ScenarioTest


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class OfflineScenarioTest(ScenarioTest):
    def _event(self, uuid, raw, base, competition_id=None):
        event = {
            'uuid': uuid, 'raw_input': raw, 'created_at': _iso(base),
            'mono_ms': 5000,
            'anchor': {'server_time': _iso(base), 'mono_ms': 5000},
        }
        if competition_id is not None:
            event['competition_id'] = str(competition_id)
        return event

    def _sync(self, events, device='scenario-device'):
        return self.client.post('/api/offline/sync',
                                json={'device_id': device, 'events': events})

    def _start_with_base(self, ev):
        self.start_event(ev)
        base = datetime.now() - timedelta(seconds=120)
        with self.conn:
            self.conn.execute(
                'UPDATE races SET start_time = ? WHERE heat_id = ? AND status != ?',
                (_iso(base), ev.hid, 'dns'))
        return base

    def test_batch_sync_keeps_order_and_finishes(self):
        ev = self.mass_event((1, 2), laps=2)
        base = self._start_with_base(ev)
        result = self._sync([
            self._event('s1', '1', base),
            self._event('s2', '2', base + timedelta(seconds=1)),
            self._event('s3', '1', base + timedelta(seconds=2)),
            self._event('s4', '2', base + timedelta(seconds=3)),
        ]).get_json()
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['applied'], 4)
        self.assertEqual(len(self.laps_by_number(1)), 2)
        self.assertEqual(len(self.laps_by_number(2)), 2)
        self.assertEqual(self.race_by_number(1)['status'], 'ok')
        self.assertEqual(self.heat(ev.hid)['status'], 'finished')
        self.assert_consistent(ev.cid)

    def test_duplicate_uuid_is_idempotent(self):
        ev = self.mass_event((1,), laps=1)
        base = self._start_with_base(ev)
        event = self._event('dup-1', '1', base)
        first = self._sync([event]).get_json()
        second = self._sync([event]).get_json()
        self.assertEqual(first['applied'], 1)
        self.assertEqual(second['applied'], 0)
        self.assertEqual(second['results'][0]['status'], 'duplicate')
        self.assertEqual(len(self.laps_by_number(1)), 1)

    def test_foreign_competition_and_fast_mark_are_conflicts(self):
        ev = self.mass_event((1,), laps=1, min_lap=5)
        base = self._start_with_base(ev)
        foreign = self._event('foreign-1', '1', base, competition_id=999)
        fast = self._event('fast-1', '1', base + timedelta(seconds=2))
        result = self._sync([foreign, fast]).get_json()
        self.assertEqual(result['applied'], 0)
        self.assertEqual(result['conflicts'], 2)
        self.assertEqual(len(self.laps_by_number(1)), 0)
