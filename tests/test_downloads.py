# -*- coding: utf-8 -*-
"""Пакеты установки и проверка обновлений."""
from tests.support import ChronoTestCase


class DownloadsTest(ChronoTestCase):
    def test_downloads_page_public(self):
        resp = self.public_client().get('/downloads')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('chrono-windows-', html)
        self.assertIn('chrono-docker-', html)

    def test_update_check_uses_manifest(self):
        data = self.public_client().get('/api/update/check').get_json()
        self.assertTrue(data['ok'], data.get('error'))
        self.assertTrue(data['current'])
        self.assertTrue(data['latest'])
        self.assertEqual(data['latest'], data['current'])
        self.assertFalse(data['update_available'])

    def test_release_manifest_public(self):
        resp = self.public_client().get('/releases/latest.json')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIn('windows', data)
        self.assertIn('docker', data)

    def test_update_page_admin(self):
        self.login_admin()
        resp = self.client.get('/update')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Проверить обновление', resp.get_data(as_text=True))
