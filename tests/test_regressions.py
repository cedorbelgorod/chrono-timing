# -*- coding: utf-8 -*-
"""Регрессии по старым ошибкам и защите автообновления от диалогов."""
from tests.support import ChronoTestCase


class RegressionsTest(ChronoTestCase):
    def test_manage_login_non_ascii_password_does_not_crash(self):
        resp = self.client.post('/manage/login',
                                data={'username': 'cedor', 'password': 'пароль-кириллицей'})
        self.assertIn(resp.status_code, (200, 302))

    def test_races_does_not_refresh_while_dialog_open(self):
        self.login_admin()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('__uiConfirmOpen', html)
        self.assertIn('__uiFinishOpen', html)

    def test_manual_has_recovery_controls(self):
        self.login_admin()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('offline-refresh', html)
        self.assertIn('offline-reset', html)
        self.assertIn('offlineState.clear()', html)

    def test_finish_screen_data_does_not_crash(self):
        self.login_admin()
        resp = self.client.get('/finish-screen/data')
        self.assertEqual(resp.status_code, 200)
