# -*- coding: utf-8 -*-
"""Отсечки: каталог, выбор для старта, ручные отметки и доли круга."""

from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class CheckpointsTest(ChronoTestCase):
    def _cp(self, name):
        row = self.conn.execute('SELECT * FROM checkpoints WHERE name = ? ORDER BY id DESC LIMIT 1',
                                (name,)).fetchone()
        return row

    def _add_cp(self, name, pct='', order=10):
        self.login_admin()
        self.client.post('/checkpoints/save', data={
            'name': name, 'sort_order': str(order), 'relative_pct': pct,
            'active': '1'})
        return self._cp(name)

    def _race(self):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', 2, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(minutes=10)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running', format = 'itt', min_lap_time = 0 WHERE id = ?", (hid,))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                'start_time, status) VALUES (?, ?, ?, ?, ?, ?, \'running\')',
                (pid, cid, hid, 2, 2, _iso(start)))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        return hid, rid

    def test_checkpoint_crud_and_auto_percent(self):
        cp1 = self._add_cp('Мост', '25', 10)
        self.assertEqual(cp1['relative_pct'], 25)
        self.assertEqual(cp1['relative_pct_manual'], 1)
        cp2 = self._add_cp('Холм', '', 20)
        self.assertAlmostEqual(cp2['relative_pct'], 62.5, places=3)
        self.assertEqual(cp2['relative_pct_manual'], 0)
        html = self.client.get('/checkpoints').get_data(as_text=True)
        self.assertIn('Мост', html)
        self.assertIn('Холм', html)

    def test_checkpoints_reorder(self):
        cp1 = self._add_cp('Мост', '30', 10)
        cp2 = self._add_cp('Холм', '70', 20)
        hid, rid = self._race()
        html = self.client.get('/checkpoints').get_data(as_text=True)
        self.assertIn('drag-handle', html)
        resp = self.client.post('/checkpoints/reorder', data={'order': f"{cp2['id']},{cp1['id']}"})
        self.assertTrue(resp.get_json()['ok'])
        rows = self.conn.execute('SELECT id, sort_order FROM checkpoints WHERE id IN (?, ?) ORDER BY sort_order',
                                 (cp1['id'], cp2['id'])).fetchall()
        self.assertEqual([r['id'] for r in rows], [cp2['id'], cp1['id']])
        self.assertEqual([r['sort_order'] for r in rows], [1, 2])

    def test_checkpoint_table_autosaves_without_save_button(self):
        cp = self._add_cp('Мост', '50', 10)
        html = self.client.get('/checkpoints').get_data(as_text=True)
        self.assertNotIn('💾', html)
        self.assertIn('data-cp-row', html)
        resp = self.client.post('/checkpoints/row', data={
            'checkpoint_id': str(cp['id']), 'name': 'Новый мост',
            'sort_order': '2', 'relative_pct': '55', 'active': '1'})
        self.assertTrue(resp.get_json()['ok'])
        row = self.conn.execute('SELECT * FROM checkpoints WHERE id = ?', (cp['id'],)).fetchone()
        self.assertEqual(row['name'], 'Новый мост')
        self.assertAlmostEqual(row['relative_pct'], 55)

    def test_checkpoint_percent_must_grow(self):
        cp1 = self._add_cp('Мост', '70', 10)
        cp2 = self._add_cp('Холм', '30', 20)
        # invalid order is not saved at all
        self.assertAlmostEqual(cp1['relative_pct'], 70)
        self.assertIsNone(cp2)

    def _select_cp(self, hid, *ids):
        with self.conn:
            self.conn.execute('DELETE FROM heat_checkpoints WHERE heat_id = ?', (hid,))
            for cid in ids:
                self.conn.execute('INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)',
                                  (hid, cid))

    def test_checkpoints_selected_on_heat_creation(self):
        cp = self._add_cp('Мост', '50')
        self.login_admin()
        cat = self.add_category('Категория', 2, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']), 'name': 'Новый старт',
            'participant_ids': [str(pid)], 'min_lap_time': '0',
            'checkpoint_id': [str(cp['id'])]})
        hid = self.conn.execute('SELECT MAX(id) FROM heats').fetchone()[0]
        rows = self.conn.execute('SELECT checkpoint_id FROM heat_checkpoints WHERE heat_id = ?', (hid,)).fetchall()
        self.assertEqual([r['checkpoint_id'] for r in rows], [cp['id']])
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('ch-cp-params', html)
        self.assertIn('Мост', html)

    def test_checkpoint_selected_for_heat(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'pending' WHERE id = ?", (hid,))
        resp = self.client.post(f'/heats/{hid}/checkpoints', data={'checkpoint_id': str(cp['id'])})
        self.assertEqual(resp.status_code, 302)
        rows = self.conn.execute('SELECT * FROM heat_checkpoints WHERE heat_id = ?', (hid,)).fetchall()
        self.assertEqual([r['checkpoint_id'] for r in rows], [cp['id']])
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (hid,))

    def test_manual_checkpoint_marks_next_lap(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        resp = self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7', 'json': '1'})
        data = resp.get_json()
        self.assertTrue(data['ok'], data)
        self.assertEqual(data['lap'], 1)
        self.assertFalse(data['is_finish_lap'])
        # second mark: same point, next lap
        resp = self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7', 'json': '1'})
        data = resp.get_json()
        self.assertTrue(data['ok'], data)
        self.assertEqual(data['lap'], 2)
        self.assertTrue(data['is_finish_lap'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 2)

    def test_manual_page_uses_selected_checkpoint(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        html = self.client.get(f'/manual?point={cp["id"]}').get_data(as_text=True)
        self.assertIn('МОСТ', html)
        self.assertIn('Мост', html)
        self.assertIn(f'name="checkpoint_id" value="{cp["id"]}"', html)
        self.assertNotIn('ВВОД</button>', html)

    def test_checkpoint_chart_and_public_api(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7', 'json': '1'})
        chart = self.client.get(f'/results/chart?cid={self.comp["id"]}&target=heat:{hid}').get_json()
        self.assertTrue(chart['checkpoints'])
        self.assertTrue(chart['categories'][0]['rows'][0]['splits'])
        public = self.public_client().get(
            f'/p/{self.comp["slug"]}/results/chart?target=heat:{hid}').get_json()
        self.assertTrue(public['checkpoints'])

    def test_offline_checkpoint_and_dnf_events(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        cid = self.comp['id']
        resp = self.client.post('/api/offline/sync', json={
            'events': [{
                'uuid': 'cp-event-1', 'raw_input': '7', 'kind': 'checkpoint',
                'checkpoint_id': str(cp['id']), 'competition_id': str(cid),
                'created_at': datetime.now().isoformat(),
            }]})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertTrue(resp.get_json()['applied'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 1)
        resp = self.client.post('/api/offline/sync', json={
            'events': [{
                'uuid': 'dnf-event-1', 'raw_input': '7', 'kind': 'dnf',
                'competition_id': str(cid), 'created_at': datetime.now().isoformat(),
            }]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.conn.execute(
            'SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'], 'dnf')

    def test_judge_checkpoint_restriction(self):
        cp1 = self._add_cp('Мост', '30', 10)
        cp2 = self._add_cp('Холм', '70', 20)
        hid, rid = self._race()
        self._select_cp(hid, cp1['id'], cp2['id'])
        self.client.post('/users/add', data={
            'username': 'pointjudge', 'password': 'pass1234', 'role': 'judge'})
        uid = self.conn.execute("SELECT id FROM users WHERE username = 'pointjudge'").fetchone()['id']
        self.client.post('/users/checkpoints', data={f'cp_{uid}': str(cp1['id'])})
        judge = self.public_client()
        judge.get(f'/c/{self.comp["slug"]}')
        judge.post('/login', data={'username': 'pointjudge', 'password': 'pass1234'})
        html = judge.get(f'/manual?point={cp1["id"]}').get_data(as_text=True)
        self.assertIn('Мост', html)
        denied = judge.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp2['id']),
            'number': '7', 'json': '1'}).get_json()
        self.assertFalse(denied['ok'])
        allowed = judge.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp1['id']),
            'number': '7', 'json': '1'}).get_json()
        self.assertTrue(allowed['ok'])

    def test_checkpoint_undo_and_dnf(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7', 'json': '1'})
        undo = self.client.post(f'/manual/race/{rid}/undo?checkpoint_id={cp["id"]}').get_json()
        self.assertTrue(undo['ok'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_splits WHERE race_id = ?', (rid,)).fetchone()[0], 0)
        dnf = self.client.post(f'/manual/race/{rid}/dnf').get_json()
        self.assertTrue(dnf['ok'])
        self.assertEqual(self.conn.execute('SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'], 'dnf')

    def test_heat_and_users_pages_render_checkpoints(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        races = self.client.get('/races').get_data(as_text=True)
        self.assertIn('Мост', races)
        users = self.client.get('/users').get_data(as_text=True)
        self.assertIn('Доступ к отсечкам', users)

    def test_manual_point_chooser_on_first_open(self):
        cp1 = self._add_cp('Мост', '30', 10)
        cp2 = self._add_cp('Холм', '70', 20)
        hid, rid = self._race()
        self._select_cp(hid, cp1['id'], cp2['id'])
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('Где вы стоите?', html)
        self.assertIn(cp1['name'], html)
        self.assertIn(cp2['name'], html)
        picked = self.client.get(f'/manual?point={cp1["id"]}').get_data(as_text=True)
        self.assertNotIn('Где вы стоите?', picked)
        self.assertIn('МОСТ 1', picked)

    def test_used_checkpoint_cannot_be_deleted(self):
        cp = self._add_cp('Мост', '50')
        hid, rid = self._race()
        self._select_cp(hid, cp['id'])
        self.client.post('/manual/checkpoint', data={
            'competition_id': str(self.comp['id']), 'checkpoint_id': str(cp['id']),
            'number': '7', 'json': '1'})
        self.client.post('/checkpoints/delete', data={'checkpoint_id': str(cp['id'])})
        self.assertIsNotNone(self._cp('Мост'))
