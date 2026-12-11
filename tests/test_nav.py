# -*- coding: utf-8 -*-
"""Регрессии рефакторинга: навигация и пропущенные импорты."""
from tests.support import ChronoTestCase

MENU_ITEMS = ('Категории', 'Участники', 'Выдать номера', 'Саморегистрация',
              'Ссылки', 'Журнал заявок', 'Настройки')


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

    def test_retired_auto_device_redirects_to_integration(self):
        self.login_admin()
        resp = self.client.get('/auto/device')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/integration', resp.headers['Location'])


class MissingImportsRegressionTest(ChronoTestCase):
    def test_no_missing_module_names(self):
        """Каждая функция в chrono/** ссылается только на доступные имена."""
        from tools.audit_names import find_missing_names
        self.assertEqual(find_missing_names(), {}, 'Пропущенные импорты после рефакторинга')
