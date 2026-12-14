# -*- coding: utf-8 -*-
"""Задача D2: рабочий PWA-офлайн.

Проверяем статически (без запуска приложения) два изменённых файла:

* ``static/sw.js`` — версионированный кэш, прекэш оболочки, очистка старых
  кэшей, cache-first для ``/static/``, network-first с записью для страниц и
  жёсткое исключение мутаций/polling/JSON-эндпоинтов;
* ``templates/base.html`` — глобальная регистрация service worker;
* ``templates/manual.html`` — существующая регистрация не сломана и не
  задублирована правкой (файл не входил в зону изменений D2).

Тесты намеренно не поднимают Flask-приложение: D2 меняет только статику и
каркас, а текстовые проверки ловят регресс быстрее и не зависят от БД.
"""
import re
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SW_PATH = BASE / 'static' / 'sw.js'
UI_JS_PATH = BASE / 'static' / 'chrono-ui.js'
BASE_HTML_PATH = BASE / 'templates' / 'base.html'
MANUAL_HTML_PATH = BASE / 'templates' / 'manual.html'
MANUAL_START_PATH = BASE / 'templates' / 'manual_start.html'

SW = SW_PATH.read_text(encoding='utf-8')
UI_JS = UI_JS_PATH.read_text(encoding='utf-8')
BASE_HTML = BASE_HTML_PATH.read_text(encoding='utf-8')
MANUAL_HTML = MANUAL_HTML_PATH.read_text(encoding='utf-8')
MANUAL_START_HTML = MANUAL_START_PATH.read_text(encoding='utf-8')


def _js_list(name):
    """Текст JS-массива ``const NAME = [ ... ];``."""
    start = SW.index('const %s = [' % name)
    end = SW.index('];', start)
    return SW[start:end]


def _braced_body(start):
    """Содержимое блока, открывающая ``{`` которого стоит в позиции start."""
    depth = 0
    for pos in range(start, len(SW)):
        if SW[pos] == '{':
            depth += 1
        elif SW[pos] == '}':
            depth -= 1
            if depth == 0:
                return SW[start + 1:pos]
    raise AssertionError('не закрыт блок с позиции %s' % start)


def _function_body(name):
    """Тело функции ``async function name(...) { ... }`` по балансу скобок."""
    match = re.search(r'(?:async\s+)?function\s+%s\s*\([^)]*\)\s*\{' % re.escape(name), SW)
    if not match:
        raise AssertionError('не найдена функция %s' % name)
    return _braced_body(match.end() - 1)


def _listener_body(event):
    """Тело ``self.addEventListener('<event>', function (event) { ... })``."""
    marker = "self.addEventListener('%s', function (event) {" % event
    start = SW.index(marker) + len(marker) - 1
    return _braced_body(start)


class SwCacheConstantsTest(unittest.TestCase):
    """Версия кэша и состав прекэша."""

    def test_cache_name_is_versioned(self):
        match = re.search(r"const\s+CACHE_NAME\s*=\s*['\"]([^'\"]+)['\"]", SW)
        self.assertIsNotNone(match, 'нет CACHE_NAME')
        self.assertRegex(match.group(1), r'^chrono-v\d+$')
        self.assertIn("const CACHE_PREFIX = 'chrono-'", SW)

    def test_precache_contains_shell_only(self):
        block = _js_list('PRECACHE_URLS')
        for url in (
            '/static/icon-192.png',
            '/static/icon-512.png',
            '/static/timers.js',
            '/static/wakelock.js',
            '/static/manifest.json',
        ):
            self.assertIn("'%s'" % url, block)

    def test_precache_has_no_pages_or_data(self):
        """Тяжёлые/динамические страницы и API в прекэш не попадают."""
        block = _js_list('PRECACHE_URLS')
        self.assertNotIn("'/manual'", block)
        self.assertNotIn("'/'", block)
        self.assertNotIn("'/races'", block)
        self.assertNotIn("'/api/", block)

    def test_network_only_has_required_exclusions(self):
        block = _js_list('NETWORK_ONLY')
        for path in (
            '/api/',
            '/manual/action',
            '/manual/start/action',
            '/races/data',
            '/manual/active',
            '/manual/start/data',
        ):
            self.assertIn("'%s'" % path, block)
        # офлайн-синк покрыт префиксом /api/
        self.assertIn("'/api/offline/'", block)


class SwInstallActivateTest(unittest.TestCase):
    """install прекэширует оболочку, activate чистит старые кэши."""

    def test_install_listener_exists(self):
        self.assertIn("self.addEventListener('install'", SW)
        self.assertIn("caches.open(CACHE_NAME)", SW)
        self.assertIn('cache.add(', SW)
        self.assertIn('self.skipWaiting()', SW)

    def test_install_is_resilient_to_missing_asset(self):
        """Одна недоступная иконка не срывает установку SW."""
        self.assertIn(".catch(function () { return null; })", SW)

    def test_activate_deletes_old_chrono_caches(self):
        self.assertIn("self.addEventListener('activate'", SW)
        self.assertIn('caches.keys()', SW)
        self.assertIn('caches.delete(key)', SW)
        self.assertIn('key !== CACHE_NAME', SW)
        self.assertIn('self.clients.claim()', SW)

    def test_activate_keeps_current_cache(self):
        self.assertRegex(SW, r'key\s*!==\s*CACHE_NAME')


class SwFetchStrategyTest(unittest.TestCase):
    """Разделение cache-first для статики и network-first для страниц."""

    def test_static_uses_cache_first(self):
        self.assertIn("url.pathname.indexOf('/static/') === 0", SW)
        self.assertIn('event.respondWith(cacheFirst(request))', SW)
        body = _function_body('cacheFirst')
        # сначала кэш, потом сеть
        self.assertLess(body.index('caches.match(request)'), body.index('fetch(request)'))
        self.assertIn('cache.put(request, response.clone())', body)

    def test_navigations_use_network_first_with_cache_write(self):
        self.assertIn("request.mode === 'navigate'", SW)
        self.assertIn("request.destination === 'document'", SW)
        self.assertIn('event.respondWith(networkFirst(request))', SW)
        body = _function_body('networkFirst')
        # сначала сеть, затем кэш
        self.assertLess(body.index('fetch(request)'), body.index('caches.match('))
        self.assertIn('cache.put(request, response.clone())', body)

    def test_only_successful_pages_are_cached(self):
        body = _function_body('networkFirst')
        self.assertIn('response.ok', body)
        self.assertIn('!response.redirected', body)

    def test_cache_fallback_is_graceful(self):
        self.assertIn("offlineResponse('page')", SW)
        self.assertIn("offlineResponse('asset')", SW)
        self.assertIn('status: 503', SW)
        self.assertIn('<h1>Нет связи</h1>', SW)

    def test_static_cache_miss_uses_network(self):
        body = _function_body('cacheFirst')
        self.assertIn('await fetch(request)', body)


class SwNeverCacheMutationsTest(unittest.TestCase):
    """Мутации, polling и JSON не кэшируются и не подменяются."""

    def test_non_get_is_bypassed_before_respond_with(self):
        body = _function_body('isBypassed')
        self.assertIn("request.method !== 'GET'", body)
        # в fetch-обработчике проверка стоит до выбора стратегии
        fetch_start = SW.index("self.addEventListener('fetch'")
        bypass_pos = SW.index('isBypassed(request)', fetch_start)
        static_pos = SW.index("url.pathname.indexOf('/static/')", fetch_start)
        navigate_pos = SW.index("request.mode === 'navigate'", fetch_start)
        self.assertLess(bypass_pos, static_pos)
        self.assertLess(bypass_pos, navigate_pos)

    def test_network_only_is_checked_before_cache(self):
        body = _function_body('isBypassed')
        self.assertIn('isNetworkOnly(url.pathname)', body)

    def test_polling_json_gets_no_respond_with(self):
        """Не-навигационные GET (fetch JSON) не перехватываются вовсе."""
        handler = _listener_body('fetch')
        # respondWith только в ветках /static/ (2: ?v= network-first и cache-first)
        # и document (1). Polling/JSON не перехватывается.
        self.assertEqual(handler.count('event.respondWith('), 3)
        self.assertIn("request.mode === 'navigate' || request.destination === 'document'", handler)
        self.assertNotIn('caches.match', handler)
        # версионированные ассеты проверяются по сети, а не из старого прекэша
        self.assertIn("searchParams.has('v')", handler)
        self.assertIn('networkFirstAsset', handler)

    def test_mutations_do_not_reach_cache_put(self):
        handler = _listener_body('fetch')
        self.assertNotIn('cache.put', handler)
        self.assertNotIn('response.clone', handler)


class BaseServiceWorkerTest(unittest.TestCase):
    """Глобальная регистрация через base.html и сохранность прежних блоков.

    E4-perf: JS каркаса вынесен в static/chrono-ui.js, поэтому base.html
    подключает его, а сам register('/sw.js') проверяем в этом файле.
    """

    def test_base_registers_service_worker(self):
        self.assertIn('chrono-ui.js', BASE_HTML)
        self.assertIn("'serviceWorker' in navigator", UI_JS)
        self.assertIn("navigator.serviceWorker.register('/sw.js')", UI_JS)

    def test_base_registration_has_catch(self):
        self.assertRegex(UI_JS, r"register\('/sw\.js'\)\.catch")
        self.assertIn('chrono-ui.js', BASE_HTML)

    def test_base_registration_is_single(self):
        self.assertEqual(UI_JS.count('navigator.serviceWorker.register'), 1)

    def test_base_registration_before_body_end(self):
        """Каркасный скрипт подключён после </main> и до </body>."""
        pos = BASE_HTML.index('chrono-ui.js')
        self.assertLess(pos, BASE_HTML.index('</body>'))
        self.assertGreater(pos, BASE_HTML.index('</main>'))
        # сама регистрация — в вынесенном скрипте
        self.assertIn("navigator.serviceWorker.register('/sw.js')", UI_JS)

    def test_base_does_not_duplicate_manual_registration_code(self):
        """В base.html нет копии load-обёртки из manual.html."""
        self.assertNotIn("window.addEventListener('load', () => {", BASE_HTML)

    def test_existing_net_strip_not_broken(self):
        self.assertIn('id="net-strip"', BASE_HTML)
        self.assertIn('Нет связи — изменения не сохраняются', BASE_HTML)
        # слушатели переехали в static/chrono-ui.js (E4-perf)
        self.assertIn("window.addEventListener('offline'", UI_JS)
        self.assertIn("window.addEventListener('online'", UI_JS)

    def test_existing_scripts_still_present(self):
        self.assertIn("filename='wakelock.js'", BASE_HTML)
        self.assertIn("filename='timers.js'", BASE_HTML)
        # декларативный атрибут автосохранения обрабатывается вынесенным JS
        self.assertIn('data-autosave-url', UI_JS)


class ManualRegistrationIntactTest(unittest.TestCase):
    """manual.html не менялся: его собственная регистрация на месте.

    ITT-табло (manual_start.html) наследует base.html и своей регистрации не
    имеет, поэтому глобальная регистрация в base обязательна и там.
    """

    def test_manual_has_registration(self):
        self.assertIn("'serviceWorker' in navigator", MANUAL_HTML)
        self.assertIn("navigator.serviceWorker.register('/sw.js')", MANUAL_HTML)
        self.assertIn("catch(err => console.log('SW error:', err))", MANUAL_HTML)

    def test_manual_registration_is_single(self):
        self.assertEqual(MANUAL_HTML.count('navigator.serviceWorker.register'), 1)

    def test_manual_and_base_use_same_script_url(self):
        """Повторный register одного и того же /sw.js идемпотентен (тот же scope).

        base.html подключает chrono-ui.js, где register('/sw.js'); manual.html
        по-прежнему регистрирует SW своим inline-скриптом — URL общий.
        """
        self.assertIn("register('/sw.js')", MANUAL_HTML)
        self.assertIn("register('/sw.js')", UI_JS)
        self.assertIn('chrono-ui.js', BASE_HTML)

    def test_manual_still_extends_base(self):
        self.assertIn('{% extends "base.html" %}', MANUAL_HTML)

    def test_manual_start_board_has_no_own_registration(self):
        """Табло старта ITT не регистрирует SW само — это делает base.html."""
        self.assertNotIn('serviceWorker', MANUAL_START_HTML)
        self.assertIn('{% extends "base.html" %}', MANUAL_START_HTML)


class SwSyntaxTest(unittest.TestCase):
    """Дешёвые структурные проверки, не заменяющие `node --check`."""

    def test_event_listeners_are_registered(self):
        for event in ('install', 'activate', 'fetch'):
            self.assertIn("self.addEventListener('%s'" % event, SW)

    def test_no_always_resolving_undefined_cache_fallback(self):
        """Старый баг: caches.match без caches.put всегда давал undefined."""
        self.assertIn('cache.put(', SW)
        self.assertNotIn('fetch(event.request).catch(() => {\n      return caches.match(event.request);', SW)


if __name__ == '__main__':
    unittest.main()
