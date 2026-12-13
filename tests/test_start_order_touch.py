# -*- coding: utf-8 -*-
"""B1/B2/B9: порядок очереди пальцем, тач-цели и индикатор связи на /races.

Проверяем разметку и CSS-правила, а не поведение браузера:
- в pending-старте у ожидающих есть ↑↓ с data-pid, в running — нет
  (порядок зафиксирован, сервер отклонит уже стартовавших);
- есть кнопки сброса порядка на /reset_order;
- ручка drag&drop скрыта на (pointer: coarse), тач-цели действий судьи ≥44px;
- индикатор связи присутствует в шапке блока стартов.
"""
import os
import re

from tests.support import BASE, ChronoTestCase


def _media_block(css, query):
    """Содержимое @media-блока с учётом вложенных фигурных скобок."""
    start = css.find(query)
    if start < 0:
        raise AssertionError('не найден блок %s' % query)
    open_brace = css.find('{', start)
    if open_brace < 0:
        raise AssertionError('не найдена { после %s' % query)
    depth = 0
    for pos in range(open_brace, len(css)):
        ch = css[pos]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return css[open_brace + 1:pos]
    raise AssertionError('не закрыт блок %s' % query)


def _rules(block):
    """{нормализованный селектор: тело правила} для простого CSS-блока."""
    block = re.sub(r'/\*.*?\*/', '', block, flags=re.S)
    rules = {}
    pos = 0
    while True:
        open_brace = block.find('{', pos)
        if open_brace < 0:
            break
        selector = block[pos:open_brace]
        depth = 0
        end = len(block)
        for i in range(open_brace, len(block)):
            if block[i] == '{':
                depth += 1
            elif block[i] == '}':
                depth -= 1
                if depth == 0:
                    end = i
                    break
        body = block[open_brace + 1:end]
        for sel in selector.split(','):
            sel = ' '.join(sel.split())
            if sel:
                rules[sel] = rules.get(sel, '') + body
        pos = end + 1
    return rules


def _norm(css):
    return re.sub(r'\s+', ' ', css)


def _move_buttons(html):
    return re.findall(r'<button[^>]*class="so-move-btn[^"]*"[^>]*>', html)


def _reset_buttons(html):
    return re.findall(r'<button[^>]*class="so-reset"[^>]*>', html)


class StartOrderTouchTest(ChronoTestCase):
    def _mass_heat(self, riders=3):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        pids = [self.add_participant(i + 1, f'Гонщик {i + 1}', cat) for i in range(riders)]
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, pids)
        return hid, pids

    # ---------- B1: стрелки↑↓ ----------
    def test_pending_has_move_buttons_with_pid(self):
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        buttons = _move_buttons(html)
        # по две стрелки на каждого ожидающего
        self.assertEqual(len(buttons), len(pids) * 2, buttons)
        for pid in pids:
            self.assertIn('data-pid="%s"' % pid, html)
        self.assertIn('data-dir="up"', html)
        self.assertIn('data-dir="down"', html)
        self.assertIn('class="so-move"', html)

    def test_itt_pending_has_move_buttons(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        html = self.client.get('/races').get_data(as_text=True)
        self.assertEqual(len(_move_buttons(html)), 4, _move_buttons(html))

    def test_running_has_no_move_buttons(self):
        """Порядок зафиксирован: сервер отклонил бы уже стартовавших."""
        hid, pids = self._mass_heat()
        self.client.post(f'/heats/{hid}/start')
        self.assertEqual(self.heat(hid)['status'], 'running')
        html = self.client.get('/races').get_data(as_text=True)
        self.assertEqual(_move_buttons(html), [], 'стрелки не должны появляться в running')
        self.assertEqual(_reset_buttons(html), [], 'сброс порядка в running недоступен')

    def test_fragment_keeps_move_buttons_for_pending(self):
        """Автообновление (format=json) не должно терять стрелки."""
        hid, pids = self._mass_heat()
        data = self.client.get('/races/data?format=json').get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(len(_move_buttons(data['html'])), len(pids) * 2)

    # ---------- B1: сброс порядка ----------
    def test_pending_has_reset_order_buttons(self):
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        buttons = _reset_buttons(html)
        self.assertEqual(len(buttons), 2, buttons)
        self.assertIn('data-mode="number"', html)
        self.assertIn('data-mode="category"', html)
        self.assertIn('↺ По номеру', html)
        self.assertIn('↺ По группе', html)

    def test_reset_order_endpoint_still_used(self):
        """Кнопки ведут на существующий /reset_order и сервер отвечает ok."""
        hid, pids = self._mass_heat()
        resp = self.client.post(f'/heats/{hid}/reset_order', data={'mode': 'number'})
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['mode'], 'number')

    # ---------- B1: удержание несохранённого порядка ----------
    def test_unsaved_order_kept_in_dom_and_retry_visible(self):
        """При обрыве сети порядок не откатывается: есть data-unsaved и «Повторить»."""
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('class="so-retry"', html)
        self.assertIn('Повторить', html)
        self.assertIn('.so[data-unsaved="1"]', html)
        self.assertIn('setUnsaved(true)', html)
        self.assertIn('Не сохранено — повторить', html)

    # ---------- B1/B2: CSS ----------
    def _template_css(self):
        path = os.path.join(BASE, 'templates', 'races.html')
        with open(path, encoding='utf-8') as fh:
            return fh.read()

    def test_so_handle_hidden_on_coarse(self):
        rules = _rules(_media_block(self._template_css(), '@media (pointer: coarse)'))
        self.assertIn('.so-handle', rules)
        self.assertIn('display: none', _norm(rules['.so-handle']))

    def test_touch_targets_44px_on_coarse(self):
        rules = _rules(_media_block(self._template_css(), '@media (pointer: coarse)'))
        for selector in ('.collapse-btn', '.heat-startlist', '.so-key',
                         '.so-reset', '.so-move-btn', '.heat-start-edit', '.dnf-check'):
            self.assertIn(selector, rules, selector)
            body = _norm(rules[selector])
            self.assertIn('min-height: 44px', body, selector)
            self.assertIn('min-width: 44px', body, selector)
        # сами стрелки — крупные квадраты, а не только общий min-height
        self.assertIn('width: 44px', _norm(rules['.so-move-btn']))
        self.assertIn('height: 44px', _norm(rules['.so-move-btn']))

    # ---------- B9: индикатор связи ----------
    def test_connection_indicator_present(self):
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('id="races-conn"', html)
        self.assertIn('races-conn', html)
        self.assertIn('нет связи, данные устарели', html)
        self.assertIn("addEventListener('online'", html)
        self.assertIn("addEventListener('offline'", html)
        self.assertIn('lastOkAt', html)
        self.assertIn('markFail', html)
