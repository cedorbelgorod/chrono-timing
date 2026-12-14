# -*- coding: utf-8 -*-
"""Регресс: страница обновления — уровня сервера, не соревнования.

Не показывает имя соревнования / баннер «только чтение» и не блокируется
режимом «только чтение» у выбранного соревнования.
"""
import json

from tests.support import ChronoTestCase
from chrono.db import REGISTRY_PATH, _registry_load


class UpdatePageServerLevelTest(ChronoTestCase):
    def _make_read_only(self):
        reg = _registry_load()
        reg['competitions'][0]['read_only'] = True
        reg['competitions'][0]['name'] = 'УникальноеИмяXYZ'
        with open(REGISTRY_PATH, 'w', encoding='utf-8') as f:
            json.dump(reg, f, ensure_ascii=False)

    def test_update_page_has_no_competition_context(self):
        self.login_admin()
        self._make_read_only()
        html = self.client.get('/update').get_data(as_text=True)
        self.assertEqual(self.client.get('/update').status_code, 200)
        self.assertNotIn('только чтение', html)
        # имя соревнования не должно выводиться на странице обновления
        self.assertNotIn('УникальноеИмяXYZ', html)

    def test_update_apply_not_blocked_by_read_only(self):
        self.login_admin()
        self._make_read_only()
        resp = self.client.post('/api/update/apply', json={'source': 'test.hrono.cedor.ru'})
        # не редирект блокировки «только чтение»; JSON-ответ (ok либо ошибка сети/манифеста)
        self.assertNotEqual(resp.status_code, 302)
        self.assertTrue(resp.is_json)

    def test_competition_page_still_shows_read_only(self):
        self.login_admin()
        self._make_read_only()
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertIn('только чтение', html)

    def test_source_mode_polls_status(self):
        self.login_admin()
        html = self.client.get('/update').get_data(as_text=True)
        self.assertIn("data.mode === 'source'", html)

    def test_update_has_no_competition_menu(self):
        """Серверная страница: без соревновательного nav/бургера, со ссылкой назад."""
        self.login_admin()
        html = self.client.get('/update').get_data(as_text=True)
        self.assertNotIn('id="main-nav"', html)
        self.assertNotIn('nav-burger', html)
        self.assertIn('header-back', html)
        self.assertIn('← Назад', html)
