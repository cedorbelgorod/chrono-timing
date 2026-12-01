# -*- coding: utf-8 -*-
"""Браузерные E2E-проверки страницы /manage (Playwright).

Запуск (нужен Playwright + браузер):
    pip install -r requirements-e2e.txt
    python -m playwright install chromium
    python -m pytest tests/e2e -q

Без установленного Playwright тесты пропускаются и не мешают обычному прогону.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from playwright.sync_api import sync_playwright
except Exception:  # noqa: BLE001
    sync_playwright = None


def _free_port():
    sock = socket.socket()
    try:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


@unittest.skipUnless(sync_playwright, 'Playwright не установлен')
class ManageE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.join(ROOT, '.e2e-data')
        shutil.rmtree(cls.tmp, ignore_errors=True)
        os.makedirs(cls.tmp)
        cls.port = _free_port()
        cls.base = f'http://127.0.0.1:{cls.port}'
        env = os.environ.copy()
        env.update({
            'CHRONO_DB': os.path.join(cls.tmp, 'chrono.db'),
            'CHRONO_REGISTRY': os.path.join(cls.tmp, 'competitions.json'),
            'CHRONO_LOG_DIR': os.path.join(cls.tmp, 'log'),
            'CHRONO_CERT_DIR': os.path.join(cls.tmp, 'cert'),
            'CHRONO_HTTP_PORT': str(cls.port),
            'CHRONO_HTTPS': '0',
            'CHRONO_PROXY': '0',
            'CHRONO_SECRET_KEY': 'e2e-test',
            'CHRONO_PUBLIC_URL': cls.base,
            'CHRONO_SYNC_ROLE': 'local',
            'TZ': 'Europe/Moscow',
        })
        cls.proc = subprocess.Popen(
            [sys.executable, 'app.py'], cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 30
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                raise RuntimeError((cls.proc.stdout.read() or '')[-2000:])
            try:
                with urllib.request.urlopen(cls.base + '/', timeout=2):
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError('сервер не поднялся')

        cls.pw = sync_playwright().start()
        launch = {'headless': True}
        chrome = os.environ.get('CHRONO_CHROME')
        if chrome:
            launch['executable_path'] = chrome
        cls.browser = cls.pw.chromium.launch(**launch)
        cls.page = cls.browser.new_page(viewport={'width': 1280, 'height': 900})
        cls.page.goto(cls.base + '/manage')
        cls.page.fill('input[name="username"]', 'cedor')
        cls.page.fill('input[name="password"]', 'cedor')
        cls.page.click('button[type="submit"]')
        cls.page.wait_for_url('**/manage')

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
            cls.pw.stop()
        except Exception:
            pass
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
        except Exception:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_layout_is_two_columns_and_fits(self):
        self.assertTrue(self.page.locator('.topbar').is_visible())
        self.assertTrue(self.page.locator('.role-switch').is_visible())
        self.assertTrue(self.page.locator('.m-side').is_visible())
        self.assertTrue(self.page.locator('#sync').is_visible())
        overflow = self.page.evaluate(
            'document.documentElement.scrollWidth - window.innerWidth')
        self.assertLessEqual(overflow, 2)

    def test_quick_action_opens_folded_section(self):
        self.page.click('.side-actions a[href="#people"]')
        self.assertTrue(self.page.locator('details#people').evaluate('el => el.open'))

    def test_competition_menu_has_status_actions(self):
        menu = self.page.locator('[data-comp-card] details.menu summary').first
        if menu.count() == 0:
            self.skipTest('нет соревнований')
        menu.click()
        text = self.page.locator('[data-comp-card] .menu-panel').first.inner_text()
        self.assertIn('В архив', text)
        self.assertIn('Только чтение', text)

    def test_role_switch_to_server_hides_exchange(self):
        self.page.click('.role-switch button[value="server"]')
        self.page.wait_for_load_state('networkidle')
        body = self.page.locator('body').inner_text()
        self.assertIn('Сервер синхронизации', body)
        self.assertNotIn('Быстрый обмен', body)
        # вернуть локальную роль для остальных тестов
        self.page.click('.role-switch button[value="local"]')
        self.page.wait_for_load_state('networkidle')


if __name__ == '__main__':
    unittest.main()
