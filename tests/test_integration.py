# -*- coding: utf-8 -*-
"""Интеграция с Атохронометражем: ключи, API, журнал, дедупликация."""
from datetime import datetime, timedelta, timezone

from tests.support import ChronoTestCase, chrono
from chrono.integration import create_device, issue_key


class IntegrationTest(ChronoTestCase):
    def _race(self, number=123):
        cat = self.add_category('Интеграция', laps=1)
        pid = self.add_participant(number, 'Тестовый Участник', cat)
        hid = self.add_heat(1, 'itt', min_lap=5)
        self.add_to_heat(hid, [pid])
        start = datetime.now(timezone.utc) - timedelta(minutes=5)
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, start_time, status) '
                'VALUES (?, ?, ?, 1, ?, ?)',
                (pid, self.comp['id'], hid, start.replace(tzinfo=None).isoformat(), 'running'))
        return hid, cur.lastrowid

    def _device_key(self, serial='ATC-TEST-1', target='finish', checkpoint_id=None):
        did = create_device(self.conn, self.comp['id'], serial, 'Тест', target, checkpoint_id)
        token, _ = issue_key(self.conn, self.comp['id'], did, 'admin')
        return did, token

    def _post(self, token, serial, events):
        return self.public_client().post(
            f"/api/integration/v1/competitions/{self.comp['slug']}/detections",
            json={'device_id': serial, 'sent_at': datetime.now(timezone.utc).isoformat(),
                  'events': events},
            headers={'Authorization': f'Bearer {token}'})

    def test_api_accepts_journal_and_unknown_number(self):
        self._race()
        did, token = self._device_key()
        now = datetime.now(timezone.utc)
        resp = self._post(token, 'ATC-TEST-1', [
            {'event_id': 'e1', 'number': '123', 'detected_at': (now - timedelta(seconds=20)).isoformat()},
            {'event_id': 'e2', 'number': '999', 'detected_at': (now - timedelta(seconds=10)).isoformat()},
        ])
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.get_json(), {'ok': True, 'received': 2})
        rows = self.conn.execute('SELECT event_id, status, reason FROM integration_events ORDER BY id').fetchall()
        self.assertEqual(rows[0]['status'], 'accepted')
        self.assertEqual(rows[1]['status'], 'rejected')
        self.assertEqual(rows[1]['reason'], 'NUMBER_NOT_FOUND')

    def test_event_id_and_interval_dedup(self):
        self._race()
        did, token = self._device_key()
        now = datetime.now(timezone.utc)
        first = {'event_id': 'e1', 'number': '123', 'detected_at': (now - timedelta(seconds=20)).isoformat()}
        self.assertEqual(self._post(token, 'ATC-TEST-1', [first]).status_code, 202)
        self.assertEqual(self._post(token, 'ATC-TEST-1', [first]).status_code, 202)
        second = {'event_id': 'e2', 'number': '123', 'detected_at': (now - timedelta(seconds=18)).isoformat()}
        self.assertEqual(self._post(token, 'ATC-TEST-1', [second]).status_code, 202)
        statuses = [r['status'] for r in self.conn.execute(
            'SELECT status FROM integration_events ORDER BY id').fetchall()]
        self.assertEqual(statuses, ['accepted', 'duplicate', 'duplicate'])

    def test_other_device_not_deduped(self):
        self._race()
        _did1, token1 = self._device_key('ATC-1')
        _did2, token2 = self._device_key('ATC-2')
        now = datetime.now(timezone.utc)
        event = {'event_id': 'same-time', 'number': '123',
                 'detected_at': (now - timedelta(seconds=20)).isoformat()}
        self.assertEqual(self._post(token1, 'ATC-1', [event]).status_code, 202)
        self.assertEqual(self._post(token2, 'ATC-2', [event]).status_code, 202)
        rows = self.conn.execute('SELECT status FROM integration_events ORDER BY id').fetchall()
        self.assertEqual([r['status'] for r in rows], ['accepted', 'accepted'])

    def test_expired_key(self):
        self._race()
        did, token = self._device_key('ATC-1')
        with self.conn:
            self.conn.execute('UPDATE integration_keys SET expires_at = ? WHERE device_id = ?',
                              ((datetime.now(timezone.utc) - timedelta(days=1)).isoformat(), did))
        now = datetime.now(timezone.utc)
        resp = self._post(token, 'ATC-1', [{'event_id': 'x', 'number': '123',
                                            'detected_at': now.isoformat()}])
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.get_json()['error'], 'KEY_EXPIRED')

    def test_admin_page_and_hint(self):
        self._race()
        did, _token = self._device_key('ATC-UI')
        self.login_admin()
        resp = self.client.get(f'/competitions/{self.comp["id"]}/integration')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Интеграция с Атохронометражем', html)
        self.assertIn('ATC-UI', html)
        resp = self.client.post(f'/competitions/{self.comp["id"]}/integration/keys',
                                data={'device_id': did}, follow_redirects=True)
        html = resp.get_data(as_text=True)
        self.assertIn('Authorization: Bearer atc_', html)
        self.assertIn('/api/integration/v1/competitions/', html)
