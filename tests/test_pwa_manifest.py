# -*- coding: utf-8 -*-
"""D3: PWA-манифест устанавливается на Android.

Сценарий: судья открывает хронометраж в мобильном Chrome и хочет
установить его как приложение. Chrome требует для installability:
- реальные файлы иконок 192x192 и 512x512 (data: URI не засчитывается);
- start_url внутри scope (иначе «Add to Home screen» не предлагается);
- display = standalone / fullscreen / minimal-ui.

Проверяем статикой и через HTTP-клиент Flask:
- manifest.json — валидный JSON с нужными полями;
- каждая PNG-иконка существует, является настоящим PNG и имеет
  заявленный в манифесте размер;
- есть отдельные записи purpose=maskable;
- манифест и иконки реально раздаются по /static/ и имеют корректный
  Content-Type (пути иконок абсолютные и лежат внутри scope "/").
"""
import json
import os
import struct
import unittest

from tests.support import ChronoTestCase, BASE

MANIFEST_PATH = os.path.join(BASE, 'static', 'manifest.json')
STATIC_DIR = os.path.join(BASE, 'static')
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
INSTALLABLE_DISPLAY = ('standalone', 'fullscreen', 'minimal-ui')


def _load_manifest():
    with open(MANIFEST_PATH, encoding='utf-8') as f:
        return json.load(f)


def _icon_file(src):
    """Путь к файлу иконки на диске для /static/-пути из манифеста."""
    assert src.startswith('/static/'), 'иконка должна лежать в /static/: %s' % src
    name = src[len('/static/'):]
    return os.path.join(STATIC_DIR, name.replace('/', os.sep))


def _png_size(path):
    """Ширина/высота из IHDR; без Pillow, чтобы не тянуть зависимость."""
    with open(path, 'rb') as f:
        head = f.read(24)
    assert head.startswith(PNG_SIGNATURE), 'не PNG: %s' % path
    width, height = struct.unpack('>II', head[16:24])
    return width, height


class ManifestFileTest(unittest.TestCase):
    def test_manifest_is_valid_json(self):
        data = _load_manifest()
        self.assertIsInstance(data, dict)
        for key in ('name', 'short_name', 'start_url', 'scope', 'display', 'icons'):
            self.assertIn(key, data, key)

    def test_start_url_scope_and_display(self):
        data = _load_manifest()
        self.assertEqual(data['start_url'], '/manual')
        self.assertEqual(data['scope'], '/')
        # start_url обязан попадать в scope, иначе Chrome не предложит установку.
        self.assertTrue(data['start_url'].startswith(data['scope']))
        self.assertIn(data['display'], INSTALLABLE_DISPLAY)
        # оформление не потеряно
        self.assertEqual(data['theme_color'], '#2563eb')
        self.assertEqual(data['background_color'], '#f4f6f8')
        self.assertEqual(data['orientation'], 'portrait')

    def test_icons_are_real_png_files_of_declared_size(self):
        data = _load_manifest()
        by_size = {}
        for icon in data['icons']:
            self.assertEqual(icon.get('type'), 'image/png', icon)
            src = icon.get('src', '')
            self.assertFalse(src.startswith('data:'), 'data: URI не installable: %s' % src)
            path = _icon_file(src)
            self.assertTrue(os.path.exists(path), 'файла нет: %s' % path)
            width, height = _png_size(path)
            declared = icon['sizes']
            self.assertEqual('%dx%d' % (width, height), declared, path)
            by_size.setdefault(int(width), []).append(icon)

        # Chrome требует обе точки: 192 и 512.
        self.assertIn(192, by_size)
        self.assertIn(512, by_size)

    def test_has_maskable_icons(self):
        data = _load_manifest()
        maskable = [i for i in data['icons']
                    if 'maskable' in (i.get('purpose') or '').split()]
        sizes = {i['sizes'] for i in maskable}
        self.assertIn('192x192', sizes)
        self.assertIn('512x512', sizes)
        for icon in maskable:
            self.assertEqual(icon.get('type'), 'image/png')
            self.assertTrue(os.path.exists(_icon_file(icon['src'])))


class ManifestServedTest(ChronoTestCase):
    def test_manifest_served_by_flask(self):
        resp = self.client.get('/static/manifest.json')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('json', resp.headers.get('Content-Type', ''))
        served = json.loads(resp.get_data(as_text=True))
        self.assertEqual(served, _load_manifest())

    def test_icons_served_by_flask(self):
        for icon in _load_manifest()['icons']:
            resp = self.client.get(icon['src'])
            self.assertEqual(resp.status_code, 200, icon['src'])
            self.assertEqual(resp.headers.get('Content-Type'), 'image/png', icon['src'])
            body = resp.get_data()
            self.assertTrue(body.startswith(PNG_SIGNATURE), icon['src'])
        # обе иконки уникальны и обе раздаются
        self.assertEqual(
            {i['src'] for i in _load_manifest()['icons']},
            {'/static/icon-192.png', '/static/icon-512.png'})


if __name__ == '__main__':
    unittest.main()
