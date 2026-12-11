# -*- coding: utf-8 -*-
import os
import time
import unittest

from tests.support import ChronoTestCase


class TimeSyncTest(ChronoTestCase):
    def setUp(self):
        os.environ.pop('CHRONO_CAN_SET_TIME', None)
        super().setUp()

    def _login_manage(self):
        resp = self.client.post('/manage/login', data={'username': 'cedor', 'password': 'cedor'})
        self.assertIn(resp.status_code, (200, 302))

    def test_status_is_available_and_set_is_disabled_by_default(self):
        self._login_manage()
        resp = self.client.get('/manage/time')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertFalse(data['can_set'])

        client_epoch = time.time()
        resp = self.client.post('/manage/time', json={
            'action': 'check', 'client_epoch': client_epoch,
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertFalse(data['can_set'])
        self.assertIn('delta', data)

        resp = self.client.post('/manage/time', json={
            'action': 'set', 'client_epoch': client_epoch, 'confirm': True,
        })
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.get_json()['ok'])

    def test_manage_page_contains_time_card(self):
        self._login_manage()
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('id="time-sync"', page)
        self.assertIn('Расхождение', page)


if __name__ == '__main__':
    unittest.main()
