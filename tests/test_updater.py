# -*- coding: utf-8 -*-
"""Проверки выбора источника и безопасности пакета обновлений."""
import os
import tempfile
import unittest
import zipfile

from tests import support  # noqa: F401 — сначала тестовое окружение
from chrono import updater


class UpdaterTest(unittest.TestCase):
    def test_version_comparison(self):
        self.assertTrue(updater.is_newer('1.7.32', '1.7.31'))
        self.assertTrue(updater.is_newer('1.8.0', '1.7.99'))
        self.assertFalse(updater.is_newer('1.7.31', '1.7.31'))
        self.assertFalse(updater.is_newer('1.7.23', '1.7.32'))

    def test_source_allowlist(self):
        sources = tuple(updater.SOURCES)
        self.assertIn('hrono.cedor.ru', sources)
        self.assertIn('test.hrono.cedor.ru', sources)
        with self.assertRaises(ValueError):
            updater.set_source('evil.example')

    def test_manifest_url(self):
        self.assertEqual(updater.manifest_url('hrono.cedor.ru'),
                         'https://hrono.cedor.ru/releases/latest.json')
        self.assertEqual(updater.manifest_url('test.hrono.cedor.ru'),
                         'https://test.hrono.cedor.ru/releases/latest.json')


if __name__ == '__main__':
    unittest.main()
