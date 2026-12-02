# -*- coding: utf-8 -*-
"""Краевые случаи отсечек: пропуски, дубли, случайные фиксации, DNF."""

from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class CheckpointEdgeTest(ChronoTestCase):
    def _cp(self, name, pct='', order=10):
        self.login_admin()
        self.client.post('/checkpoints/save', data={
            'name': name, 'sort_order': str(order), 'relative_pct': pct, 'active': '1'})
        return self.conn.execute('SELECT * FROM checkpoints WHERE name = ? ORDER BY id DESC LIMIT 1',
                                 (name,)).fetchone()

    def _race(self, laps=2, planned=None, start_minutes=10, min_lap=0, status='running'):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', laps, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt', min_lap=min_lap)
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(minutes=start_minutes)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = ?, format = 'itt', min_lap_time = ? WHERE id = ?",
                              ('running' if status == 'running' else status, min_lap, hid))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                'start_time, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (pid, cid, hid, laps, planned or laps, _iso(start), status))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        return hid, rid, pid

    def _select(self, hid, *ids):
        with self.conn:
            self.conn.execute('DELETE FROM heat_checkpoints WHERE heat_id = ?', (hid,))
            for cid in ids:
                self.conn.execute('INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)',
                                  (hid, cid))

    def _lap(self, rid, n, at=None):
        at = at or (datetime.now() - timedelta(minutes=10) + timedelta(minutes=n))
        with self.conn:
            self.conn.execute('INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                              (rid, n, _iso(at)))

    def _mark(self, hid, cp, number='7'):
        return self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': number, 'json': '1'}).get_json()

    def test_two_checkpoints_same_lap_independent(self):
        cp1 = self._cp('Мост', '30', 10)
        cp2 = self._cp('Холм', '70', 20)
        hid, rid, _ = self._race(laps=3)
        self._select(hid, cp1['id'], cp2['id'])
        self.assertEqual(self._mark(hid, cp1)['lap'], 1)
        second = self._mark(hid, cp2)
        self.assertEqual(second['lap'], 1)
        self.assertEqual(self._mark(hid, cp1)['lap'], 2)
        self.assertEqual(self._mark(hid, cp2)['lap'], 2)

    def test_skipped_checkpoint_uses_finish_lap(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=3)
        self._select(hid, cp['id'])
        self._lap(rid, 1)
        # отметки на отсечке не было, но первый круг завершён
        self.assertEqual(self._mark(hid, cp)['lap'], 2)
        self._lap(rid, 2)
        self.assertEqual(self._mark(hid, cp)['lap'], 3)

    def test_last_lap_is_marked_and_next_is_rejected(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        self.assertEqual(self._mark(hid, cp)['lap'], 1)
        self._lap(rid, 1)
        last = self._mark(hid, cp)
        self.assertEqual(last['lap'], 2)
        self.assertTrue(last['is_finish_lap'])
        rejected = self._mark(hid, cp)
        self.assertFalse(rejected['ok'])
        self.assertIn('все круги', rejected['message'])

    def test_first_mark_allowed_even_below_min_lap(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2, start_minutes=0, min_lap=300)
        self._select(hid, cp['id'])
        first = self._mark(hid, cp)
        self.assertTrue(first['ok'], first)
        second = self._mark(hid, cp)
        self.assertFalse(second['ok'])
        self.assertIn('слишком быстро', second['message'])

    def test_unknown_number_and_unselected_checkpoint(self):
        cp1 = self._cp('Мост', '30', 10)
        cp2 = self._cp('Холм', '70', 20)
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp1['id'])
        self.assertFalse(self._mark(hid, cp1, number='999')['ok'])
        self.assertFalse(self._mark(hid, cp2)['ok'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 0)

    def test_inactive_checkpoint_rejected(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        with self.conn:
            self.conn.execute('UPDATE checkpoints SET active = 0 WHERE id = ?', (cp['id'],))
        self.assertFalse(self._mark(hid, cp)['ok'])

    def test_duplicate_offline_event_is_idempotent(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        event = {
            'uuid': 'edge-uuid-1', 'raw_input': '7', 'kind': 'checkpoint',
            'checkpoint_id': str(cp['id']), 'competition_id': str(self.comp['id']),
            'created_at': datetime.now().isoformat(),
        }
        first = self.client.post('/api/offline/sync', json={'events': [event]}).get_json()
        second = self.client.post('/api/offline/sync', json={'events': [event]}).get_json()
        self.assertEqual(first['applied'], 1)
        self.assertEqual(second['results'][0]['status'], 'duplicate')
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 1)

    def test_dnf_removes_from_manual_and_blocks_marks(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        self._mark(hid, cp)
        self.assertTrue(self.client.post(f'/manual/race/{rid}/dnf').get_json()['ok'])
        self.assertEqual(self.conn.execute('SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'], 'dnf')
        self.assertNotIn('Тестовый Спортсмен', self.client.get('/manual').get_data(as_text=True))
        self.assertFalse(self._mark(hid, cp)['ok'])

    def test_undo_checkpoint_does_not_touch_other_point(self):
        cp1 = self._cp('Мост', '30', 10)
        cp2 = self._cp('Холм', '70', 20)
        hid, rid, _ = self._race(laps=3)
        self._select(hid, cp1['id'], cp2['id'])
        self._mark(hid, cp1)
        self._mark(hid, cp2)
        result = self.client.post(f'/manual/race/{rid}/undo?checkpoint_id={cp1["id"]}').get_json()
        self.assertTrue(result['ok'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ? AND checkpoint_id = ?',
            (rid, cp1['id'])).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ? AND checkpoint_id = ?',
            (rid, cp2['id'])).fetchone()[0], 1)
        self.assertFalse(self.client.post(
            f'/manual/race/{rid}/undo?checkpoint_id={cp1["id"]}').get_json()['ok'])

    def test_checkpoint_eta_before_and_after_mark(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2, start_minutes=10)
        self._select(hid, cp['id'])
        self._mark(hid, cp)
        html = self.client.get(f'/manual?point={cp["id"]}').get_data(as_text=True)
        self.assertIn('Отсечка', html)
        self.assertIn('~', html)

    def test_mark_after_finish_or_dnf_is_rejected(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        with self.conn:
            self.conn.execute("UPDATE races SET status = 'ok' WHERE id = ?", (rid,))
        self.assertFalse(self._mark(hid, cp)['ok'])
        with self.conn:
            self.conn.execute("UPDATE races SET status = 'dnf' WHERE id = ?", (rid,))
        self.assertFalse(self._mark(hid, cp)['ok'])

    def test_mass_input_deduplicates_same_number(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        data = self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7,7,999', 'json': '1'}).get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 1)

    def test_offline_event_for_unselected_checkpoint_is_conflict(self):
        cp1 = self._cp('Мост', '30', 10)
        cp2 = self._cp('Холм', '70', 20)
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp1['id'])
        result = self.client.post('/api/offline/sync', json={'events': [{
            'uuid': 'unselected-cp-1', 'raw_input': '7', 'kind': 'checkpoint',
            'checkpoint_id': str(cp2['id']), 'competition_id': str(self.comp['id']),
            'created_at': datetime.now().isoformat()}]}).get_json()
        self.assertEqual(result['applied'], 0)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 0)

    def test_checkpoint_list_filters_multiple_starts(self):
        cp = self._cp('Мост', '50')
        self.login_admin()
        cid = self.comp['id']
        cat1 = self.add_category('Категория 1', 2, 1)
        cat2 = self.add_category('Категория 2', 2, 2)
        p1 = self.add_participant(7, 'Первый', cat1)
        p2 = self.add_participant(8, 'Второй', cat2)
        h1 = self.add_heat(number=1, fmt='itt')
        h2 = self.add_heat(number=2, fmt='itt')
        self.add_to_heat(h1, [p1])
        self.add_to_heat(h2, [p2])
        start = datetime.now() - timedelta(minutes=5)
        with self.conn:
            for hid, pid in ((h1, p1), (h2, p2)):
                self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (hid,))
                self.conn.execute(
                    "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, "
                    "start_time, status) VALUES (?, ?, ?, 2, 2, ?, 'running')",
                    (pid, cid, hid, _iso(start)))
        with self.conn:
            self.conn.execute('INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)', (h1, cp['id']))
        html = self.client.get(f'/manual?point={cp["id"]}').get_data(as_text=True)
        self.assertIn('Первый', html)
        self.assertNotIn('Второй', html)
        denied = self._mark_participant(cp, '8')
        self.assertFalse(denied['ok'])
        with self.conn:
            self.conn.execute('INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)', (h2, cp['id']))
        html = self.client.get(f'/manual?point={cp["id"]}').get_data(as_text=True)
        self.assertIn('Первый', html)
        self.assertIn('Второй', html)
        self.assertTrue(self._mark_participant(cp, '8')['ok'])

    def _mark_participant(self, cp, number):
        return self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': number, 'json': '1'}).get_json()

    def test_finish_on_leader_uses_actual_limit(self):
        cp = self._cp('Мост', '50')
        hid, rid, _ = self._race(laps=2)
        self._select(hid, cp['id'])
        with self.conn:
            self.conn.execute('UPDATE races SET laps_total = 1, planned_laps = 2 WHERE id = ?', (rid,))
            self.conn.execute('UPDATE heats SET finish_on_leader = 1 WHERE id = ?', (hid,))
        html = self.client.get('/manual?point=finish').get_data(as_text=True)
        if 'Круги: 0 / 1' not in html:
            idx = html.find('m-active-meta')
            self.fail(html[idx:idx+700] if idx >= 0 else html[-500:])
        self.assertIn('после лидера', html)
