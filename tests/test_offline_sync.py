# -*- coding: utf-8 -*-
"""Офлайн-синхронизация: применение отметок, идемпотентность, время."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class OfflineSyncTest(ChronoTestCase):
    def _setup(self, numbers=(7,), laps=1):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', laps, 1)
        pids = [self.add_participant(n, f'Спортсмен {n}', cat) for n in numbers]
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, pids)
        start = datetime.now() - timedelta(minutes=5)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running', format = 'itt', min_lap_time = 0 WHERE id = ?",
                              (hid,))
            for pid in pids:
                self.conn.execute(
                    'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                    "start_time, status) VALUES (?, ?, ?, ?, ?, ?, 'running')",
                    (pid, cid, hid, laps, laps, _iso(start)))
        self.conn.commit()
        return cid, hid

    def _event(self, uuid, raw, base, mono=5000, anchor_mono=5000, anchored=True):
        event = {'uuid': uuid, 'raw_input': raw, 'created_at': _iso(base)}
        if anchored:
            event['anchor'] = {'server_time': _iso(base), 'mono_ms': anchor_mono}
            event['mono_ms'] = mono
        return event

    def _sync(self, events, device='test-device'):
        return self.client.post('/api/offline/sync',
                                json={'device_id': device, 'events': events})

    def _laps(self, number):
        return self.conn.execute(
            'SELECT l.* FROM laps l JOIN races r ON r.id = l.race_id '
            'JOIN participants p ON p.id = r.participant_id WHERE p.number = ? '
            'ORDER BY l.lap_number', (number,)).fetchall()

    def test_applies_event_with_anchor_time(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=120)
        resp = self._sync([self._event('u1', '7', base, mono=7000, anchor_mono=5000)])
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data['applied'], 1)
        self.assertEqual(data['results'][0]['status'], 'applied')
        laps = self._laps(7)
        self.assertEqual(len(laps), 1)
        self.assertEqual(laps[0]['lap_time'], _iso(base + timedelta(seconds=2)))

    def test_duplicate_is_idempotent(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=120)
        event = self._event('u2', '7', base)
        self.assertEqual(self._sync([event]).get_json()['applied'], 1)
        second = self._sync([event]).get_json()
        self.assertEqual(second['applied'], 0)
        self.assertEqual(second['results'][0]['status'], 'duplicate')
        self.assertEqual(len(self._laps(7)), 1)

    def test_duplicate_mark_with_new_uuid_is_not_conflict(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=120)
        first = self._event('dup-a', '7', base)
        second = self._event('dup-b', '7', base + timedelta(seconds=1))
        self.assertEqual(self._sync([first]).get_json()['applied'], 1)
        data = self._sync([second]).get_json()
        self.assertEqual(data['applied'], 0)
        self.assertEqual(data['conflicts'], 0)
        self.assertEqual(data['results'][0]['status'], 'duplicate')
        self.assertEqual(len(self._laps(7)), 1)

    def test_mass_event_has_01_spacing(self):
        cid, hid = self._setup((7, 8))
        base = datetime.now() - timedelta(seconds=120)
        data = self._sync([self._event('u3', '7,8', base)]).get_json()
        self.assertEqual(data['applied'], 1)
        t7 = datetime.fromisoformat(self._laps(7)[0]['lap_time'])
        t8 = datetime.fromisoformat(self._laps(8)[0]['lap_time'])
        self.assertAlmostEqual((t8 - t7).total_seconds(), 0.1, places=2)

    def test_wall_clock_fallback_without_anchor(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=90)
        event = self._event('u4', '7', base, anchored=False)
        self.assertEqual(self._sync([event]).get_json()['applied'], 1)
        self.assertEqual(self._laps(7)[0]['lap_time'], _iso(base))

    def test_unknown_number_is_conflict(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=120)
        data = self._sync([self._event('u5', '999', base)]).get_json()
        self.assertEqual(data['applied'], 0)
        self.assertEqual(data['conflicts'], 1)
        self.assertEqual(data['results'][0]['status'], 'conflict')
        self.assertEqual(len(self._laps(7)), 0)

    def test_reopens_finished_heat_for_offline_marks(self):
        cid, hid = self._setup((7, 8))
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'finished' WHERE id = ?", (hid,))
        base = datetime.now() - timedelta(seconds=120)
        data = self._sync([self._event('u6', '7', base)]).get_json()
        self.assertEqual(data['applied'], 1)
        heat = self.conn.execute('SELECT status FROM heats WHERE id = ?', (hid,)).fetchone()
        self.assertEqual(heat['status'], 'running')
        self.assertEqual(len(self._laps(7)), 1)

    def test_time_endpoint(self):
        self.login_admin()
        resp = self.client.get('/api/offline/time')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertTrue(data['server_time'])

    def test_anonymous_time_is_401(self):
        resp = self.public_client().get('/api/offline/time')
        self.assertEqual(resp.status_code, 401)

    def test_foreign_competition_is_conflict(self):
        cid, hid = self._setup((7,))
        base = datetime.now() - timedelta(seconds=120)
        event = self._event('u7', '7', base)
        event['competition_id'] = '999'
        data = self._sync([event]).get_json()
        self.assertEqual(data['applied'], 0)
        self.assertEqual(data['results'][0]['status'], 'conflict')
        self.assertEqual(len(self._laps(7)), 0)

    def test_reboot_uses_wall_clock(self):
        cid, hid = self._setup((7,))
        created = datetime.now() - timedelta(seconds=90)
        event = {
            'uuid': 'u8', 'raw_input': '7', 'created_at': _iso(created),
            'mono_ms': 5000, 'boot_ms': 900000,
            'anchor': {'server_time': _iso(datetime.now() - timedelta(minutes=10)),
                       'mono_ms': 100000, 'boot_ms': 1000},
        }
        data = self._sync([event]).get_json()
        self.assertEqual(data['applied'], 1)
        self.assertTrue(data['results'][0]['approximate'])
        self.assertEqual(self._laps(7)[0]['lap_time'], _iso(created))

    def test_long_offline_uses_wall_clock(self):
        cid, hid = self._setup((7,))
        created = datetime.now() - timedelta(seconds=60)
        event = {
            'uuid': 'u9', 'raw_input': '7', 'created_at': _iso(created),
            'mono_ms': 1000 + 13 * 3600 * 1000, 'boot_ms': 500,
            'anchor': {'server_time': _iso(datetime.now() - timedelta(days=2)),
                       'mono_ms': 1000, 'boot_ms': 500},
        }
        data = self._sync([event]).get_json()
        self.assertEqual(data['applied'], 1)
        self.assertTrue(data['results'][0]['approximate'])
        self.assertEqual(self._laps(7)[0]['lap_time'], _iso(created))

    def test_anonymous_is_401_json(self):
        anon = self.public_client()
        resp = anon.post('/api/offline/sync', json={'events': []})
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(resp.get_json()['ok'])

    def test_empty_events_is_400(self):
        cid, hid = self._setup((7,))
        resp = self._sync([])
        self.assertEqual(resp.status_code, 400)
