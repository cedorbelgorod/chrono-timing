# -*- coding: utf-8 -*-
"""Задача E4: мобильный каркас base.html.

Проверяем три правки, которые наследуют все страницы:
- viewport-fit=cover (env(safe-area-inset-*) в шторках);
- тач-цели кнопок на сенсорных экранах (coarse);
- тач-цели шапки на узком экране (min-height в блоке max-width: 600px).
"""
import re

from tests.support import ChronoTestCase
from tests.ui_assets import ui_css, ui_js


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

    # ---------- B1: мобильная шапка ----------
    def test_mobile_burger_markup(self):
        header = self.html[self.html.find('<header>'):self.html.find('</header>')]
        self.assertIn('id="nav-toggle"', header)
        self.assertIn('class="nav-burger"', header)
        self.assertIn('aria-controls="main-nav"', header)
        self.assertIn('aria-expanded="false"', header)
        self.assertIn('aria-haspopup="true"', header)
        self.assertIn('☰', header)
        self.assertIn('<nav id="main-nav"', header)

    def test_narrow_hides_nav_until_toggle(self):
        rules = _rules(_media_block(self.css, '@media (max-width: 600px)'))
        self.assertIn('header nav', rules)
        self.assertIn('display: none', _norm(rules['header nav']))
        self.assertIn('header.nav-open nav', rules)
        self.assertIn('display: flex', _norm(rules['header.nav-open nav']))
        # на телефоне заголовок-логотип скрыт, строка держится на названии и роли
        self.assertIn('header h1', rules)
        self.assertIn('display: none', _norm(rules['header h1']))

    def test_mobile_header_has_single_row(self):
        narrow = _norm(_media_block(self.css, '@media (max-width: 600px)'))
        # .brand больше не занимает всю строку — он делит её с ☰ и бейджем роли
        rules = _rules(_media_block(self.css, '@media (max-width: 600px)'))
        self.assertIn('.brand', rules)
        self.assertIn('flex-wrap: nowrap', _norm(rules['.brand']))
        self.assertIn('flex: 1 1 auto', _norm(rules['.brand']))
        self.assertIn('.brand-comp', rules)
        self.assertIn('text-overflow: ellipsis', _norm(rules['.brand-comp']))
        self.assertIn('flex: 1 1 auto', _norm(rules['.brand-comp']))
        # меню-кнопка видна только в мобильном блоке
        self.assertIn('.nav-burger', rules)
        self.assertIn('display: inline-flex', _norm(rules['.nav-burger']))
        # сменить соревнование (⇄) и роль остаются в строке
        self.assertEqual(rules.get('.brand-switch', '').count('min-width: 44px'), 1)
        self.assertIn('min-height: 44px', _norm(rules['.brand-role'] + rules['.brand-switch']))

    def test_mobile_burger_js_toggle(self):
        js = ui_js()
        self.assertIn("getElementById('nav-toggle')", js)
        self.assertIn("classList.toggle('nav-open'", js)
        self.assertIn("setAttribute('aria-expanded'", js)
        self.assertIn("e.key === 'Escape'", js)

    def test_embed_hides_mobile_burger(self):
        self.assertIn('body.embed .nav-burger', self.css)

    # ---------- B3: coarse date/time и кнопки шапки ----------
    def test_coarse_covers_date_time_inputs(self):
        rules = _rules(_media_block(self.css, '@media (pointer: coarse)'))
        for selector in ('input[type=date]', 'input[type=time]'):
            self.assertIn(selector, rules, selector)
            body = _norm(rules[selector])
            self.assertIn('min-height: 44px', body, selector)
            self.assertIn('font-size: 16px', body, selector)

    def test_coarse_covers_header_buttons_and_menu_items(self):
        rules = _rules(_media_block(self.css, '@media (pointer: coarse)'))
        for selector in ('.nav-burger', '.brand-switch', '.nav-menu a', '.nav-menu button'):
            self.assertIn(selector, rules, selector)
            self.assertIn('min-height: 44px', _norm(rules[selector]), selector)
        self.assertIn('min-width: 44px', _norm(rules['.brand-switch']))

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
