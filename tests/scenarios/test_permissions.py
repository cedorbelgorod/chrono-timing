# -*- coding: utf-8 -*-
"""T10: «только чтение», роли и анонимный доступ."""
from werkzeug.security import generate_password_hash

from tests.scenarios.base import ScenarioTest
from tests.support import chrono


class PermissionsTest(ScenarioTest):
    def _set_readonly(self, value=True):
        reg = chrono._registry_load()
        entry = next(c for c in reg['competitions'] if c['slug'] == self.comp['slug'])
        entry['read_only'] = value
        chrono._registry_save(reg)

    def test_readonly_blocks_mutations_but_not_viewing(self):
        self.login_admin()
        cid = self.comp['id']
        self._set_readonly(True)
        try:
            page = self.client.get(f'/competitions/{cid}')
            self.assertEqual(page.status_code, 200)
            resp = self.client.post(
                f'/competitions/{cid}/participants/add',
                data={'full_name': 'Нельзя', 'gender': 'M'},
                follow_redirects=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn('только чтение', resp.get_data(as_text=True))
            count = self.conn.execute(
                'SELECT COUNT(*) FROM participants WHERE competition_id = ?', (cid,)).fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            self._set_readonly(False)

    def test_anonymous_mutation_redirects_to_login(self):
        anon = self.public_client()
        resp = anon.post(f"/competitions/{self.comp['id']}/participants/add",
                         data={'full_name': 'Аноним', 'gender': 'M'})
        self.assertIn(resp.status_code, (302, 401))
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchone()[0]
        self.assertEqual(count, 0)

    def test_judge_cannot_open_users_admin(self):
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                'VALUES (?, ?, 0, ?, ?)',
                ('judge1', generate_password_hash('judge-pass'), 'judge',
                 '2026-11-30T10:00:00'))
        client = chrono.app.test_client()
        client.get('/c/' + self.comp['slug'])
        login = client.post('/login', data={'username': 'judge1', 'password': 'judge-pass'})
        self.assertIn(login.status_code, (200, 302))
        resp = client.get('/users')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/competitions', resp.headers.get('Location', ''))
