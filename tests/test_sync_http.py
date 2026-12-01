# -*- coding: utf-8 -*-
"""Реальный HTTP-цикл синхронизации: отдельный процесс сервера, без моков.

Проверяет то, чего не видит Flask test_client: настоящие заголовки, cookies,
редиректы, коды ответов и загрузку/выгрузку пакета по сети.
"""
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.parse
import urllib.request
import urllib.error
import zipfile

from chrono.version import VERSION

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port():
    sock = socket.socket()
    try:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class SyncHttpIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.join(ROOT, '.http-test-data')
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
            'CHRONO_SECRET_KEY': 'http-test',
            'CHRONO_PUBLIC_URL': cls.base,
            'CHRONO_SYNC_ROLE': 'server',
            'TZ': 'Europe/Moscow',
            'PYTHONIOENCODING': 'cp1252',
        })
        cls.proc = subprocess.Popen(
            [sys.executable, 'app.py'], cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls._wait_ready()
        cls._create_competition()

    @classmethod
    def _create_competition(cls):
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        body = urllib.parse.urlencode(
            {'username': 'cedor', 'password': 'cedor'}).encode()
        opener.open(urllib.request.Request(
            cls.base + '/manage/login', data=body, method='POST',
            headers={'Content-Type': 'application/x-www-form-urlencoded'}), timeout=15)
        body = urllib.parse.urlencode({
            'name': 'HTTP-тест', 'admin_login': 'compadmin',
            'admin_password': 'comppass', 'format': 'mass'}).encode()
        opener.open(urllib.request.Request(
            cls.base + '/manage/create', data=body, method='POST',
            headers={'Content-Type': 'application/x-www-form-urlencoded'}), timeout=15)
        with open(os.path.join(cls.tmp, 'competitions.json'), encoding='utf-8') as f:
            cls.slug = json.load(f)['competitions'][-1]['slug']

    @classmethod
    def _wait_ready(cls):
        deadline = time.time() + 30
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                out = cls.proc.stdout.read() if cls.proc.stdout else ''
                raise RuntimeError(f'сервер завершился: {out[-2000:]}')
            try:
                with urllib.request.urlopen(cls.base + '/', timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError('сервер не поднялся за 30 секунд')

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
        except Exception:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _opener(self):
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def _post(self, opener, path, data=None, headers=None):
        body = urllib.parse.urlencode(data or {}).encode()
        req = urllib.request.Request(
            self.base + path, data=body, method='POST',
            headers={'Content-Type': 'application/x-www-form-urlencoded', **(headers or {})})
        return opener.open(req, timeout=15)

    def test_real_http_sync_cycle(self):
        opener = self._opener()
        self._post(opener, '/manage/login', {'username': 'cedor', 'password': 'cedor'})
        slug = self.slug

        # список доступен без авторизации
        req = urllib.request.Request(
            self.base + '/api/sync/competitions', data=b'{}', method='POST',
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            listed = json.loads(resp.read().decode())
        self.assertEqual(resp.status, 200)
        self.assertTrue(listed['ok'])
        self.assertIn(slug, [item['slug'] for item in listed['items']])

        headers = {
            'X-Sync-User': 'compadmin', 'X-Sync-Password': 'comppass',
            'X-App-Version': VERSION,
        }
        export_headers = {'Content-Type': 'application/json', **headers}
        req = urllib.request.Request(
            self.base + '/api/sync/export',
            data=json.dumps({'slug': slug, 'password': 'comppass'}).encode(),
            method='POST', headers=export_headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            zipdata = resp.read()

        with zipfile.ZipFile(io.BytesIO(zipdata)) as z:
            manifest = json.loads(z.read('manifest.json').decode())
            db_bytes = z.read('competition.db')

        url = (f"{self.base}/api/sync/import?slug={slug}"
               f"&token={manifest['token']}&version={manifest['version']}")
        req = urllib.request.Request(
            url, data=db_bytes, method='POST',
            headers={'Content-Type': 'application/octet-stream', **headers})
        with urllib.request.urlopen(req, timeout=30) as resp:
            imported = json.loads(resp.read().decode())
        self.assertEqual(imported['ok'], True)

        with open(os.path.join(self.tmp, 'competitions.json'), encoding='utf-8') as f:
            reg = json.load(f)
        entry = next(c for c in reg['competitions'] if c['slug'] == slug)
        self.assertEqual(entry['sync']['state'], 'archived')

    def test_manage_password_is_not_competition_password(self):
        req = urllib.request.Request(
            self.base + '/api/sync/export',
            data=json.dumps({'slug': self.slug, 'password': 'cedor'}).encode(),
            method='POST',
            headers={'Content-Type': 'application/json',
                     'X-Sync-User': 'cedor', 'X-Sync-Password': 'cedor'})
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail('экспорт с паролем /manage не должен проходить')
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 403)


if __name__ == '__main__':
    unittest.main()
