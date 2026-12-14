# -*- coding: utf-8 -*-
"""Единый вид: токены, общие компоненты, терминология."""
import re
from pathlib import Path

from tests.support import ChronoTestCase
from tests.ui_assets import page_with_assets, ui_css, ui_js


ROOT = Path(__file__).resolve().parents[1]
ZONE_TEMPLATES = (
    'registration', 'registrations', 'app_page', 'sync', 'sync_preview',
    'participants_import', 'categories_import', 'penalty_reasons', '_heats_list',
    '_dashboard_heats', '_results_details', '_startlist_table', 'protocol',
    'manual_start', 'numbers', 'laps', 'checkpoints', 'penalties', 'integration',
    'dashboard', 'manual', 'results',
)


def _rule(css, selector):
    """Тела всех правил, где selector входит в список селекторов целиком."""
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    bodies = []
    for m in re.finditer(r'([^{}]+)\{([^{}]*)\}', css):
        sels = [' '.join(s.split()) for s in m.group(1).split(',')]
        if selector in sels:
            bodies.append(m.group(2))
    return ' '.join(bodies) if bodies else None


class UiTokensTest(ChronoTestCase):
    def test_tokens_present_in_base(self):
        self.login_admin()
        css = ui_css()  # токены вынесены в static/chrono-ui.css (E4-perf)
        self.assertIn('--primary: #2563eb', css)
        self.assertIn('--radius: 8px', css)
        for url in ('/competitions', f'/competitions/{self.comp["id"]}', '/races'):
            html = self.client.get(url).get_data(as_text=True)
            # каждая страница наследует base и подключает общий CSS
            self.assertIn('chrono-ui.css', html, url)

    def test_common_button_classes(self):
        self.login_admin()
        self.add_category('Категория А', 1, 1)
        with self.conn:
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender) "
                "VALUES (?, 1, 'Тестовый Участник', 'M')", (self.comp['id'],))
        html = self.client.get(f'/competitions/{self.comp["id"]}').get_data(as_text=True)
        self.assertIn('class="btn btn-ghost"', html)

    def test_typography_and_radius_scale(self):
        css = ui_css()
        for token, value in (('--fs-xs', '11px'), ('--fs-sm', '12px'), ('--fs-base', '13px'),
                             ('--fs-md', '14px'), ('--fs-lg', '16px'), ('--fs-xl', '18px'),
                             ('--fs-2xl', '22px')):
            self.assertIn('%s: %s' % (token, value), css, token)
        for token in ('--radius-sm', '--radius', '--radius-lg', '--radius-full'):
            self.assertIn(token + ':', css, token)
        for selector, token in (('.data-table th', '--fs-sm'), ('.badge', '--fs-sm'),
                                ('.btn', '--fs-md'), ('.page-head h2', '--fs-2xl'),
                                ('.section-label', '--fs-sm')):
            body = _rule(css, selector)
            self.assertIsNotNone(body, selector)
            self.assertIn('font-size: var(%s)' % token, ' '.join(body.split()), selector)


class UiZoneColorsTest(ChronoTestCase):
    """D2/D6: в шаблонах зоны нет расходящихся fallback и сырых hex."""

    def _text(self, name):
        return (ROOT / 'templates' / ('%s.html' % name)).read_text(encoding='utf-8')

    def test_no_color_fallbacks_in_zone_templates(self):
        pat = re.compile(r'var\(--[a-z0-9-]+,\s*#[0-9a-fA-F]{3,8}\)')
        for name in ZONE_TEMPLATES:
            self.assertIsNone(pat.search(self._text(name)), name)

    def test_no_raw_hex_in_zone_templates_except_print_and_theme_meta(self):
        hexpat = re.compile(r'#[0-9a-fA-F]{3,8}\b')
        for name in ZONE_TEMPLATES:
            if name == 'protocol':
                continue
            text = re.sub(r'<meta name="theme-color"[^>]*>', '', self._text(name))
            match = hexpat.search(text)
            self.assertIsNone(match, '%s: %s' % (name, match.group(0) if match else ''))
        proto = self._text('protocol')
        # D2: не-печатные цвета переведены на токены
        for color in ('#eff6ff', '#bfdbfe', '#1e3a8a', '#1d4ed8'):
            self.assertNotIn(color, proto)
        # печать не тронута
        self.assertIn('#e5e7eb', proto)
        self.assertIn('#fff !important', proto)

    def test_dead_css_and_status_aliases_removed(self):
        css = ui_css()
        for selector in ('.btn-download', '.xlsx-btn', '.tag-ok', '.pill.ok', '.pill.err',
                         '.pill.neutral', '.tag-lapped', '.tag-dnf', '.tag-dns', '.tag-active'):
            self.assertNotIn(selector, css, selector)
        self.assertNotIn('.btn-download', self._text('app_page'))
        self.assertNotIn('.xlsx-btn', self._text('registrations'))
        for name in ZONE_TEMPLATES:
            self.assertNotRegex(self._text(name), r'class="[^"]*\b(?:tag|pill)\b[^"]*"', name)



class UiButtonsTest(ChronoTestCase):
    def test_protocol_buttons_use_common_classes(self):
        self.login_admin()
        html = self.client.get('/protocol').get_data(as_text=True)
        self.assertIn('class="btn btn-secondary"', html)
        self.assertNotIn('class="btn-save"', html)

    def test_toolbar_buttons_use_common_classes(self):
        self.login_admin()
        cid = self.comp['id']
        tags = self.client.get(f'/competitions/{cid}/integration').get_data(as_text=True)
        self.assertIn('class="btn btn-ghost btn-sm"', tags)
        self.assertIn('class="btn btn-primary btn-sm"', tags)
        regs = self.client.get('/registrations').get_data(as_text=True)
        self.assertIn('btn btn-sm btn-ghost', regs)

    def test_links_page_buttons_use_common_classes(self):
        self.login_admin()
        html = self.client.get(f'/competitions/{self.comp["id"]}/links').get_data(as_text=True)
        self.assertIn('btn btn-sm btn-secondary', html)
        self.assertIn('btn btn-sm btn-ghost', html)
        self.assertNotIn('link-btn', html)

    def test_planned_start_time_saved_automatically(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        html = self.client.get('/races').get_data(as_text=True)
        self.assertNotIn('so-start-at-save', html)
        self.assertIn('Время старта сохранено', html)


class UiSharedTableTest(ChronoTestCase):
    def test_participants_use_shared_table(self):
        self.login_admin()
        cat = self.add_category('Общая', 1)
        self.add_participant(1, 'Первый', cat)
        html = self.client.get(f'/competitions/{self.comp["id"]}').get_data(as_text=True)
        self.assertIn('class="data-table"', html)
        self.assertIn('icon-btn trash del-btn', html)


class UiSettingsLayoutTest(ChronoTestCase):
    def test_settings_are_compact_rows(self):
        self.login_admin()
        html = self.client.get('/competitions').get_data(as_text=True)
        self.assertIn('class="set-row"', html)
        self.assertIn('class="set-label"', html)
        self.assertIn('class="set-inline-fields"', html)
        self.assertNotIn('class="comp-grid"', html)
        self.assertNotIn('class="name-form"', html)


class UiSettingsAutosaveTest(ChronoTestCase):
    def test_settings_markup(self):
        self.login_admin()
        html = page_with_assets(self.client.get('/competitions').get_data(as_text=True))
        self.assertIn('data-autosave-url', html)
        self.assertIn('id="settings-status"', html)
        self.assertIn('id="start-date-input"', html)
        self.assertIn('id="date-confirm"', html)
        races = page_with_assets(self.client.get('/races').get_data(as_text=True))
        self.assertIn('data-autosave-url', races)

    def test_name_saved_by_fetch(self):
        self.login_admin()
        resp = self.client.post(
            f'/competitions/{self.comp["id"]}/edit', data={'name': 'Новое название'},
            headers={'X-Requested-With': 'fetch'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {'ok': True, 'name': 'Новое название'})
        self.assertIn('Новое название', self.client.get('/competitions').get_data(as_text=True))

    def test_empty_name_rejected_by_fetch(self):
        self.login_admin()
        resp = self.client.post(
            f'/competitions/{self.comp["id"]}/edit', data={'name': '   '},
            headers={'X-Requested-With': 'fetch'})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.get_json()['ok'])

    def test_start_date_saved_by_fetch(self):
        self.login_admin()
        resp = self.client.post('/competition/start-date', data={'start_date': '2027-05-15'},
                                headers={'X-Requested-With': 'fetch'})
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['date'], '2027-05-15')
        # смена года при наличии участников — просит подтвердить пересчёт
        with self.conn:
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender) "
                "VALUES (?, 1, 'Тестовый Участник', 'M')", (self.comp['id'],))
        resp = self.client.post('/competition/start-date', data={'start_date': '2026-05-15'},
                                headers={'X-Requested-With': 'fetch'})
        data = resp.get_json()
        self.assertTrue(data['need_confirm'])
        self.assertEqual(data['old_year'], 2027)
        self.assertEqual(data['new_year'], 2026)
        # подтверждённый вариант сохраняется
        resp = self.client.post('/competition/start-date',
                                data={'start_date': '2026-05-15', 'recalc': '0'},
                                headers={'X-Requested-With': 'fetch'})
        self.assertTrue(resp.get_json()['ok'])


class UiCategoryCountsTest(ChronoTestCase):
    def test_counts_and_highlighting(self):
        self.login_admin()
        cid = self.comp['id']
        with self.conn:
            ids = []
            for name in ('Пустая', 'Мало', 'Много'):
                ids.append(self.conn.execute(
                    "INSERT INTO categories (competition_id, name, laps_total, gender, sort_order) "
                    "VALUES (?, ?, 1, 'M', 1)", (cid, name)).lastrowid)
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender, category_id) "
                "VALUES (?, 1, 'Мало Участник', 'M', ?)", (cid, ids[1]))
            for n in range(3):
                self.conn.execute(
                    "INSERT INTO participants (competition_id, number, full_name, gender, category_id) "
                    "VALUES (?, ?, 'Много Участник', 'M', ?)", (cid, 10 + n, ids[2]))
        html = self.client.get(f'/competitions/{cid}/categories').get_data(as_text=True)
        self.assertIn('Участники', html)
        # A3: счётчики категорий — единый .badge с модификаторами
        self.assertIn('badge--danger', html)
        self.assertIn('badge--warn', html)
        self.assertIn('badge--neutral', html)
        self.assertIn('cat-row', html)
        self.assertIn('cats-legend', html)


class UiNumbersLiveSearchTest(ChronoTestCase):
    def test_live_search_markup_and_filtering(self):
        self.login_admin()
        cid = self.comp['id']
        with self.conn:
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender) "
                "VALUES (?, 1, 'Иванов Иван', 'M')", (cid,))
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender) "
                "VALUES (?, 2, 'Петров Пётр', 'M')", (cid,))
        html = self.client.get(f'/competitions/{cid}/numbers').get_data(as_text=True)
        self.assertIn('id="num-results"', html)
        self.assertIn('id="num-q"', html)
        self.assertIn('id="num-search-form"', html)
        self.assertIn('setTimeout(search, 300)', html)
        self.assertIn('id="num-reset"', html)
        filtered = self.client.get(f'/competitions/{cid}/numbers?q=Иванов').get_data(as_text=True)
        self.assertIn('Иванов Иван', filtered)
        self.assertNotIn('Петров Пётр', filtered)


class UiRacesParticipantMetaTest(ChronoTestCase):
    def test_gender_is_russian_letter(self):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Девушки', 2, 1)
        with self.conn:
            self.conn.execute(
                "INSERT INTO participants (competition_id, number, full_name, gender, birth_year, category_id) "
                "VALUES (?, 13, 'Спиридонова Варвара', 'F', 2020, ?)", (cid, cat))
        html = self.client.get('/races').get_data(as_text=True)
        # в HTML JSON экранирует кириллицу: \u0416 — это «Ж»
        self.assertIn('"gender": "\\u0416"', html)
        self.assertNotIn('"gender": "F"', html)


class UiDesignSystemClassesTest(ChronoTestCase):
    """Спринт A (CSS): кнопки, бейджи, общие классы, контраст служебного текста."""

    def setUp(self):
        super().setUp()
        self.css = ui_css()

    def test_bare_button_is_neutral(self):
        body = _rule(self.css, 'button')
        self.assertIsNotNone(body)
        norm = ' '.join(body.split())
        self.assertIn('background: var(--surface)', norm)
        self.assertIn('color: var(--text-2)', norm)
        self.assertNotIn('background: var(--primary)', norm)

    def test_on_primary_token_and_usage(self):
        self.assertIn('--on-primary: #fff', self.css)
        for selector in ('.btn-primary', '.btn-danger', '.ui-confirm-ok'):
            body = _rule(self.css, selector)
            self.assertIsNotNone(body, selector)
            self.assertIn('var(--on-primary)', body, selector)
        # в каркасном CSS не осталось жёсткого color:#fff
        self.assertNotRegex(self.css, r'color:\s*#fff\b')

    def test_button_modifiers_and_focus_ring(self):
        for selector in ('.btn-success', '.btn-sm', '.btn-xs'):
            self.assertIn(selector, self.css)
        self.assertIn('button:focus-visible', self.css)
        self.assertIn('.btn:focus-visible', self.css)
        # ghost/danger самодостаточны (padding/radius в общем правиле)
        for selector in ('.btn', '.btn-ghost', '.btn-danger', '.btn-success'):
            body = _rule(self.css, selector)
            self.assertIsNotNone(body, selector)
            self.assertIn('padding:', body, selector)
            self.assertIn('border-radius:', body, selector)

    def test_badges_and_shared_classes(self):
        for selector in ('.badge--ok', '.badge--warn', '.badge--danger', '.badge--neutral',
                         '.badge--info', '.badge--leader', '.status-chip'):
            self.assertIn(selector, self.css, selector)
        for selector in ('.muted', '.hint', '.fold', '.empty--sm', '.section-label',
                         '.is-error', '.is-warn', '.save-bar', '.save-status'):
            self.assertIn(selector, self.css, selector)

    def test_service_text_contrast_tokens(self):
        # C6: --text-4 light/dark обновлены, значение больше не 2.54:1
        self.assertNotIn('--text-4: #9ca3af', self.css)
        self.assertNotIn('--text-4: #64748b', self.css)
        self.assertIn('--text-4: #6a7180', self.css)
        self.assertIn('--text-4: #94a3b8', self.css)


class UiTerminologyTest(ChronoTestCase):
    def test_participants_use_category_wording(self):
        self.login_admin()
        self.add_category('Категория А', 1, 1)
        html = self.client.get(f'/competitions/{self.comp["id"]}').get_data(as_text=True)
        self.assertIn('Назначить категорию', html)
        self.assertIn('— без категории —', html)
        self.assertNotIn('без группы', html)

    def test_nav_menu_opens_one_at_a_time(self):
        self.login_admin()
        # поведение меню вынесено в static/chrono-ui.js (E4-perf)
        js = ui_js()
        self.assertIn("group.addEventListener('mouseenter'", js)
        self.assertIn("menu.classList.add('right')", js)
        # :focus-within держал бы первое меню открытым после клика
        self.assertNotIn('.nav-group:focus-within .nav-menu', js)

    def test_heading_without_emoji(self):
        self.login_admin()
        cid = self.comp['id']
        html = self.client.get(f'/competitions/{cid}/integration').get_data(as_text=True)
        self.assertIn('Интеграция с Атохронометражем', html)
        self.assertNotIn('<h2>📡', html)
