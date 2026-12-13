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

    # ---------- A1: роль «Хронометрист» ----------
    def _add_user(self, username, password, role):
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                'VALUES (?, ?, 0, ?, ?)',
                (username, generate_password_hash(password), role, '2026-12-13T10:00:00'))

    def _timekeeper_client(self, username='keeper', password='keeper-pass'):
        self._add_user(username, password, 'timekeeper')
        client = chrono.app.test_client()
        client.get('/c/' + self.comp['slug'])
        login = client.post('/login', data={'username': username, 'password': password})
        self.assertIn(login.status_code, (200, 302))
        return client

    def _itt_heat(self):
        self.set_format('itt')
        cat = self.add_category('Разделка', 1, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        hid = self.add_heat(1, 'itt')
        self.add_to_heat(hid, [p1, p2])
        return hid, p1, p2

    def _running_race(self):
        cat = self.add_category('Гонка', 1, 1)
        pid = self.add_participant(1, 'Гонщик', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [pid])
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
                "planned_laps, start_time, status) VALUES (?, ?, ?, 1, 1, ?, 'running')",
                (pid, self.comp['id'], hid, '2026-12-13T10:00:00'))
        return cur.lastrowid, pid, hid

    def test_timekeeper_can_open_itt_start_board(self):
        self._itt_heat()
        keeper = self._timekeeper_client()
        page = keeper.get('/manual?mode=start')
        self.assertEqual(page.status_code, 200)
        data = keeper.get(f"/manual/start/data?cid={self.comp['id']}")
        self.assertEqual(data.status_code, 200)
        self.assertIn('next', data.get_json())
        resp = keeper.post('/manual/start/action',
                           data={'competition_id': str(self.comp['id']), 'action': 'begin'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'], resp.get_json())

    def test_timekeeper_can_mark_checkpoint(self):
        self._itt_heat()
        keeper = self._timekeeper_client()
        resp = keeper.post('/manual/checkpoint',
                           data={'competition_id': str(self.comp['id']),
                                 'checkpoint_id': '1', 'number': '1', 'json': '1'})
        # Маршрут доступен: 200 JSON, а не redirect на /manual
        self.assertEqual(resp.status_code, 200)
        self.assertIn('application/json', resp.headers.get('Content-Type', ''))

    def test_timekeeper_can_undo_race_and_mark_dnf(self):
        rid, pid, hid = self._running_race()
        with self.conn:
            self.conn.execute(
                "INSERT INTO laps (race_id, lap_number, lap_time, user_login) "
                "VALUES (?, 1, ?, 'admin')", (rid, '2026-12-13T10:01:00'))
        keeper = self._timekeeper_client()
        undo = keeper.post(f'/manual/race/{rid}/undo')
        self.assertEqual(undo.status_code, 200)
        self.assertTrue(undo.get_json()['ok'], undo.get_json())
        self.assertIsNone(self.conn.execute(
            'SELECT id FROM laps WHERE race_id = ?', (rid,)).fetchone())
        dnf = keeper.post(f'/manual/race/{rid}/dnf')
        self.assertEqual(dnf.status_code, 200)
        self.assertTrue(dnf.get_json()['ok'], dnf.get_json())
        self.assertEqual(self.conn.execute(
            'SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'], 'dnf')

    def test_timekeeper_still_blocked_from_other_sections(self):
        keeper = self._timekeeper_client()
        for path in ('/races', f"/competitions/{self.comp['id']}"):
            resp = keeper.get(path)
            self.assertEqual(resp.status_code, 302, path)
            self.assertIn('/manual', resp.headers.get('Location', ''), path)

    # ---------- A6: публичная правка кругов ----------
    def _add_lap_type(self, name='Тестовый круг'):
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO lap_types (competition_id, name, length_km, sort_order) '
                'VALUES (?, ?, ?, 1)', (self.comp['id'], name, '2.5'))
        return cur.lastrowid

    def test_anonymous_cannot_edit_or_delete_laps(self):
        lap_id = self._add_lap_type()
        anon = self.public_client()
        anon.get('/c/' + self.comp['slug'])  # соревнование в сессии, но без входа
        save = anon.post(f"/competitions/{self.comp['id']}/laps/row",
                         data={'lap_id': lap_id, 'name': 'Взлом'})
        self.assertIn(save.status_code, (302, 401))
        delete = anon.post(f"/competitions/{self.comp['id']}/laps/{lap_id}/delete")
        self.assertIn(delete.status_code, (302, 401))
        row = self.conn.execute('SELECT name FROM lap_types WHERE id = ?', (lap_id,)).fetchone()
        self.assertEqual(row['name'], 'Тестовый круг')
        page = anon.get(f"/competitions/{self.comp['id']}/laps")
        self.assertIn(page.status_code, (302, 401))

    def test_admin_can_edit_and_delete_laps(self):
        lap_id = self._add_lap_type()
        self.login_admin()
        cid = self.comp['id']
        save = self.client.post(f'/competitions/{cid}/laps/row',
                                data={'lap_id': lap_id, 'name': 'Новый круг', 'length_km': '3'})
        self.assertEqual(save.status_code, 200)
        self.assertTrue(save.get_json()['ok'], save.get_json())
        self.assertEqual(self.conn.execute(
            'SELECT name FROM lap_types WHERE id = ?', (lap_id,)).fetchone()['name'], 'Новый круг')
        delete = self.client.post(f'/competitions/{cid}/laps/{lap_id}/delete')
        self.assertEqual(delete.status_code, 302)
        self.assertIsNone(self.conn.execute(
            'SELECT id FROM lap_types WHERE id = ?', (lap_id,)).fetchone())
