# -*- coding: utf-8 -*-
"""Сортировка стартов по умолчанию: настройка и применение к новым стартам."""
from tests.support import ChronoTestCase

from chrono.settings import get_cached_setting
from chrono.timing import DEFAULT_START_ORDER


class DefaultStartOrderTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_default_value_in_settings(self):
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertIn(DEFAULT_START_ORDER, html)
        # порядок чипов: категория → рейтинг → ФИО → номер
        idx = [html.find(f'data-mode="{mode}"') for mode in ('category', 'rating', 'name', 'number')]
        self.assertTrue(all(i != -1 for i in idx))
        self.assertEqual(idx, sorted(idx))

    def test_save_normalizes_and_clamps(self):
        resp = self.client.post('/competition/start-order',
                                data={'default_start_order': 'rating:desc'},
                                headers={'X-Requested-With': 'fetch'})
        self.assertTrue(resp.get_json()['ok'])
        value = get_cached_setting('default_start_order', '')
        self.assertTrue(value.startswith('rating:desc'))
        for mode in ('category', 'name', 'number'):
            self.assertIn(mode + ':', value)

    def test_heat_create_without_form_value_uses_default(self):
        cat = self.add_category('Категория', 1, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        self.client.post('/races/create_heat', data={
            'competition_id': self.comp['id'],
            'participant_ids': [p1],
            'min_lap_time': '5',
        })
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['start_order'], DEFAULT_START_ORDER)

    def test_heat_create_uses_default_order(self):
        cat = self.add_category('Категория', 1, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        resp = self.client.post('/races/create_heat', data={
            'competition_id': self.comp['id'],
            'participant_ids': [p1, p2],
            'start_order': 'default',
            'min_lap_time': '5',
        })
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute('SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['start_order'], DEFAULT_START_ORDER)
