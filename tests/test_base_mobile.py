# -*- coding: utf-8 -*-
"""Задача E4: мобильный каркас base.html.

Проверяем три правки, которые наследуют все страницы:
- viewport-fit=cover (env(safe-area-inset-*) в шторках);
- тач-цели кнопок на сенсорных экранах (coarse);
- тач-цели шапки на узком экране (min-height в блоке max-width: 600px).
"""
import re

from tests.support import ChronoTestCase
from tests.ui_assets import ui_css


def _media_block(html, query):
    """Содержимое @media-блока с учётом вложенных фигурных скобок."""
    start = html.find(query)
    if start < 0:
        raise AssertionError('не найден блок %s' % query)
    open_brace = html.find('{', start)
    if open_brace < 0:
        raise AssertionError('не найдена { после %s' % query)
    depth = 0
    for pos in range(open_brace, len(html)):
        ch = html[pos]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return html[open_brace + 1:pos]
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
                # объединяем правила с одинаковым селектором: каскад применяет
                # все объявления, а не только последнее
                rules[sel] = rules.get(sel, '') + body
        pos = end + 1
    return rules


def _norm(css):
    return re.sub(r'\s+', ' ', css)


class BaseMobileCssTest(ChronoTestCase):
    """Правила каркаса присутствуют в HTML любой страницы, наследующей base."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.html = self.client.get('/competitions').get_data(as_text=True)
        # каркасный CSS вынесен в static/chrono-ui.css (E4-perf)
        self.css = ui_css()

    # ---------- viewport ----------
    def test_viewport_has_viewport_fit_cover(self):
        meta = re.search(r'<meta[^>]*name="viewport"[^>]*>', self.html)
        self.assertIsNotNone(meta, 'нет meta viewport')
        self.assertIn('viewport-fit=cover', meta.group(0))

    # ---------- coarse: кнопки ----------
    def test_coarse_covers_action_buttons(self):
        rules = _rules(_media_block(self.css, '@media (pointer: coarse)'))
        for selector in ('.btn', '.btn-primary', '.btn-danger'):
            self.assertIn(selector, rules, selector)
            self.assertIn('min-height: 44px', _norm(rules[selector]), selector)

    def test_coarse_covers_icon_btn(self):
        rules = _rules(_media_block(self.css, '@media (pointer: coarse)'))
        self.assertIn('.icon-btn', rules)
        body = _norm(rules['.icon-btn'])
        self.assertIn('min-height: 44px', body)
        self.assertIn('min-width: 44px', body)

    # ---------- coarse + узкий экран: шапка ----------
    def test_coarse_covers_header_links(self):
        rules = _rules(_media_block(self.css, '@media (pointer: coarse)'))
        for selector in ('header nav > a', '.nav-toggle'):
            self.assertIn(selector, rules, selector)
            self.assertIn('min-height: 44px', _norm(rules[selector]), selector)

    def test_narrow_header_links_have_44px(self):
        """Блок 600px идёт позже coarse и задаёт padding; min-height должен
        быть объявлен в нём самом, иначе 28px-цель остаётся."""
        css = self.css
        coarse_pos = css.find('@media (pointer: coarse)')
        narrow_pos = css.find('@media (max-width: 600px)')
        self.assertGreaterEqual(coarse_pos, 0)
        self.assertGreater(narrow_pos, coarse_pos, '600px-блок должен идти после coarse')

        rules = _rules(_media_block(css, '@media (max-width: 600px)'))
        for selector in ('header nav > a', '.nav-toggle'):
            self.assertIn(selector, rules, selector)
            self.assertIn('min-height: 44px', _norm(rules[selector]), selector)
