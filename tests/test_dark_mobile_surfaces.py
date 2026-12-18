# -*- coding: utf-8 -*-
"""Тёмная тема на телефоне: без светлых подложек вокруг полей и списков."""
import os
import unittest

from tests.support import BASE
from tests.ui_assets import ui_css


def _read(*parts):
    with open(os.path.join(BASE, *parts), encoding='utf-8') as fh:
        return fh.read()


class DarkMobileSurfaceTest(unittest.TestCase):
    def test_numbers_sticky_search_uses_theme_background(self):
        html = _read('templates', 'numbers.html')
        # Раньше здесь была почти белая rgba-подложка: в dark она давала
        # светлую рамку вокруг поля поиска на узком экране.
        self.assertIn('background:var(--bg);', html)
        self.assertNotIn('rgba(244, 246, 249', html)
        # Токен действительно разный в светлой и тёмной темах.
        css = ui_css()
        self.assertIn('--bg: #f4f6f8;', css)
        self.assertIn('--bg: #0f172a;', css)

    def test_people_autocomplete_uses_theme_tokens(self):
        js = _read('static', 'people.js')
        self.assertIn('background:var(--surface,#fff)', js)
        self.assertIn('border:1px solid var(--border-strong,#d1d5db)', js)
        self.assertIn('background:var(--primary-soft,#eff6ff)', js)
        self.assertIn('color:var(--text,#111827)', js)
        self.assertIn('color:var(--text-3,#6b7280)', js)
        self.assertNotIn('background:#fff;', js)
        self.assertNotIn('color:#111827}', js)

    def test_templates_have_no_old_light_sticky_literal(self):
        templates = os.path.join(BASE, 'templates')
        for name in os.listdir(templates):
            if not name.endswith('.html'):
                continue
            with open(os.path.join(templates, name), encoding='utf-8') as fh:
                self.assertNotIn('rgba(244, 246, 249', fh.read(), name)


if __name__ == '__main__':
    unittest.main()
