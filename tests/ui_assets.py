# -*- coding: utf-8 -*-
"""Доступ к каркасным CSS/JS, вынесенным из base.html (задача E4-perf).

Каркас больше не вставляет стили и скрипты inline: base.html подключает
``static/chrono-ui.css`` и ``static/chrono-ui.js``. Тестам, которые проверяют
содержимое этих правил/блоков, нужно читать файлы из static.

``page_with_assets(html)`` возвращает страницу вместе с содержимым ассетов —
для легаси-парсеров, которые искали CSS/JS внутри строки HTML.
"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(BASE, 'static')


def _read_static(name):
    with open(os.path.join(STATIC, name), encoding='utf-8') as fh:
        return fh.read()


def ui_css():
    """Текст static/chrono-ui.css."""
    return _read_static('chrono-ui.css')


def ui_js():
    """Текст static/chrono-ui.js."""
    return _read_static('chrono-ui.js')


def page_with_assets(html):
    """HTML страницы + вынесенные CSS/JS (как если бы они были inline)."""
    return (html + '\n<style>\n' + ui_css() + '\n</style>\n'
            '<script>\n' + ui_js() + '\n</script>')
