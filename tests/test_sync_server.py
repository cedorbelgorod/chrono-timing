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
from chrono.views.sync import _db_bytes
from chrono.sync_role import get_remote_url, get_sync_role, set_remote_url, set_sync_role
from chrono.version import VERSION
from werkzeug.security import generate_password_hash


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.data


class SyncServerTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.slug = self.comp['slug']
        self.password = 'cedor'
        set_sync_role('server')
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                'VALUES (?, ?, 1, ?, ?)',
                ('cedor', generate_password_hash('cedor'), 'admin', '2026-12-01T00:00:00'))
        self.headers = {'X-Sync-Password': self.password, 'X-Sync-User': 'cedor',
                        'X-App-Version': VERSION}
        self.add_category('Синхронизация', 1, 1)
        self.add_participant(1, 'Первый', 1)

    def _count_participants(self):
        # после замены файла БД старое соединение видит прежний inode,
        # поэтому для проверки данных открываем новое соединение
        conn = chrono._connect(self.comp['path'])
        try:
            return conn.execute(
                'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
                (self.comp['id'],)).fetchone()[0]
        finally:
            conn.close()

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

    def test_role_setting_on_manage_page(self):
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('Роль экземпляра', page)
        self.assertIn('Локальная копия', page)
        self.assertIn('Сервер', page)
        resp = self.client.post('/manage/sync-role', data={'sync_role': 'local'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(get_sync_role(), 'local')
        self.client.post('/manage/sync-role', data={'sync_role': 'server'})
        self.assertEqual(get_sync_role(), 'server')

    def test_local_role_cannot_serve_exports(self):
        set_sync_role('local')
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 403)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('Импорт/экспорт с сервера', page)

    def test_server_role_hides_pull_section(self):
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertNotIn('Импорт/экспорт с сервера', page)

    def test_export_package_manifest_matches_db(self):
        manifest, db = self._export()
        self.assertEqual(manifest['app_version'], VERSION)
        self.assertEqual(manifest['sha256'], __import__('hashlib').sha256(db).hexdigest())
        self.assertEqual(manifest['slug'], self.slug)

    def test_full_local_cycle_edit_then_import(self):
        manifest, db_bytes = self._export()
        zipdata = self._zip_from(manifest, db_bytes)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(zipdata)):
            pulled = self.client.post('/sync/pull', data={
                'remote_url': 'https://hrono.cedor.ru',
                'slug': self.slug, 'password': self.password})
        self.assertEqual(pulled.status_code, 302)
        # правим локальную БД, как на ноутбуке
        conn = chrono._connect(DB_PATH)
        try:
            with conn:
                conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name, gender, category_id) '
                    'VALUES (?, 2, ?, "M", 1)', (self.comp['id'], 'Локальный'))
            local_db = _db_bytes(DB_PATH)
        finally:
            conn.close()
        set_sync_role('server')
        imported = self._import(manifest, local_db)
        self.assertEqual(imported.status_code, 200, imported.get_data(as_text=True))
        conn = chrono._connect(DB_PATH)
        try:
            count = conn.execute('SELECT COUNT(*) FROM participants').fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 2)

    def test_local_pull_rejects_wrong_app_version(self):
        manifest, db_bytes = self._export()
        bad = dict(manifest)
        bad['app_version'] = '0.0.0'
        zipdata = self._zip_from(bad, db_bytes)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(zipdata)):
            resp = self.client.post('/sync/pull', data={
                'remote_url': 'https://hrono.cedor.ru',
                'slug': self.slug, 'password': self.password},
                follow_redirects=True)
        self.assertIn('версия приложения', resp.get_data(as_text=True))

    def test_local_push_sends_token_and_db(self):
        manifest, db_bytes = self._export()
        zipdata = self._zip_from(manifest, db_bytes)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(zipdata)):
            self.client.post('/sync/pull', data={
                'remote_url': 'https://hrono.cedor.ru',
                'slug': self.slug, 'password': self.password})
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['url'] = req.full_url
            captured['headers'] = dict(req.header_items())
            captured['body'] = req.data
            return FakeResponse(b'{"ok": true}')

        with patch('chrono.views.sync.urllib.request.urlopen', side_effect=fake_urlopen):
            resp = self.client.post('/sync/push', data={
                'remote_url': 'https://hrono.cedor.ru', 'password': self.password})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/api/sync/import', captured['url'])
        self.assertIn('token=' + manifest['token'], captured['url'])
        self.assertGreater(len(captured['body']), 1024)
        self.assertTrue(any(k.lower() == 'x-sync-password-b64' for k in captured['headers']))
        # после возврата на сервер локальная копия только для чтения
        local = _registry_find(self.slug)
        self.assertTrue(local.get('read_only'))
        self.assertTrue(local.get('sync_sent_at'))
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('отправлено на сервер', page)

    def test_sent_local_copy_is_read_only_even_without_registry_flag(self):
        set_sync_role('local')
        manifest = {
            'slug': self.slug, 'name': 'Соревнование', 'version': 1,
            'token': 'x', 'app_version': VERSION,
            'exported_at': '2026-12-01T10:00:00',
            'sha256': 'x', 'synced_at': '2026-12-01T11:00:00',
        }
        with open(os.path.join(DATA_DIR, 'manifest.json'), 'w', encoding='utf-8') as f:
            json.dump(manifest, f, ensure_ascii=False)
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('отправлено на сервер', page)
        self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'full_name': 'Запрещённый', 'gender': 'M'})
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_sync_push_uses_wal_safe_database_copy(self):
        manifest, db_bytes = self._export()
        zipdata = self._zip_from(manifest, db_bytes)
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(zipdata)):
            self.client.post('/sync/pull', data={
                'remote_url': 'https://hrono.cedor.ru',
                'slug': self.slug, 'password': self.password})
        conn = chrono._connect(DB_PATH)
        try:
            with conn:
                conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name, gender, category_id) '
                    'VALUES (?, 2, ?, "M", 1)', (self.comp['id'], 'WAL-Участник'))
        finally:
            conn.close()
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['body'] = req.data
            return FakeResponse(b'{"ok": true}')

        with patch('chrono.views.sync.urllib.request.urlopen', side_effect=fake_urlopen):
            self.client.post('/sync/push', data={
                'remote_url': 'https://hrono.cedor.ru', 'password': self.password})
        import sqlite3, tempfile
        fd, path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        try:
            with open(path, 'wb') as f:
                f.write(captured['body'])
            con = sqlite3.connect(path)
            try:
                names = [r[0] for r in con.execute('SELECT full_name FROM participants ORDER BY id')]
            finally:
                con.close()
        finally:
            os.remove(path)
        self.assertIn('WAL-Участник', names)

    def test_freeze_blocks_category_heat_manual_and_offline(self):
        self._export()
        cid = self.comp['id']
        add_cat = self.client.post(
            f'/competitions/{cid}/categories', data={'name': 'Новая', 'laps_total': '1'})
        self.assertIn(add_cat.status_code, (302, 403))
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM categories WHERE competition_id = ?', (cid,)).fetchone()[0], 1)
        manual = self.client.post('/manual/action', data={
            'competition_id': str(cid), 'number': '1', 'json': '1'})
        self.assertEqual(manual.status_code, 302)
        offline = self.client.post('/api/offline/sync', json={'events': []})
        self.assertEqual(offline.status_code, 423)

    def test_manage_unfreeze_toggle_is_available(self):
        self._export()
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('Разморозить', page)
        self.client.post('/manage/sync-unfreeze', data={'slug': self.slug})
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'draft')
        self.assertTrue(_registry_find(self.slug)['sync'].get('token'))

    def test_archived_competition_is_editable_and_visible(self):
        manifest, db_bytes = self._export()
        self._import(manifest, db_bytes)
        index = self.public_client().get('/').get_data(as_text=True)
        self.assertIn(self.comp['entry']['name'], index)
        direct = self.client.get(f'/c/{self.slug}')
        self.assertEqual(direct.status_code, 302)
        add = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'full_name': 'После импорта 2', 'gender': 'M'})
        self.assertEqual(add.status_code, 302)

    def test_import_rejects_corrupt_db(self):
        manifest, _db = self._export()
        bad = self.client.post(
            f"/api/sync/import?slug={self.slug}&token={manifest['token']}&version=1",
            data=b'not a database', content_type='application/octet-stream',
            headers=self.headers)
        self.assertEqual(bad.status_code, 400)

    def _zip_from(self, manifest, db_bytes):
        reg = chrono._registry_load()
        entry = next(c for c in reg['competitions'] if c['slug'] == self.slug)
        entry = dict(entry)
        entry['db'] = 'chrono.db'
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('competition.db', db_bytes)
            z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
            z.writestr('competitions.json', json.dumps(
                {'competitions': [entry]}, ensure_ascii=False))
        return buf.getvalue()

    def test_remote_url_is_saved_across_restart(self):
        set_sync_role('local')
        self.client.post('/manage/login',
                         data={'username': 'cedor', 'password': 'cedor'})
        payload = json.dumps({'ok': True, 'items': []}).encode('utf-8')
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(payload)):
            resp = self.client.post('/manage/remote/list', data={
                'remote_url': 'https://test.hrono.cedor.ru'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(get_remote_url(), 'https://test.hrono.cedor.ru')
        # новый клиент имитирует перезапуск: адрес берётся из реестра
        fresh = self.public_client()
        fresh.post('/manage/login', data={'username': 'cedor', 'password': 'cedor'})
        page = fresh.get('/manage').get_data(as_text=True)
        self.assertIn('https://test.hrono.cedor.ru', page)

    def test_sync_page_requires_manage_login(self):
        anon = self.public_client()
        resp = anon.get('/sync')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/manage', resp.headers.get('Location', ''))

        login = anon.post('/manage/login', data={'username': 'cedor', 'password': 'cedor'})
        self.assertIn(login.status_code, (200, 302))
        set_sync_role('local')
        page = anon.get('/manage')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Импорт/экспорт с сервера', page.get_data(as_text=True))

    def test_local_pull_installs_downloaded_package(self):
        manifest, _db = None, None
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        zipdata = resp.data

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
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('с удалённого сервера', page)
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
        set_sync_role('local')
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

        # после отправки кэш списка должен показать «синхронизировано», а не «выгружено»
        with self.client.session_transaction() as sess:
            sess['remote_sync_items'] = [{
                'slug': self.slug, 'name': 'Соревнование', 'state': 'exported',
                'version': 1, 'exported_at': None, 'hidden': False}]
        with patch('chrono.views.sync.urllib.request.urlopen',
                   return_value=FakeResponse(b'{"ok": true}')):
            pushed = self.client.post('/manage/local/push', data={
                'remote_url': 'https://hrono.cedor.ru', 'remote_user': 'cedor',
                'remote_password': self.password})
        self.assertEqual(pushed.status_code, 302)
        page = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('data-state="archived"', page)
        self.assertIn('синхронизировано', page)

    def test_install_package_falls_back_when_replace_is_blocked(self):
        manifest, db_bytes = self._export()
        zipdata = self._zip_from(manifest, db_bytes)
        from chrono.views.sync import install_package
        real_replace = os.replace

        def fake_replace(src, dst):
            if str(dst).endswith('chrono.db'):
                raise PermissionError('locked')
            return real_replace(src, dst)

        with patch('chrono.views.sync.os.replace', side_effect=fake_replace):
            installed = install_package(zipdata)
        self.assertEqual(installed['slug'], self.slug)
        conn = chrono._connect(DB_PATH)
        try:
            count = conn.execute('SELECT COUNT(*) FROM participants').fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 1)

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

    def test_cyrillic_competition_admin_password_uses_safe_headers(self):
        pwd = 'пароль'
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                'VALUES (?, ?, 1, ?, ?)',
                ('кир', generate_password_hash(pwd), 'admin', '2026-12-01T00:00:00'))
        headers = {
            'X-Sync-Password-B64': base64.b64encode(pwd.encode('utf-8')).decode('ascii'),
            'X-Sync-User-B64': base64.b64encode('кир'.encode('utf-8')).decode('ascii'),
            'X-App-Version': VERSION,
        }
        resp = self.client.post('/api/sync/export',
                                json={'slug': self.slug, 'password': pwd},
                                headers=headers)
        self.assertEqual(resp.status_code, 200)

    def test_competitions_list_needs_no_credentials(self):
        resp = self.client.post('/api/sync/competitions', json={})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'])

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
        # соревнование остаётся видимым на сервере и доступно для чтения
        index = self.public_client().get('/').get_data(as_text=True)
        self.assertIn(self.comp['entry']['name'], index)
        read = self.client.get(f"/competitions/{self.comp['id']}")
        self.assertEqual(read.status_code, 200)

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
        self.assertEqual(self._count_participants(), 2)

        second = self._import(manifest, db_bytes)
        self.assertEqual(second.status_code, 409)

    def test_repeat_pull_from_archived_creates_new_export(self):
        manifest, db_bytes = self._export()
        self._import(manifest, db_bytes)
        again = self.client.post('/api/sync/export',
                                 json={'slug': self.slug, 'password': self.password},
                                 headers=self.headers)
        self.assertEqual(again.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(again.data)) as z:
            new_manifest = json.loads(z.read('manifest.json').decode('utf-8'))
        self.assertEqual(new_manifest['version'], 2)
        self.assertNotEqual(new_manifest['token'], manifest['token'])
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'exported')

    def test_unfreeze_keeps_old_package_importable_and_allows_new_export(self):
        manifest, db_bytes = self._export()
        resp = self.client.post('/api/sync/unfreeze',
                                json={'slug': self.slug, 'password': self.password},
                                headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'draft')

        # принудительная разморозка сохраняет токен: старую копию можно прислать
        old = self._import(manifest, db_bytes)
        self.assertEqual(old.status_code, 200)
        self.assertEqual(_registry_find(self.slug)['sync']['state'], 'archived')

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
        self.assertTrue(self._count_participants() >= 1)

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
