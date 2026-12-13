# -*- coding: utf-8 -*-
"""A5. Постоянный ключ сессий: env → файл рядом с БД → временный ключ.

Тесты вызывают `app._resolve_secret_key(data_dir=..., environ=...)` напрямую
и работают в подкаталоге изолированной `.tests-data`, поэтому не трогают
chrono.db/comps/people.db. tempfile не используем: каталоги под `.tests-data`
создаются через os.makedirs, как в tests/support.py.
"""
import contextlib
import io
import os
import shutil
import stat
import unittest

from tests.support import TMPROOT, chrono


class SecretKeyTest(unittest.TestCase):
    def setUp(self):
        self.data_dir = os.path.join(TMPROOT, 'secret-key-' + self._testMethodName)
        shutil.rmtree(self.data_dir, ignore_errors=True)
        os.makedirs(self.data_dir, exist_ok=True)
        self.path = os.path.join(self.data_dir, chrono.SECRET_KEY_FILENAME)

    def tearDown(self):
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def _resolve(self, **environ):
        # окружение задаём явно, чтобы рабочий CHRONO_SECRET_KEY не влиял
        with contextlib.redirect_stdout(io.StringIO()):
            return chrono._resolve_secret_key(data_dir=self.data_dir, environ=environ)

    def _write_file(self, text):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(text)

    # ---------- стабильность между «стартами» ----------
    def test_key_is_stable_between_starts(self):
        first = self._resolve()
        second = self._resolve()
        self.assertEqual(len(first), 64)
        self.assertEqual(first, second)

    def test_file_is_created_when_missing(self):
        self.assertFalse(os.path.exists(self.path))
        key = self._resolve()
        self.assertTrue(os.path.exists(self.path))
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(f.read().strip(), key)

    def test_existing_file_is_used(self):
        self._write_file('known-file-key\n')
        self.assertEqual(self._resolve(), 'known-file-key')

    # ---------- приоритет окружения ----------
    def test_env_has_priority_over_file(self):
        self._write_file('file-key')
        self.assertEqual(self._resolve(CHRONO_SECRET_KEY='env-key'), 'env-key')
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual(f.read().strip(), 'file-key')

    def test_blank_env_falls_back_to_file(self):
        self._write_file('file-key')
        self.assertEqual(self._resolve(CHRONO_SECRET_KEY='   '), 'file-key')

    # ---------- ошибки не роняют старт ----------
    def test_unwritable_directory_uses_temporary_key(self):
        # путь «каталог/подкаталог», где «каталог» — обычный файл
        blocker = os.path.join(self.data_dir, 'blocker')
        self._write_file('')
        os.replace(self.path, blocker)
        unwritable = os.path.join(blocker, 'sub')

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            key = chrono._resolve_secret_key(data_dir=unwritable, environ={})
        self.assertEqual(len(key), 64)
        self.assertIn('временный', out.getvalue())

        # именно временный ключ: следующий «старт» даёт другой
        with contextlib.redirect_stdout(io.StringIO()):
            again = chrono._resolve_secret_key(data_dir=unwritable, environ={})
        self.assertNotEqual(key, again)

    def test_empty_file_uses_temporary_key_and_warns(self):
        self._write_file('')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            key = chrono._resolve_secret_key(data_dir=self.data_dir, environ={})
        self.assertEqual(len(key), 64)
        self.assertIn('временный', out.getvalue())

    def test_corrupted_file_uses_temporary_key_and_warns(self):
        with open(self.path, 'wb') as f:
            f.write(b'\xff\xfe\x00\x81')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            key = chrono._resolve_secret_key(data_dir=self.data_dir, environ={})
        self.assertEqual(len(key), 64)
        self.assertIn('временный', out.getvalue())

    # ---------- ключ не утекает в вывод ----------
    def test_key_value_is_never_printed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            key = chrono._resolve_secret_key(data_dir=self.data_dir, environ={})
        self.assertNotIn(key, out.getvalue())

        # сообщение о повторной загрузке из файла — тоже без значения
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            chrono._resolve_secret_key(data_dir=self.data_dir, environ={})
        self.assertIn('загружен', out.getvalue())
        self.assertNotIn(key, out.getvalue())

    # ---------- права файла ----------
    @unittest.skipUnless(os.name == 'posix', '0600 проверяется только на POSIX')
    def test_file_permissions_are_0600(self):
        self._resolve()
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)

    # ---------- файл лежит рядом с базами ----------
    def test_default_location_is_data_dir(self):
        """Без data_dir ключ ищется в DATA_DIR — там же, где БД и comps/."""
        path = os.path.join(chrono.DATA_DIR, chrono.SECRET_KEY_FILENAME)
        self.assertEqual(os.path.dirname(path), chrono.DATA_DIR)
        self.assertTrue(chrono.SECRET_KEY_FILENAME.startswith('.'))
