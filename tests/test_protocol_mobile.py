# -*- coding: utf-8 -*-
"""Задача A (1.8.1): мобильный вид протокола финиша — карточки вместо скролла 980px."""
from tests.support import ChronoTestCase


class ProtocolMobileCardsTest(ChronoTestCase):
    def _finished_heat(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        self.board('begin')
        self.board('start')
        self.lap(1)
        return hid, p1, p2

    def test_cards_markup_present(self):
        self._finished_heat()
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('proto-cards', html)
        self.assertIn('proto-card', html)
        self.assertIn('pc-result', html)
        # десктопный бланк сохранён
        self.assertIn('proto-table', html)
        self.assertIn('ОФИЦИАЛЬНЫЙ ПРОТОКОЛ РЕЗУЛЬТАТОВ', html)

    def test_mobile_header_is_collapsed_details(self):
        self._finished_heat()
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('<details class="proto-head-mobile no-print">', html)
        self.assertIn('Жюри и данные трассы', html)
        # по умолчанию закрыт (нет атрибута open)
        self.assertNotIn('<details class="proto-head-mobile no-print" open', html)

    def test_pdf_hint_below_cards(self):
        self._finished_heat()
        html = self.client.get('/protocol').get_data(as_text=True)
        cards_pos = html.find('class="proto-cards')
        hint_pos = html.find('proto-mobile-hint')
        self.assertGreater(cards_pos, 0)
        self.assertGreater(hint_pos, cards_pos)

    def test_no_980_scroll_on_mobile(self):
        self._finished_heat()
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertNotIn('min-width: 980px', html)

    def test_print_hides_mobile_blocks(self):
        self._finished_heat()
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('.proto-cards, .proto-head-mobile { display: none !important; }', html)

    def test_pdf_still_ok(self):
        self._finished_heat()
        resp = self.client.get('/protocol.pdf')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data.startswith(b'%PDF-'))


class PublicStartlistMobileTest(ChronoTestCase):
    """Спринт C: публичный протокол использует общий каркас и не теряет карточки."""

    def _heat(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        self.board('begin')
        self.board('start')
        return hid, p1, p2

    def test_public_startlist_has_hub_header_and_mobile_cards(self):
        hid, _p1, _p2 = self._heat()
        slug = self.comp['slug']
        html = self.public_client().get(f'/p/{slug}/sl/{hid}').get_data(as_text=True)
        self.assertIn('← Соревнование', html)
        self.assertIn(f'href="/p/{slug}"', html)
        self.assertIn('public.css', html)
        self.assertIn('chrono-ui.css', html)
        self.assertIn('slt-cards', html)
        self.assertIn('slt-card', html)
        self.assertIn('id="slt-updated"', html)
        self.assertIn('viewport-fit=cover', html)

    def test_public_startlist_keeps_print_rules(self):
        hid, _p1, _p2 = self._heat()
        slug = self.comp['slug']
        html = self.public_client().get(f'/p/{slug}/sl/{hid}').get_data(as_text=True)
        self.assertIn('.slt-cards { display: none !important; }', html)
        self.assertIn('.slt-scroll table.slt { display: table !important; }', html)
        self.assertIn('.slt-upd { display: none !important; }', html)
        self.assertIn('@media print', html)
