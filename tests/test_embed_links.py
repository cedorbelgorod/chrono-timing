# -*- coding: utf-8 -*-
"""A2: embed-режим судейских экранов и разрешённые пути APK.

В APK (WebView) страницы открываются с `embed=1`. Если внутренняя ссылка
теряет этот параметр, появляется полная шапка сайта, а её пункты меню
заблокированы `isAllowed` в MainActivity — получаются мёртвые кнопки.
Обычный браузер (без `embed`) должен получать прежние ссылки без параметра.

Здесь же проверяется список `ALLOWED_PATHS` в MainActivity.java:
«Старты» и стартовый протокол должны быть разрешены, посторонние
разделы сайта — по-прежнему закрыты. Java-код не компилируется,
поэтому проверка идёт по исходнику.
"""
import os
import re
import unittest
from html import unescape
from urllib.parse import parse_qs, urlparse

from werkzeug.security import generate_password_hash

from tests.support import BASE, ChronoTestCase, chrono


def _anchors(html):
    """[(href, текст ссылки)] для всех <a> страницы."""
    return re.findall(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', html, re.S)


def _anchor_tag(html, text):
    """Полный тег <a>…</a>, в тексте которого есть `text` (или None)."""
    for tag in re.findall(r'<a\b[^>]*>.*?</a>', html, re.S):
        if text in tag:
            return tag
    return None


def _tag_href(tag):
    match = re.search(r'href="([^"]*)"', tag or '')
    return unescape(match.group(1)) if match else ''


def _query(href):
    return parse_qs(urlparse(unescape(href)).query)


def _anchor(html, text):
    """Ссылка, в тексте которой есть `text`; (href, query) или None."""
    for href, label in _anchors(html):
        if text in label:
            # в готовом HTML разделитель query экранирован как &amp;
            href = unescape(href)
            return href, parse_qs(urlparse(href).query)
    return None


class EmbedLinksTest(ChronoTestCase):
    """Переходы «табло старта ↔ финиш ↔ старты» не теряют embed."""

    def _itt(self):
        self.login_admin()
        self.set_format('itt')

    def test_manual_keeps_embed_on_start_board_link(self):
        self._itt()
        html = self.client.get('/manual?embed=1').get_data(as_text=True)
        link = _anchor(html, 'Табло старта')
        self.assertIsNotNone(link, 'ссылка на табло старта не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/manual')
        self.assertEqual(query.get('mode'), ['start'])
        self.assertEqual(query.get('embed'), ['1'])

    def test_manual_without_embed_has_old_link(self):
        self._itt()
        html = self.client.get('/manual').get_data(as_text=True)
        link = _anchor(html, 'Табло старта')
        self.assertIsNotNone(link, 'ссылка на табло старта не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/manual')
        self.assertEqual(query, {'mode': ['start']})

    def test_manual_mininav_links_outside_embed(self):
        self._itt()
        html = self.client.get('/manual').get_data(as_text=True)
        races = _anchor(html, '← Старт')
        summary = _anchor(html, 'Итоги')
        self.assertIsNotNone(races, 'мини-навигация: нет ссылки «← Старт»')
        self.assertIsNotNone(summary, 'мини-навигация: нет ссылки «Итоги»')
        self.assertEqual(urlparse(races[0]).path, '/races')
        self.assertEqual(races[1], {})
        self.assertEqual(urlparse(summary[0]).path, '/summary')
        self.assertEqual(summary[1], {})

    def test_manual_mininav_absent_in_embed(self):
        self._itt()
        html = self.client.get('/manual?embed=1').get_data(as_text=True)
        self.assertNotIn('class="m-mininav"', html)
        # в embed остаётся только «Сменить» (переход к выбору соревнования)
        link = _anchor(html, 'Сменить')
        self.assertIsNotNone(link, 'в embed нет ссылки «Сменить»')
        self.assertEqual(link[1].get('switch'), ['1'])
        self.assertEqual(link[1].get('embed'), ['1'])

    def test_start_board_keeps_embed_on_finish_link(self):
        self._itt()
        html = self.client.get('/manual?mode=start&embed=1').get_data(as_text=True)
        link = _anchor(html, 'Финиш →')
        self.assertIsNotNone(link, 'ссылка на финиш не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/manual')
        self.assertEqual(query.get('embed'), ['1'])

    def test_start_board_keeps_embed_on_races_link(self):
        self._itt()
        html = self.client.get('/manual?mode=start&embed=1').get_data(as_text=True)
        link = _anchor(html, '«Старт»')
        self.assertIsNotNone(link, 'ссылка на «Старты» не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/races')
        self.assertEqual(query.get('embed'), ['1'])

    def test_start_board_without_embed_has_old_links(self):
        self._itt()
        html = self.client.get('/manual?mode=start').get_data(as_text=True)
        finish = _anchor(html, 'Финиш →')
        races = _anchor(html, '«Старт»')
        self.assertIsNotNone(finish, 'ссылка на финиш не найдена')
        self.assertIsNotNone(races, 'ссылка на «Старты» не найдена')
        self.assertEqual(urlparse(finish[0]).path, '/manual')
        self.assertEqual(finish[1], {})
        self.assertEqual(urlparse(races[0]).path, '/races')
        self.assertEqual(races[1], {})


class RacesEmbedTest(ChronoTestCase):
    """Страница «Старт»: ссылка на табло и автообновление не теряют embed."""

    def _itt(self):
        self.login_admin()
        self.set_format('itt')

    def test_itt_hint_keeps_embed(self):
        self._itt()
        link = _anchor(self.client.get('/races?embed=1').get_data(as_text=True),
                       'Хронометраж → Старт')
        self.assertIsNotNone(link, 'ссылка на табло старта не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/manual')
        self.assertEqual(query.get('mode'), ['start'])
        self.assertEqual(query.get('embed'), ['1'])

    def test_itt_hint_without_embed_unchanged(self):
        self._itt()
        link = _anchor(self.client.get('/races').get_data(as_text=True),
                       'Хронометраж → Старт')
        self.assertIsNotNone(link, 'ссылка на табло старта не найдена')
        self.assertEqual(_query(link[0]), {'mode': ['start']})

    def test_auto_refresh_passes_embed(self):
        """Фрагмент /races/data рендерит ссылки протокола — embed нужен в запросе."""
        self._itt()
        html = self.client.get('/races?embed=1').get_data(as_text=True)
        self.assertIn('const EMBED = true;', html)
        self.assertIn("if (EMBED) params.push('embed=1');", html)
        self.assertIn("/races/data", html)

    def test_auto_refresh_without_embed(self):
        self._itt()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('const EMBED = false;', html)
        self.assertIn("if (EMBED) params.push('embed=1');", html)


class ManualPointEmbedTest(ChronoTestCase):
    """Выбор точки и форма отметки на «Хронометраже» сохраняют embed."""

    def _checkpoints(self):
        self.login_admin()
        for name, pct, order in (('Мост', '25', '10'), ('Холм', '75', '20')):
            self.client.post('/checkpoints/save', data={
                'name': name, 'sort_order': order, 'relative_pct': pct, 'active': '1'})
        return self.client

    @staticmethod
    def _point_queries(html):
        out = []
        for href, _label in _anchors(html):
            href = unescape(href)
            query = parse_qs(urlparse(href).query)
            if urlparse(href).path == '/manual' and 'point' in query:
                out.append(query)
        return out

    def test_point_links_keep_embed(self):
        client = self._checkpoints()
        queries = self._point_queries(client.get('/manual?embed=1').get_data(as_text=True))
        self.assertTrue(queries, 'ссылки выбора точки не найдены')
        for query in queries:
            self.assertEqual(query.get('embed'), ['1'], query)

    def test_point_links_without_embed_unchanged(self):
        client = self._checkpoints()
        queries = self._point_queries(client.get('/manual').get_data(as_text=True))
        self.assertTrue(queries, 'ссылки выбора точки не найдены')
        for query in queries:
            self.assertNotIn('embed', query, query)

    def test_mark_form_keeps_embed(self):
        client = self._checkpoints()
        for url, expected in (('/manual?embed=1', True), ('/manual', False)):
            html = client.get(url).get_data(as_text=True)
            form = re.search(r'<form[^>]*id="m-form"[^>]*>', html)
            self.assertIsNotNone(form, 'форма отметки не найдена')
            tag = unescape(form.group(0))
            if expected:
                self.assertIn('embed=1', tag, tag)
            else:
                self.assertNotIn('embed', tag, tag)


class StartlistEmbedTest(ChronoTestCase):
    """Стартовый протокол: возврат к стартам и публичная ссылка в APK."""

    def _heat_with_token(self):
        self.login_admin()
        self.set_format('itt')
        hid = self.add_heat(1, 'itt')
        with self.conn:
            self.conn.execute('UPDATE heats SET startlist_token = ? WHERE id = ?',
                              ('tok-embed-test', hid))
        return hid

    def test_back_link_keeps_embed(self):
        hid = self._heat_with_token()
        html = self.client.get(f'/heats/{hid}/startlist?embed=1').get_data(as_text=True)
        link = _anchor(html, '← К стартам')
        self.assertIsNotNone(link, 'ссылка «К стартам» не найдена')
        href, query = link
        self.assertEqual(urlparse(href).path, '/races')
        self.assertEqual(query.get('cid'), [str(self.comp['id'])])
        self.assertEqual(query.get('embed'), ['1'])

    def test_back_link_without_embed_unchanged(self):
        hid = self._heat_with_token()
        link = _anchor(self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True),
                       '← К стартам')
        self.assertIsNotNone(link, 'ссылка «К стартам» не найдена')
        self.assertEqual(_query(link[0]), {'cid': [str(self.comp['id'])]})

    def test_public_link_opens_in_same_window_in_embed(self):
        hid = self._heat_with_token()
        html = self.client.get(f'/heats/{hid}/startlist?embed=1').get_data(as_text=True)
        tag = _anchor_tag(html, 'Публичная страница')
        self.assertIsNotNone(tag, 'публичная ссылка не найдена')
        self.assertNotIn('target=', tag)
        self.assertTrue(urlparse(_tag_href(tag)).path.startswith('/sl/'), tag)

    def test_public_link_opens_new_tab_outside_embed(self):
        hid = self._heat_with_token()
        html = self.client.get(f'/heats/{hid}/startlist').get_data(as_text=True)
        tag = _anchor_tag(html, 'Публичная страница')
        self.assertIsNotNone(tag, 'публичная ссылка не найдена')
        self.assertIn('target="_blank"', tag)


class TimekeeperStartBoardTest(ChronoTestCase):
    """A1: роль timekeeper не видит ссылку на недоступные «Старты»."""

    def _timekeeper_client(self):
        with self.conn:
            self.conn.execute(
                'INSERT INTO users (username, password_hash, is_admin, role, created_at) '
                'VALUES (?, ?, 0, ?, ?)',
                ('keeper', generate_password_hash('keeper-pass'), 'timekeeper',
                 '2026-12-13T10:00:00'))
        client = chrono.app.test_client()
        client.get('/c/' + self.comp['slug'])
        login = client.post('/login', data={'username': 'keeper', 'password': 'keeper-pass'})
        self.assertIn(login.status_code, (200, 302))
        return client

    def test_timekeeper_has_no_dead_races_link(self):
        self.set_format('itt')
        html = self._timekeeper_client().get('/manual?mode=start').get_data(as_text=True)
        self.assertIsNone(_anchor(html, '«Старт»'))
        self.assertIn('Старт запускает главный судья', html)

    def test_admin_still_has_races_link(self):
        self.login_admin()
        self.set_format('itt')
        html = self.client.get('/manual?mode=start').get_data(as_text=True)
        self.assertIsNotNone(_anchor(html, '«Старт»'))


class ApkAllowlistTest(unittest.TestCase):
    """Список разрешённых путей WebView в MainActivity.java."""

    MAIN_ACTIVITY = os.path.join(
        BASE, 'android', 'java', 'com', 'chrono', 'timer', 'MainActivity.java')

    def _source(self):
        with open(self.MAIN_ACTIVITY, encoding='utf-8') as fh:
            return fh.read()

    def test_startlist_and_races_paths_allowed(self):
        src = self._source()
        block = re.search(r'ALLOWED_PATHS\s*=\s*\{(.*?)\};', src, re.S)
        self.assertIsNotNone(block, 'ALLOWED_PATHS не найден')
        allowed = set(re.findall(r'"([^"]*)"', block.group(1)))
        self.assertIn('/races', allowed)
        self.assertIn('/heats', allowed)
        # публичный стартовый протокол /sl/<token>: кнопка «Публичная страница»
        self.assertIn('/sl/', allowed)
        # уже разрешённые разделы не потеряны
        for kept in ('/', '/c/', '/manual', '/login', '/logout', '/static/'):
            self.assertIn(kept, allowed)

    def test_other_sections_stay_closed(self):
        src = self._source()
        block = re.search(r'ALLOWED_PATHS\s*=\s*\{(.*?)\};', src, re.S)
        allowed = set(re.findall(r'"([^"]*)"', block.group(1)))
        for closed in ('/competitions', '/results', '/protocol', '/manage',
                       '/penalties', '/sync', '/users', '/dashboard'):
            self.assertNotIn(closed, allowed)

    def test_matching_is_prefix_based(self):
        # query-строка отбрасывается Uri.getPath(), а путь сравнивается префиксом:
        # /races?cid=1 → /races, /heats/12/startlist.pdf → /heats
        src = self._source()
        self.assertIn('u.getPath()', src)
        self.assertIn('path.startsWith(allowed)', src)
