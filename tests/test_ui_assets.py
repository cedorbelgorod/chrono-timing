# -*- coding: utf-8 -*-
"""Задача E4-perf: каркасные CSS/JS вынесены из base.html в static/.

Проверяем:
* base.html подключает ``chrono-ui.css`` и ``chrono-ui.js`` с ``?v=``;
* анти-мигание темы осталось inline в <head> и идёт до CSS;
* inline-<style> и body-<script> из каркаса больше не дублируются в HTML;
* в static-файлах есть токены, media и глобальные функции каркаса;
* sw.js прекэширует новые файлы и поднял версию кэша;
* страницы реально рендерятся (200) и содержат ссылки на ассеты.

Тесты не запускают браузер и не проверяют визуальный вид — только контракт
подключения и сохранность перенесённого кода.
"""
import re
import unittest
from pathlib import Path

from chrono.version import VERSION
from tests.support import ChronoTestCase

BASE = Path(__file__).resolve().parents[1]
BASE_HTML_PATH = BASE / 'templates' / 'base.html'
CSS_PATH = BASE / 'static' / 'chrono-ui.css'
JS_PATH = BASE / 'static' / 'chrono-ui.js'
SW_PATH = BASE / 'static' / 'sw.js'

BASE_HTML = BASE_HTML_PATH.read_text(encoding='utf-8')
CSS = CSS_PATH.read_text(encoding='utf-8')
JS = JS_PATH.read_text(encoding='utf-8')
SW = SW_PATH.read_text(encoding='utf-8')

CSS_LINK = "{{ url_for('static', filename='chrono-ui.css') }}?v={{ ui_version }}"
JS_LINK = "{{ url_for('static', filename='chrono-ui.js') }}?v={{ ui_version }}"


def _precache_block():
    start = SW.index('const PRECACHE_URLS = [')
    end = SW.index('];', start)
    return SW[start:end]


class UiAssetsStaticTest(unittest.TestCase):
    """Статические контракты base.html и вынесенных файлов."""

    def test_base_links_css_with_version(self):
        self.assertIn(CSS_LINK, BASE_HTML)

    def test_base_links_js_with_version(self):
        self.assertIn(JS_LINK, BASE_HTML)

    def test_anti_flash_theme_stays_inline_in_head(self):
        head = BASE_HTML.split('</head>', 1)[0]
        self.assertIn("localStorage.getItem('chrono_theme')", head)
        self.assertIn("setAttribute('data-theme'", head)
        # тема должна выставиться раньше, чем браузер запросит каркасный CSS
        self.assertLess(
            head.index("localStorage.getItem('chrono_theme')"),
            head.index('chrono-ui.css'),
        )

    def test_no_inline_style_left_in_base(self):
        self.assertNotIn('<style', BASE_HTML)

    def test_only_anti_flash_inline_script_left(self):
        """В base.html остался ровно один bare <script> — анти-мигание темы."""
        self.assertEqual(BASE_HTML.count('<script>'), 1)
        head = BASE_HTML.split('</head>', 1)[0]
        self.assertIn('<script>', head)
        self.assertNotIn('<script>', BASE_HTML.split('</head>', 1)[1])

    def test_body_scripts_load_from_static(self):
        body = BASE_HTML.split('</head>', 1)[1]
        self.assertIn('chrono-ui.js', body)
        # каркасный скрипт подключён до </body>, т.е. после DOM
        self.assertLess(body.index('chrono-ui.js'), body.index('</body>'))


class UiAssetsCssTest(unittest.TestCase):
    """Перенесённый CSS содержит дизайн-систему, компоненты и media."""

    def test_tokens_present(self):
        for token in ('--surface:', '--bg:', '--text:', '--primary:'):
            self.assertIn(token, CSS, token)
        self.assertIn('[data-theme="dark"]', CSS)

    def test_media_queries_present(self):
        self.assertIn('@media', CSS)
        for query in ('(pointer: coarse)', '(max-width: 600px)',
                      '(prefers-reduced-motion: reduce)'):
            self.assertIn('@media %s' % query, CSS)

    def test_core_components_present(self):
        for selector in ('.net-strip', '.ui-confirm-overlay', '.nav-menu', '.card'):
            self.assertIn(selector, CSS, selector)

    def test_mobile_header_and_compnav_rules_present(self):
        for selector in ('.nav-burger', 'header.nav-open nav',
                         '.comp-nav.has-fade-left', '.comp-nav.has-fade-right'):
            self.assertIn(selector, CSS, selector)
        self.assertIn('scroll-snap-type', CSS)


class UiAssetsJsTest(unittest.TestCase):
    """Перенесённый JS сохраняет глобальные точки входа и порядок блоков."""

    def test_global_entry_points_present(self):
        for marker in ('window.uiConfirm', 'window.uiHeatFinish', 'window.wrapTables'):
            self.assertIn(marker, JS, marker)

    def test_framework_blocks_present(self):
        for marker in ('data-autosave-url', 'net-strip', 'centerActiveNav',
                       'visualViewport', 'theme-toggle',
                       "navigator.serviceWorker.register('/sw.js')",
                       'aria-live'):
            self.assertIn(marker, JS, marker)

    def test_mobile_header_and_compnav_markers(self):
        for marker in ("getElementById('nav-toggle')", "classList.toggle('nav-open'",
                       'has-fade-left', 'has-fade-right'):
            self.assertIn(marker, JS, marker)

    def test_no_inline_handlers_expected(self):
        """Скрипт подключается внешним файлом, а не вставляется в HTML."""
        self.assertGreater(len(JS), 10000)


class UiAssetsSwTest(unittest.TestCase):
    """sw.js прекэширует каркасные ассеты, версия кэша поднята."""

    def test_cache_name_bumped(self):
        match = re.search(r"const\s+CACHE_NAME\s*=\s*['\"]([^'\"]+)['\"]", SW)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), 'chrono-v3')

    def test_precache_contains_ui_assets(self):
        block = _precache_block()
        self.assertIn("'/static/chrono-ui.css'", block)
        self.assertIn("'/static/chrono-ui.js'", block)


class UiAssetsRenderTest(ChronoTestCase):
    """Страницы рендерятся 200 и подключают версионированные ассеты."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_pages_render_with_assets(self):
        for url in ('/competitions', '/races', '/manual'):
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200, url)
                html = resp.get_data(as_text=True)
                self.assertIn('chrono-ui.css?v=' + VERSION, html)
                self.assertIn('chrono-ui.js?v=' + VERSION, html)
                self.assertLess(html.index('chrono-ui.css'), html.index('</head>'))
                self.assertLess(html.index('chrono-ui.js'), html.index('</body>'))


if __name__ == '__main__':
    unittest.main()
