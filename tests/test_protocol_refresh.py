# -*- coding: utf-8 -*-
"""E1: автообновление стартового протокола без перезагрузки страницы.

Публичный протокол больше не использует `<meta http-equiv="refresh">`:
таблицы подменяются по fetch из лёгкого JSON-фрагмента с сохранением
scrollY. Внутренний протокол получил тот же механизм.
"""
from tests.support import ChronoTestCase


def _fragment_html(fragment):
    """HTML всех групп из JSON-фрагмента."""
    return '\n'.join(g['html'] for g in fragment['groups'])


class ProtocolRefreshPublicTest(ChronoTestCase):
    def _token(self, hid):
        return self.client.post(f'/heats/{hid}/startlist_link').get_json()['token']

    def test_public_page_has_no_meta_refresh(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        token = self._token(hid)
        html = self.public_client().get(f'/sl/{token}').get_data(as_text=True)
        self.assertNotIn('http-equiv="refresh"', html)
        self.assertNotIn('http-equiv=\'refresh\'', html)

    def test_public_page_has_fetch_refresh_and_scroll_restore(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        token = self._token(hid)
        html = self.public_client().get(f'/sl/{token}').get_data(as_text=True)
        self.assertIn('fetch(FRAGMENT_URL', html)
        self.assertIn('scrollTo(0, state.y)', html)
        self.assertIn('document.hidden', html)
        self.assertIn('visibilitychange', html)
        self.assertIn('beforeprint', html)
        self.assertIn('id="slt-updated"', html)
        self.assertIn('id="slt-groups"', html)

    def test_public_fragment_returns_table_rows_without_login(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        token = self._token(hid)
        resp = self.public_client().get(f'/sl/{token}/fragment')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('application/json', resp.headers.get('Content-Type', ''))
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['total'], 2)
        self.assertEqual([g['name'] for g in data['groups']], ['Категория А', 'Категория Б'])
        body = _fragment_html(data)
        self.assertIn('Первый Участник', body)
        self.assertIn('Второй Участник', body)
        self.assertIn('<table class="slt">', body)
        self.assertIn('slt-cards', body)
        self.assertRegex(data['updated'], r'^\d{2}:\d{2}:\d{2}$')
        self.assertTrue(data['revision'])

    def test_public_fragment_404_for_unknown_token(self):
        resp = self.public_client().get('/sl/no-such-token/fragment')
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.get_json()['ok'])

    def test_public_fragment_revision_changes_after_dns(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        token = self._token(hid)
        anon = self.public_client()
        before = anon.get(f'/sl/{token}/fragment').get_json()
        self.client.post(f'/heats/{hid}/set_dns', data={'pid': str(p2)})
        after = anon.get(f'/sl/{token}/fragment').get_json()
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertEqual(after['total'], before['total'] - 1)
        self.assertEqual(anon.get(f'/sl/{token}/fragment').get_json()['revision'],
                         after['revision'])

    def test_public_hub_fragment_works_without_login(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        resp = self.public_client().get(f"/p/{self.comp['slug']}/sl/{hid}/fragment")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertIn('Первый Участник', _fragment_html(data))

    def test_public_page_keeps_print_css_and_cards(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        token = self._token(hid)
        html = self.public_client().get(f'/sl/{token}').get_data(as_text=True)
        self.assertIn('.slt-cards { display: none !important; }', html)
        self.assertIn('.slt-scroll table.slt { display: table !important; }', html)
        self.assertIn('slt-card', html)
        self.assertIn('.slt-upd { display: none !important; }', html)


class ProtocolRefreshInternalTest(ChronoTestCase):
    def test_internal_page_has_auto_refresh(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        html = self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True)
        self.assertNotIn('http-equiv="refresh"', html)
        self.assertIn('fetch(FRAGMENT_URL', html)
        self.assertIn('/fragment', html)
        self.assertIn('setInterval(load, INTERVAL)', html)
        self.assertIn('scrollTo(0, state.y)', html)
        self.assertIn('id="slt-updated"', html)

    def test_internal_fragment_requires_login(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        resp = self.public_client().get(f'/heats/{hid}/startlist/fragment')
        self.assertIn(resp.status_code, (301, 302, 401))

    def test_internal_fragment_returns_rows(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        resp = self.client.get(f'/heats/{hid}/startlist/fragment')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertIn('Первый Участник', _fragment_html(data))
        self.assertIn('<table class="slt">', _fragment_html(data))

    def test_internal_page_keeps_toolbar_buttons(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        self.client.post(f'/heats/{hid}/startlist_link')
        html = self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True)
        self.assertIn(f'/heats/{hid}/startlist.pdf', html)
        self.assertIn(f'/heats/{hid}/startlist.xlsx', html)
        self.assertIn('window.print()', html)
        self.assertIn('Публичная страница', html)

    def test_internal_page_keeps_print_css(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        html = self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True)
        self.assertIn('.slt-cards { display: none !important; }', html)
        self.assertIn('.slt-scroll table.slt { display: table !important; }', html)


class ProtocolGroupingTest(ChronoTestCase):
    """Групповой старт: группировка по категориям сохранена (E2 не трогаем)."""

    def _mass_heat(self):
        self.login_admin()
        self.set_format('mass')
        cat_a = self.add_category('Категория А', 1, 1)
        cat_b = self.add_category('Категория Б', 1, 2)
        p1 = self.add_participant(1, 'Первый Участник', cat_a)
        p2 = self.add_participant(2, 'Второй Участник', cat_b)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2])
        return hid, p1, p2

    def test_page_groups_rows_by_category(self):
        hid, p1, p2 = self._mass_heat()
        html = self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True)
        pos_a = html.find('<h3 class="slt-cat">Категория А')
        pos_b = html.find('<h3 class="slt-cat">Категория Б')
        self.assertGreater(pos_a, -1)
        self.assertGreater(pos_b, -1)
        self.assertLess(pos_a, pos_b)

    def test_fragment_keeps_category_groups_order(self):
        hid, p1, p2 = self._mass_heat()
        data = self.client.get(f'/heats/{hid}/startlist/fragment').get_json()
        self.assertEqual([g['name'] for g in data['groups']],
                         ['Категория А', 'Категория Б'])
        self.assertEqual([g['count'] for g in data['groups']], [1, 1])
        self.assertRegex(data['updated'], r'^\d{2}:\d{2}:\d{2}$')
