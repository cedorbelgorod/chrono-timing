# -*- coding: utf-8 -*-
"""Полировка каркаса и экранов (C8, остаток E4, C10).

Проверяем:
- C8: main расширен для табличных страниц; live-фильтры results/penalties
  без onchange="this.form.submit()" (fetch + DOMParser, URL сохраняется);
- E4: имя соревнования и бейдж роли в мобильной шапке, nav по роли
  (timekeeper не видит недоступные разделы), aria-expanded/aria-haspopup,
  aria-live у .save-status и #offline-msg, поля входа 16px (iOS не зумит);
- C10: empty-state «Сначала создайте круг →» при нуле кругов,
  registration/registrations подключают _competition_nav.
"""
import re
from pathlib import Path

from tests.support import ChronoTestCase
from tests.ui_assets import ui_css, ui_js


def _style_text(html):
    """Содержимое всех inline-<style> страницы."""
    return '\n'.join(re.findall(r'<style[^>]*>(.*?)</style>', html, flags=re.S))


def _media_block(css, query):
    """Содержимое @media-блока с учётом вложенных фигурных скобок."""
    start = css.find(query)
    if start < 0:
        raise AssertionError('не найден блок %s' % query)
    open_brace = css.find('{', start)
    if open_brace < 0:
        raise AssertionError('не найдена { после %s' % query)
    depth = 0
    for pos in range(open_brace, len(css)):
        ch = css[pos]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return css[open_brace + 1:pos]
    raise AssertionError('не закрыт блок %s' % query)


def _rules(block):
    """{нормализованный селектор: тело правила} для простого CSS-блока."""
    block = re.sub(r'/\*.*?\*/', '', block, flags=re.S)
    rules = {}
    pos = 0
    while True:
        open_brace = block.find('{', pos)
        if open_brace < 0:
            break
        selector = block[pos:open_brace]
        depth = 0
        end = len(block)
        for i in range(open_brace, len(block)):
            if block[i] == '{':
                depth += 1
            elif block[i] == '}':
                depth -= 1
                if depth == 0:
                    end = i
                    break
        body = block[open_brace + 1:end]
        for sel in selector.split(','):
            sel = ' '.join(sel.split())
            if sel:
                rules[sel] = rules.get(sel, '') + body
        pos = end + 1
    return rules


def _norm(css):
    return re.sub(r'\s+', ' ', css)


def _rule_for(css, selector_part):
    """Тело первого правила, в селекторе которого есть подстрока."""
    for m in re.finditer(r'([^{}]+)\{([^{}]*)\}', css):
        if selector_part in m.group(1):
            return m.group(2)
    return None


class C8LayoutTest(ChronoTestCase):
    """C8: широкая раскладка и live-фильтры."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.html = self.client.get('/competitions').get_data(as_text=True)
        # каркасный CSS вынесен в static/chrono-ui.css (E4-perf)
        self.css = ui_css()

    def test_main_width_raised_for_tables(self):
        css = self.css
        m = re.search(r'\bmain\s*\{([^}]*)\}', css)
        self.assertIsNotNone(m, 'не найдено правило main')
        body = m.group(1)
        width = re.search(r'max-width:\s*(\d+)px', body)
        self.assertIsNotNone(width, 'у main нет max-width')
        self.assertGreaterEqual(int(width.group(1)), 1400,
                                'main должен быть шире 1400px для таблиц')
        self.assertIn('margin: 24px auto', _norm(body), 'центрирование main')

    def test_narrow_main_keeps_margins(self):
        narrow = _media_block(self.css, '@media (max-width: 600px)')
        rules = _rules(narrow)
        self.assertIn('main', rules)
        self.assertIn('margin', _norm(rules['main']))

    def test_results_filter_is_fetch_based(self):
        hid, _, _ = self.itt_heat()
        html = self.client.get('/results?target=heat:%s' % hid).get_data(as_text=True)
        self.assertNotIn('onchange="this.form.submit()"', html)
        self.assertIn('id="results-target-filter"', html)
        self.assertIn('id="results-filter-form"', html)
        self.assertIn('DOMParser', html)
        self.assertIn("document.getElementById('results-container')", html)
        self.assertIn('history.replaceState', html)
        self.assertIn('__resultsSetTarget', html)

    def test_penalties_filter_is_fetch_based(self):
        hid, _, _ = self.itt_heat()
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (hid,))
        html = self.client.get('/penalties').get_data(as_text=True)
        self.assertNotIn('onchange="this.form.submit()"', html)
        self.assertIn('id="penalties-heat-filter"', html)
        self.assertIn('id="penalties-table-card"', html)
        self.assertIn('DOMParser', html)
        self.assertIn("url.searchParams.set('heat'", html)


class E4MobileHeaderTest(ChronoTestCase):
    """E4: имя соревнования и роль видны на телефоне."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.html = self.client.get('/competitions').get_data(as_text=True)

    def test_brand_comp_visible_in_narrow_block(self):
        narrow = _media_block(ui_css(), '@media (max-width: 600px)')
        rules = _rules(narrow)
        self.assertIn('.brand-comp', rules, 'нет правила .brand-comp в 600px')
        body = _norm(rules['.brand-comp'])
        self.assertNotIn('display: none', body)
        self.assertIn('max-width', body, 'имя соревнования должно усекаться')

    def test_role_badge_in_header(self):
        header = self.html[self.html.find('<header>'):self.html.find('</header>')]
        self.assertIn('class="brand-role"', header)
        self.assertIn('Администратор', header)

    def test_role_badge_is_compact(self):
        body = _rule_for(ui_css(), '.brand-role')
        self.assertIsNotNone(body)
        self.assertIn('var(--nav-link)', body)
        self.assertIn('font-size', body)


class E4AccessibilityTest(ChronoTestCase):
    """E4: aria у меню и live-регионов."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.html = self.client.get('/competitions').get_data(as_text=True)

    def test_nav_toggle_aria(self):
        self.assertIn('aria-haspopup="true"', self.html)
        self.assertIn('aria-expanded="false"', self.html)
        # состояние обновляется при открытии/закрытии (JS вынесен в chrono-ui.js)
        self.assertIn("setAttribute('aria-expanded'", ui_js())
        self.assertGreaterEqual(self.html.count('aria-haspopup="true"'), 3)

    def test_mobile_nav_toggle_aria(self):
        """B1: кнопка-меню связана с nav и сообщает своё состояние."""
        header = self.html[self.html.find('<header>'):self.html.find('</header>')]
        self.assertIn('id="nav-toggle"', header)
        self.assertIn('aria-controls="main-nav"', header)
        self.assertIn('aria-expanded="false"', header)
        self.assertIn('aria-label="Меню разделов"', header)
        self.assertIn("classList.toggle('nav-open'", ui_js())

    def test_live_regions(self):
        js = ui_js()
        self.assertIn("'.save-status, #offline-msg'", js)
        self.assertIn("setAttribute('aria-live', 'polite')", js)


class E4RoleNavTest(ChronoTestCase):
    """E4: timekeeper не видит мёртвые ссылки."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def _nav(self, html):
        # B1: nav получил id (aria-controls у кнопки-меню)
        start = html.find('<nav')
        self.assertGreaterEqual(start, 0)
        end = html.find('</nav>', start)
        return html[start:end]

    def test_timekeeper_sees_only_available_sections(self):
        with self.client.session_transaction() as sess:
            # роль берётся из auth выбранного соревнования (chrono/auth.py)
            sess['auth'][sess['comp']]['role'] = 'timekeeper'
            sess['role'] = 'timekeeper'
        html = self.client.get('/manual').get_data(as_text=True)
        nav = self._nav(html)
        self.assertIn('Хронометраж', nav)
        self.assertNotIn('Сейчас идёт', nav)
        self.assertNotIn('>Итоги<', nav)
        self.assertNotIn('href="/races"', nav)
        self.assertNotIn('Соревнование <span class="caret">', nav)
        self.assertNotIn('>Результаты <span', nav)

    def test_admin_still_sees_all_sections(self):
        html = self.client.get('/races').get_data(as_text=True)
        nav = self._nav(html)
        self.assertIn('Старт', nav)
        self.assertIn('Сейчас идёт', nav)
        self.assertIn('Итоги', nav)
        self.assertIn('Соревнование', nav)


class B2CompNavHintTest(ChronoTestCase):
    """B2: горизонтальные вкладки соревнования — snap и fade у краёв."""

    def setUp(self):
        super().setUp()
        self.css = ui_css()
        self.js = ui_js()

    def test_compnav_scroll_snap(self):
        block = _media_block(self.css, '@media (max-width: 900px)')
        rules = _rules(block)
        self.assertIn('.comp-nav', rules)
        nav = _norm(rules['.comp-nav'])
        self.assertIn('overflow-x: auto', nav)
        self.assertIn('scroll-snap-type: x proximity', nav)
        self.assertIn('.comp-nav a', rules)
        self.assertIn('scroll-snap-align: center', _norm(rules['.comp-nav a']))

    def test_compnav_edge_fade_mask(self):
        block = _media_block(self.css, '@media (max-width: 900px)')
        rules = _rules(block)
        for selector in ('.comp-nav.has-fade-left', '.comp-nav.has-fade-right',
                         '.comp-nav.has-fade-left.has-fade-right'):
            self.assertIn(selector, rules, selector)
            body = _norm(rules[selector])
            self.assertIn('mask-image', body, selector)
            self.assertIn('linear-gradient', body, selector)
            self.assertIn('var(--text)', body, selector)

    def test_compnav_fade_classes_and_center_in_js(self):
        self.assertIn('centerActiveNav', self.js)
        self.assertIn('has-fade-left', self.js)
        self.assertIn('has-fade-right', self.js)
        self.assertIn('scrollWidth - nav.clientWidth', self.js)
        # реагирует на ручную прокрутку вкладок
        self.assertIn("addEventListener('scroll'", self.js)


class E4LoginFontsTest(ChronoTestCase):
    """E4: 16px в полях входа — iOS не зумит страницу."""

    def test_login_inputs_16px(self):
        # /login рендерится только при выбранном соревновании (иначе redirect на index)
        self.client.get('/c/' + self.comp['slug'])
        resp = self.client.get('/login')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        body = _rule_for(_style_text(html), '.login-card input[type=text]')
        self.assertIsNotNone(body)
        self.assertIn('font-size: 16px', _norm(body))

    def test_manage_login_inputs_16px(self):
        html = self.client.get('/manage').get_data(as_text=True)
        self.assertIn('id="username"', html, 'ожидалась страница входа в управление')
        rules = _rules(_style_text(html))
        body = _norm(rules.get('input', ''))
        self.assertIn('font-size: 16px', body)


class C10CategoriesEmptyStateTest(ChronoTestCase):
    """C10: при нуле кругов объясняем, что делать."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    def test_empty_state_when_no_laps(self):
        with self.conn:
            self.conn.execute('DELETE FROM lap_types WHERE competition_id = ?', (self.cid,))
        html = self.client.get('/competitions/%s/categories' % self.cid).get_data(as_text=True)
        self.assertIn('Сначала создайте круг', html)
        self.assertIn('/competitions/%s/laps' % self.cid, html)

    def test_no_empty_state_when_lap_exists(self):
        html = self.client.get('/competitions/%s/categories' % self.cid).get_data(as_text=True)
        self.assertNotIn('Сначала создайте круг', html)


class C10CompetitionNavTest(ChronoTestCase):
    """C10: страницы саморегистрации подключают _competition_nav."""

    def test_registration_has_competition_nav(self):
        self.login_admin()
        for url in ('/registration', '/registrations'):
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn('class="comp-nav"', html, url)
            self.assertIn('Категории', html, url)
            self.assertIn('Участники', html, url)

class D4MobileTablesTest(ChronoTestCase):
    """D4: penalties и integration — .data-table и карточки на телефоне."""

    def test_penalties_table_uses_data_table_and_cards(self):
        self.login_admin()
        hid, _, _ = self.itt_heat()
        self.board('begin')
        self.board('start')
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (hid,))
        html = self.client.get('/penalties').get_data(as_text=True)
        self.assertIn('class="tw"', html)
        self.assertIn('class="data-table data-table--cards"', html)
        self.assertIn('data-label="Штрафы"', html)
        self.assertIn('data-label="Категория"', html)

    def test_integration_tables_have_data_labels(self):
        self.login_admin()
        cid = self.comp['id']
        from chrono.integration import create_device, issue_key
        did = create_device(self.conn, cid, 'ATC-CARDS', 'Карточки', 'finish', None)
        issue_key(self.conn, cid, did, 'admin')
        html = self.client.get(f'/competitions/{cid}/integration').get_data(as_text=True)
        self.assertIn('data-table--cards', html)
        self.assertIn('data-label="Серийный номер"', html)
        self.assertIn('data-label="Название"', html)

    def test_penalty_reasons_table_uses_data_table(self):
        self.login_admin()
        html = self.client.get('/penalties/reasons').get_data(as_text=True)
        self.assertIn('class="data-table"', html)
        self.assertIn('class="tw"', html)


class D5EmptyCtaTest(ChronoTestCase):
    """D5: пустые состояния с действием, результаты сами выбирают старт."""

    def test_dashboard_empty_has_races_cta(self):
        self.login_admin()
        html = self.client.get('/dashboard').get_data(as_text=True)
        self.assertIn('Нет активных стартов', html)
        self.assertIn('К стартам', html)
        self.assertIn('href="/races"', html)

    def test_results_without_target_selects_last_finished_heat(self):
        self.login_admin()
        cat = self.add_category('Финишная', 1)
        pid = self.add_participant(1, 'Финишёр', cat)
        h_done = self.add_heat(1, 'itt')
        self.add_to_heat(h_done, [pid])
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET status = 'finished', finished_at = '2026-12-14T12:00:00' WHERE id = ?",
                (h_done,))
        h_run = self.add_heat(2, 'itt')
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (h_run,))
        html = self.client.get('/results').get_data(as_text=True)
        self.assertRegex(html, r'value="heat:%d"\s+selected' % h_done)

    def test_results_empty_has_cta_when_no_heats(self):
        self.login_admin()
        html = self.client.get('/results').get_data(as_text=True)
        self.assertIn('К стартам', html)
        self.assertIn('href="/races"', html)

    def test_manual_empty_has_choose_competition_link(self):
        text = (Path(__file__).resolve().parents[1] / 'templates' / 'manual.html').read_text(encoding='utf-8')
        self.assertIn('Выбрать соревнование', text)
        self.assertIn("url_for('index'", text)
