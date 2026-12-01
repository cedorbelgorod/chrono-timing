# -*- coding: utf-8 -*-
"""Серверная синхронизация: выгрузка, заморозка, импорт, разморозка, откат."""
import base64
import io
import json
import os
import zipfile
from unittest.mock import patch

from tests.support import ChronoTestCase, chrono
from chrono.db import DATA_DIR, DB_PATH, _registry_find
from chrono.version import VERSION


class SyncServerTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.slug = self.comp['slug']
        self.password = 'cedor'
        self.headers = {'X-Sync-Password': self.password, 'X-Sync-User': 'cedor',
                        'X-App-Version': VERSION}
        self.add_category('Синхронизация', 1, 1)
        self.add_participant(1, 'Первый', 1)

    def _export(self):
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(resp.data)) as z:
            manifest = json.loads(z.read('manifest.json').decode('utf-8'))
            db_bytes = z.read('competition.db')
        return manifest, db_bytes

    def _import(self, manifest, db_bytes):
        return self.client.post(
            f"/api/sync/import?slug={self.slug}&token={manifest['token']}"
            f"&version={manifest['version']}",
            data=db_bytes, content_type='application/octet-stream',
            headers=self.headers)

    def test_sync_page_requires_manage_login(self):
        anon = self.public_client()
        resp = anon.get('/sync')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/manage', resp.headers.get('Location', ''))

        login = anon.post('/manage/login', data={'username': 'cedor', 'password': 'cedor'})
        self.assertIn(login.status_code, (200, 302))
        page = anon.get('/sync')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Забрать БД локально', page.get_data(as_text=True))

    def test_local_pull_installs_downloaded_package(self):
        manifest, _db = None, None
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        zipdata = resp.data

        class FakeResponse:
            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.data

        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(zipdata)):
            pulled = self.client.post('/sync/pull', data={
                'remote_url': 'https://hrono.cedor.ru',
                'slug': self.slug, 'password': self.password})
        self.assertEqual(pulled.status_code, 302)
        manifest_path = os.path.join(DATA_DIR, 'manifest.json')
        self.assertTrue(os.path.exists(manifest_path))
        with open(manifest_path, encoding='utf-8') as f:
            local_manifest = json.load(f)
        self.assertEqual(local_manifest['slug'], self.slug)
        conn = chrono._connect(DB_PATH)
        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM participants').fetchone()[0], 1)
        finally:
            conn.close()
        preview = self.client.post('/sync/preview', data={
            'remote_url': 'https://hrono.cedor.ru'})
        self.assertEqual(preview.status_code, 200)
        self.assertIn('Проверка перед отправкой', preview.get_data(as_text=True))
        self.assertIn('участников', preview.get_data(as_text=True))

    def test_manage_remote_list_and_pull(self):
        exported = self.client.post('/api/sync/export',
                                    json={'slug': self.slug, 'password': self.password},
                                    headers=self.headers)
        self.assertEqual(exported.status_code, 200)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        items = {'ok': True, 'items': [{'slug': self.slug, 'name': 'Соревнование',
                                        'state': 'draft', 'version': 0,
                                        'exported_at': None, 'hidden': False}]}
        with patch('chrono.views.sync._remote_json', return_value=items):
            listed = self.client.post('/manage/remote/list', data={
                'remote_url': 'https://hrono.cedor.ru',
                'remote_user': 'cedor', 'remote_password': self.password})
        self.assertEqual(listed.status_code, 302)
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('Забрать локально', page)

        with patch('chrono.views.sync.remote_export', return_value=exported.data):
            pulled = self.client.post('/manage/remote/pull', data={
                'remote_url': 'https://hrono.cedor.ru', 'remote_user': 'cedor',
                'remote_password': self.password, 'slug': self.slug})
        self.assertEqual(pulled.status_code, 302)
        self.assertTrue(os.path.exists(os.path.join(DATA_DIR, 'manifest.json')))

    def test_remote_list_excludes_readonly_and_archived(self):
        reg = chrono._registry_load()
        entry = next(c for c in reg['competitions'] if c['slug'] == self.slug)
        entry['read_only'] = True
        chrono._registry_save(reg)
        resp = self.client.post('/api/sync/competitions',
                                json={'username': 'cedor', 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['items'], [])

    def test_cyrillic_manage_password_uses_safe_headers(self):
        from unittest.mock import patch
        pwd = 'пароль'
        headers = {
            'X-Sync-Password-B64': base64.b64encode(pwd.encode('utf-8')).decode('ascii'),
            'X-Sync-User-B64': base64.b64encode('cedor'.encode('utf-8')).decode('ascii'),
            'X-App-Version': VERSION,
        }
        with patch('chrono.auth.MANAGE_PASS', pwd):
            resp = self.client.post('/api/sync/export',
                                    json={'slug': self.slug, 'password': pwd},
                                    headers=headers)
        self.assertEqual(resp.status_code, 200)

    def test_export_freezes_and_blocks_mutations(self):
        manifest, _db = self._export()
        self.assertEqual(manifest['version'], 1)
        entry = _registry_find(self.slug)
        self.assertEqual(entry['sync']['state'], 'exported')

        resp = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'full_name': 'Второй', 'gender': 'M'})
        self.assertEqual(resp.status_code, 302)
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0]
        self.assertEqual(count, 1)

        reg = self.public_client().get(f'/reg/{self.slug}/form')
        self.assertEqual(reg.status_code, 403)

    def test_import_replaces_and_archives(self):
        manifest, db_bytes = self._export()
        resp = self._import(manifest, db_bytes)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        data = resp.get_json()
        self.assertTrue(data['ok'])
        entry = _registry_find(self.slug)
        self.assertEqual(entry['sync']['state'], 'archived')

        # после успешного импорта сервер снова доступен для правок
        add = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'full_name': 'После импорта', 'gender': 'M'})
        self.assertEqual(add.status_code, 302)
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0]
        self.assertEqual(count, 2)

        second = self._import(manifest, db_bytes)
        self.assertEqual(second.status_code, 409)

    def test_unfreeze_invalidates_old_package_and_allows_new_export(self):
        manifest, db_bytes = self._export()
        resp = self.client.post('/api/sync/unfreeze',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'draft')

        old = self._import(manifest, db_bytes)
        self.assertEqual(old.status_code, 409)

        new_manifest, _new_db = self._export()
        self.assertEqual(new_manifest['version'], 2)
        self.assertNotEqual(new_manifest['token'], manifest['token'])

    def test_rollback_restores_backup(self):
        manifest, db_bytes = self._export()
        imported = self._import(manifest, db_bytes).get_json()
        self.assertTrue(imported['ok'])
        resp = self.client.post('/api/sync/rollback',
                                json={'slug': self.slug, 'password': self.password,
                                      'backup': imported['backup']},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'draft')
        self.assertTrue(self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0] >= 1)

    def test_bad_password_and_version_rejected(self):
        bad = {'X-Sync-Password': 'wrong', 'X-App-Version': VERSION}
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': 'wrong'}, headers=bad)
        self.assertEqual(resp.status_code, 403)
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': self.password},
                                headers={'X-Sync-Password': self.password,
                                         'X-App-Version': '0.0.0'})
        self.assertEqual(resp.status_code, 409)
