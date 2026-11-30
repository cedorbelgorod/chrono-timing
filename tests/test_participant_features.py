# -*- coding: utf-8 -*-
"""Стартовый взнос и регистронезависимый поиск участников."""
import io

from openpyxl import load_workbook

from tests.support import ChronoTestCase


class ParticipantFeaturesTest(ChronoTestCase):
    def _participant(self, number, name, city=None, team=None, fee=0, category_id=None):
        cat = category_id if category_id is not None else self.add_category('Тестовая', laps=2)
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO participants (competition_id, number, full_name, gender, category_id, '
                'city, team, fee_paid) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (self.comp['id'], number, name, 'M', cat, city, team, fee))
        return cur.lastrowid

    def test_fee_paid_checkbox_and_export(self):
        self.login_admin()
        pid = self._participant(7, 'Лопин Антон', 'Белгород', 'Лично', fee=1)
        html = self.client.get(f"/competitions/{self.comp['id']}").get_data(as_text=True)
        self.assertIn(f'name="fee_paid_{pid}"', html)
        self.assertRegex(html, rf'name="fee_paid_{pid}"[^>]*checked')

        resp = self.client.get(f"/competitions/{self.comp['id']}/participants/export.xlsx")
        ws = load_workbook(io.BytesIO(resp.data)).active
        rows = list(ws.iter_rows(values_only=True))
        self.assertEqual(rows[0][-1], 'Стартовый взнос')
        self.assertIn((7, 'Лопин Антон', None, 'М', 'Тестовая', 'Белгород', 'Лично', 'Да'), rows)

    def test_manual_add_saves_city_team_fee(self):
        self.login_admin()
        cat = self.add_category('Тестовая', laps=2)
        resp = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'number': '12', 'full_name': 'Иванов Иван', 'birth_year': '2010',
                  'category_id': str(cat), 'gender': 'M', 'city': 'Белгород',
                  'team': 'Клуб', 'fee_paid': '1'})
        self.assertEqual(resp.status_code, 302)
        row = self.conn.execute(
            'SELECT city, team, fee_paid FROM participants WHERE competition_id = ? AND number = 12',
            (self.comp['id'],)).fetchone()
        self.assertEqual((row['city'], row['team'], row['fee_paid']), ('Белгород', 'Клуб', 1))

    def test_add_form_has_people_autocomplete_and_fields(self):
        self.login_admin()
        self.add_category('Тестовая')
        html = self.client.get(f"/competitions/{self.comp['id']}").get_data(as_text=True)
        self.assertIn('people.js', html)
        self.assertIn('PeopleAC.attach', html)
        self.assertIn('name="city"', html)
        self.assertIn('name="team"', html)
        self.assertIn('подскажем из базы', html)

    def test_city_team_filter_case_insensitive(self):
        self.login_admin()
        self._participant(7, 'Лопин Антон', 'Белгород', 'Клуб')
        for query, needle in (
                ('city=белгород', 'Лопин Антон'),
                ('city=БЕЛГОРОД', 'Лопин Антон'),
                ('team=клуб', 'Лопин Антон'),
                ('team=КЛУБ', 'Лопин Антон')):
            html = self.client.get(
                f"/competitions/{self.comp['id']}?{query}").get_data(as_text=True)
            self.assertIn(needle, html, query)

    def test_numbers_search_case_insensitive(self):
        self.login_admin()
        self._participant(7, 'Иванов Иван')
        html = self.client.get(
            f"/competitions/{self.comp['id']}/numbers?q=иВаН").get_data(as_text=True)
        self.assertIn('Иванов Иван', html)

    def test_row_autosave_unchecks_fee(self):
        self.login_admin()
        pid = self._participant(7, 'Лопин Антон', 'Белгород', 'Лично', fee=1)
        resp = self.client.post(
            f"/competitions/{self.comp['id']}/participants/row",
            data={'pid': str(pid), 'number': '7', 'full_name': 'Лопин Антон',
                  'gender': 'M', 'fee_paid': '0'})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['ok'])
        row = self.conn.execute('SELECT fee_paid FROM participants WHERE id = ?', (pid,)).fetchone()
        self.assertEqual(row['fee_paid'], 0)

    def test_category_count_links_to_filtered_participants(self):
        self.login_admin()
        cat = self.add_category('Тестовая', laps=2)
        self._participant(7, 'Лопин Антон', category_id=cat)
        html = self.client.get(
            f"/competitions/{self.comp['id']}/categories").get_data(as_text=True)
        self.assertIn(f"/competitions/{self.comp['id']}?cat={cat}", html)

    def test_people_search_case_insensitive(self):
        from chrono.people import _people_db
        conn = _people_db()
        try:
            with conn:
                conn.execute(
                    'INSERT INTO people (full_name, name_key, birth_year, city, team, gender) '
                    'VALUES (?, ?, ?, ?, ?, ?)',
                    ('Иванов Иван', 'иванов иван', 2010, 'Белгород', 'Клуб', 'M'))
        finally:
            conn.close()
        data = self.public_client().get('/api/people?q=ИВАНОВ').get_json()
        self.assertEqual(data['items'][0]['full_name'], 'Иванов Иван')
