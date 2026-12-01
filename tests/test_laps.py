# -*- coding: utf-8 -*-
"""Круги: параметры трассы и связь с категориями."""
from tests.support import ChronoTestCase, chrono


class LapTypesTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    def _laps(self):
        conn = chrono._connect(self.comp['path'])
        try:
            return conn.execute(
                'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY id',
                (self.cid,)).fetchall()
        finally:
            conn.close()

    def _cat(self, cat_id):
        conn = chrono._connect(self.comp['path'])
        try:
            return conn.execute('SELECT * FROM categories WHERE id = ?', (cat_id,)).fetchone()
        finally:
            conn.close()

    def test_default_lap_exists(self):
        laps = self._laps()
        self.assertEqual(len(laps), 1)
        self.assertEqual(laps[0]['name'], 'Круг 1')

    def test_lap_crud_and_category_binding(self):
        page = self.client.get(f'/competitions/{self.cid}/laps')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Круги', page.get_data(as_text=True))

        self.client.post(f'/competitions/{self.cid}/laps', data={
            'action': 'add', 'name': 'Круг А', 'length_km': '2,5',
            'hd': '40', 'ms': '20', 'ts': '60'})
        lap = next(x for x in self._laps() if x['name'] == 'Круг А')
        self.assertEqual(lap['length_km'], '2,5')

        self.client.post(f'/competitions/{self.cid}/categories', data={
            'name': 'Юноши', 'laps_total': '3', 'lap_type_id': str(lap['id']),
            'gender': ['M'], 'age_range': '9-10'})
        conn = chrono._connect(self.comp['path'])
        try:
            cat = conn.execute(
                "SELECT * FROM categories WHERE name = 'Юноши'").fetchone()
        finally:
            conn.close()
        self.assertEqual(cat['lap_type_id'], lap['id'])
        self.assertEqual(cat['laps_total'], 3)
        self.assertEqual(cat['lap_length'], '2,5')

        # изменение круга применяется к категории
        self.client.post(f'/competitions/{self.cid}/laps', data={
            'action': 'update', 'lap_id': str(lap['id']), 'name': 'Круг А',
            'length_km': '3,0', 'hd': '50', 'ms': '25', 'ts': '75'})
        cat = self._cat(cat['id'])
        self.assertEqual(cat['lap_length'], '3,0')
        self.assertEqual(cat['hd'], '50')

        page = self.client.get(f'/competitions/{self.cid}/categories').get_data(as_text=True)
        self.assertIn('Круг А', page)

    def test_lap_autosave_updates_category(self):
        lap = self._laps()[0]
        self.client.post(f'/competitions/{self.cid}/categories', data={
            'name': 'Авто', 'laps_total': '2', 'lap_type_id': str(lap['id'])})
        resp = self.client.post(f'/competitions/{self.cid}/laps/row', data={
            'lap_id': str(lap['id']), 'name': 'Круг 1', 'length_km': '4,2',
            'hd': '55', 'ms': '30', 'ts': '85'},
            headers={'X-Requested-With': 'fetch'})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        cat = self._cat(self.conn.execute(
            'SELECT id FROM categories ORDER BY id DESC LIMIT 1').fetchone()['id'])
        self.assertEqual(cat['lap_length'], '4,2')
        self.assertEqual(cat['hd'], '55')

    def test_category_autosave_accepts_lap_id_field(self):
        laps = self._laps()
        self.client.post(f'/competitions/{self.cid}/laps', data={
            'action': 'add', 'name': 'Второй', 'length_km': '5'})
        second = next(x for x in self._laps() if x['name'] == 'Второй')
        self.client.post(f'/competitions/{self.cid}/categories', data={
            'name': 'Категория', 'laps_total': '2', 'lap_type_id': str(laps[0]['id'])})
        cat = self.conn.execute(
            "SELECT * FROM categories WHERE name = 'Категория'").fetchone()
        resp = self.client.post(f'/competitions/{self.cid}/categories/row', data={
            'cat_id': str(cat['id']), 'name': 'Категория', 'laps': '2',
            'lap_id': str(second['id'])},
            headers={'X-Requested-With': 'fetch'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'])
        cat = self._cat(cat['id'])
        self.assertEqual(cat['lap_type_id'], second['id'])
        self.assertEqual(cat['lap_length'], '5')

    def test_used_lap_cannot_be_deleted(self):
        lap = self._laps()[0]
        self.client.post(f'/competitions/{self.cid}/categories', data={
            'name': 'Категория', 'laps_total': '1', 'lap_type_id': str(lap['id'])})
        self.client.post(f'/competitions/{self.cid}/laps/{lap["id"]}/delete')
        self.assertEqual(len(self._laps()), 1)

    def test_readiness_shows_laps(self):
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertIn('status-strip', html)
        self.assertIn('Круги', html)

    def test_laps_page_uses_shared_table(self):
        html = self.client.get(f'/competitions/{self.cid}/laps').get_data(as_text=True)
        self.assertIn('class="data-table"', html)
        self.assertIn('icon-btn trash del-btn', html)
        self.assertIn('id="lap-status"', html)
