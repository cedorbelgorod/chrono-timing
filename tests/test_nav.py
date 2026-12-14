# -*- coding: utf-8 -*-
"""Регрессии рефакторинга: навигация, пропущенные импорты и каркас standalone-страниц."""
import re

from tests.support import ChronoTestCase

MENU_ITEMS = ('Категории', 'Участники', 'Выдать номера', 'Саморегистрация',
              'Ссылки', 'Журнал заявок', 'Настройки')

HEX_COLOR = re.compile(r'#[0-9a-fA-F]{3,8}\b')
THEME_MARKER = "localStorage.getItem('chrono_theme')"
CSS_LINK = 'chrono-ui.css?v='


class NavRegressionTest(ChronoTestCase):
    def test_competition_menu_has_all_items(self):
        """Регрессия: меню «Соревнование» не должно схлопываться до двух пунктов."""
        self.login_admin()
        html = self.client.get('/competitions').get_data(as_text=True)
        # вырезаем только меню, чтобы не ловить совпадения в теле страницы
        menu = html[html.find('Соревнование <span class="caret">'):]
        menu = menu[:menu.find('</nav>')]
        for label in MENU_ITEMS:
            self.assertIn(label, menu, label)

    def test_main_page_has_android_link(self):
        html = self.client.get('/').get_data(as_text=True)
        self.assertIn('Приложение Android', html)
        self.assertIn('/app', html)


class StandaloneThemeTest(ChronoTestCase):
    """D1: login / manage_login / chooser / manage подключены к общему каркасу и теме."""

    def _assert_shared_ui(self, html, name):
        head = html.split('</head>', 1)[0]
        self.assertIn(CSS_LINK, head, name)
        self.assertIn(THEME_MARKER, head, name)
        self.assertIn("setAttribute('data-theme'", head, name)
        self.assertIn('viewport-fit=cover', head, name)
        # тема выставляется до запроса каркасного CSS — нет мигания
        self.assertLess(head.index(THEME_MARKER), head.index('chrono-ui.css'), name)
        # сырые hex-цвета не должны возвращаться в шаблоны
        self.assertIsNone(HEX_COLOR.search(html), '%s: сырые hex-цвета' % name)

    def test_chooser_uses_shared_ui(self):
        html = self.client.get('/').get_data(as_text=True)
        self._assert_shared_ui(html, 'chooser')
        self.assertIn('public.css?v=', html)
        self.assertIn('class="card comp-card', html)
        self.assertIn('class="btn btn-primary"', html)
        self.assertNotIn('class="badge badge-itt"', html)

    def test_login_uses_shared_ui(self):
        self.client.get('/c/' + self.comp['slug'])
        html = self.client.get('/login').get_data(as_text=True)
        self._assert_shared_ui(html, 'login')
        self.assertIn('public.css?v=', html)
        self.assertIn('class="btn btn-primary"', html)
        self.assertNotIn('login-flash', html)
        # неверный вход показывает общий .flash.error, а не локальную копию
        resp = self.client.post('/login', data={'username': 'nobody', 'password': 'wrong'})
        self.assertIn('class="flash error"', resp.get_data(as_text=True))

    def test_manage_login_uses_shared_ui(self):
        html = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('id="username"', html, 'ожидалась страница входа в управление')
        self._assert_shared_ui(html, 'manage_login')
        self.assertIn('public.css?v=', html)
        self.assertIn('class="btn btn-primary"', html)

    def test_manage_page_uses_shared_ui(self):
        resp = self.client.post('/manage/login',
                                data={'username': 'cedor', 'password': 'cedor'})
        self.assertIn(resp.status_code, (200, 302))
        html = self.client.get('/manage').get_data(as_text=True)
        self._assert_shared_ui(html, 'manage')
        # вся функциональность/хуки на месте после перевода на общие классы
        for marker in ('role-switch', 'data-comp-card', 'id="new-comp"', 'id="people"',
                       'id="access"', 'id="sync"', 'id="time-sync"', 'name-form',
                       'data-tab-body', 'data-filter'):
            self.assertIn(marker, html, marker)
        self.assertIn('class="btn btn-primary"', html)
        self.assertIn('class="status-chip chip', html)
        self.assertNotIn('class="mini-ok"', html)
        self.assertNotIn('class="btn-cancel"', html)


class MissingImportsRegressionTest(ChronoTestCase):
    def test_no_missing_module_names(self):
        """Каждая функция в chrono/** ссылается только на доступные имена."""
        from tools.audit_names import find_missing_names
        self.assertEqual(find_missing_names(), {}, 'Пропущенные импорты после рефакторинга')


class ManageMenuClipTest(ChronoTestCase):
    def test_comps_card_not_clipped(self):
        """Регрессия: меню «⋮» карточек соревнований не обрезается карточкой (.card--open)."""
        with self.client.session_transaction() as sess:
            sess['manage'] = True
        html = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('id="comps"', html)
        self.assertIn('card--open', html)
        css = open('static/chrono-ui.css', encoding='utf-8').read()
        self.assertIn('.card--open { overflow: visible; }', css)
