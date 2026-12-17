# -*- coding: utf-8 -*-
"""Выбор круга категории — прямо в основной таблице, без модалки."""
import re

from tests.support import ChronoTestCase


class CategoryInlineLapTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    def _add_lap(self, name, length_km=''):
        self.client.post(f'/competitions/{self.cid}/laps', data={
            'action': 'add', 'name': name, 'length_km': length_km})

    def _create_category(self, name, lap_id, laps='2'):
        self.client.post(f'/competitions/{self.cid}/categories', data={
            'name': name, 'laps_total': laps, 'lap_type_id': str(lap_id),
            'gender': ['M'], 'age_range': '9-10'})
        return self.conn.execute(
            'SELECT * FROM categories WHERE competition_id = ? AND name = ?',
            (self.cid, name)).fetchone()

    def _page(self):
        return self.client.get(f'/competitions/{self.cid}/categories').get_data(as_text=True)

    def _row(self, html, cat_id):
        m = re.search(
            r'<tr class="cat-row[^"]*"[^>]*data-id="%d"[^>]*>(.*?)</tr>' % cat_id,
            html, re.S)
        self.assertIsNotNone(m, cat_id)
        return m.group(1)

    def test_regular_category_has_inline_lap_select_in_main_table(self):
        first = self.conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY id LIMIT 1',
            (self.cid,)).fetchone()
        self._add_lap('Большой круг', '2,5')
        second = self.conn.execute(
            "SELECT * FROM lap_types WHERE competition_id = ? AND name = 'Большой круг'",
            (self.cid,)).fetchone()
        cat = self._create_category('Юноши', second['id'], '3')
        html = self._page()
        row = self._row(html, cat['id'])
        cell = re.search(r'<td class="td-laps".*?</td>', row, re.S).group(0)
        self.assertIn('class="row-input lap-select"', cell)
        self.assertIn('name="cat_%d_lap_id"' % cat['id'], cell)
        self.assertIn('name="cat_%d_laps"' % cat['id'], cell)
        self.assertRegex(cell, r'<option value="%d"\s+selected>' % second['id'])
        self.assertIn('Большой круг · 2,5 км', cell)
        # Один и тот же параметр формы не должен дублироваться в модалке.
        self.assertEqual(html.count('name="cat_%d_lap_id"' % cat['id']), 1)
        self.assertNotIn('cat-lap-name', html)
        self.assertNotIn('data-cat-lap', html)
        # Число кругов остаётся отдельным быстрым контролом рядом.
        self.assertIn('class="laps-edit"', cell)
        self.assertIn('class="stepper"', cell)
        self.assertIn('value="3"', cell)
        self.assertNotIn('<option value="%d" selected>' % first['id'], cell)
        self.assertIn('title="Условия категории: пол и возраст"', row)
        self.assertNotIn('пол, годы рождения, трасса', row)

    def test_main_table_lap_select_is_saved_by_regular_form_post(self):
        first = self.conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY id LIMIT 1',
            (self.cid,)).fetchone()
        self._add_lap('Большой круг', '2,5')
        second = self.conn.execute(
            "SELECT * FROM lap_types WHERE competition_id = ? AND name = 'Большой круг'",
            (self.cid,)).fetchone()
        cat = self._create_category('Девушки', first['id'], '3')
        resp = self.client.post(
            f'/competitions/{self.cid}/categories/save_all', data={
                f'cat_{cat["id"]}_name': cat['name'],
                f'cat_{cat["id"]}_sort': str(cat['sort_order'] or cat['id']),
                f'cat_{cat["id"]}_laps': '3',
                f'cat_{cat["id"]}_lap_id': str(second['id']),
                f'cat_{cat["id"]}_gender': ['M'],
                f'cat_{cat["id"]}_age_range': '9-10',
            })
        self.assertEqual(resp.status_code, 302)
        saved = self.conn.execute(
            'SELECT * FROM categories WHERE id = ?', (cat['id'],)).fetchone()
        self.assertEqual(saved['lap_type_id'], second['id'])
        self.assertEqual(saved['laps_total'], 3)
        self.assertEqual(saved['lap_length'], '2,5')
        # После перезагрузки выбран именно новый круг.
        cell = re.search(
            r'<td class="td-laps".*?</td>', self._row(self._page(), cat['id']), re.S).group(0)
        self.assertRegex(cell, r'<option value="%d"\s+selected>' % second['id'])

    def test_triathlon_still_has_inline_distance_select(self):
        first = self.conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY id LIMIT 1',
            (self.cid,)).fetchone()
        cat = self._create_category('Триатлон', first['id'], '1')
        with self.conn:
            self.conn.execute(
                "UPDATE competitions SET kind = 'triathlon' WHERE id = ?", (self.cid,))
        html = self._page()
        row = self._row(html, cat['id'])
        cell = re.search(r'<td class="td-laps".*?</td>', row, re.S).group(0)
        self.assertIn('class="row-input distance-select"', cell)
        self.assertIn('name="cat_%d_distance_id"' % cat['id'], cell)
        self.assertNotIn('lap-select', cell)
