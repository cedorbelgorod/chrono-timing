# -*- coding: utf-8 -*-
"""Регрессии визуального аудита 16.12.2026 (задачи T01–T15).

Проверки статические/шаблонные: фиксируют контракт разметки, CSS и JS,
который легко потерять при следующей правке интерфейса. Поведение в
браузере дополнительно проверяется e2e/ручным smoke после деплоя.
"""
import io
import os
import re

from tests.support import BASE, ChronoTestCase, chrono
from tests.ui_assets import ui_css


def _read(*parts):
    with io.open(os.path.join(BASE, *parts), encoding='utf-8') as fh:
        return fh.read()


def _norm(text):
    return re.sub(r'\s+', ' ', text)


class MassStartVisualRegressionsTest(ChronoTestCase):
    def test_start_time_save_requests_forced_refresh_and_queues_it(self):
        html = _read('templates', 'races.html')
        self.assertIn("let pendingForce = false;", html)
        self.assertIn('if (busy) {', html)
        self.assertIn('if (force) pendingForce = true;', html)
        self.assertIn('if (pendingForce) {', html)
        self.assertIn('refresh(true);', html)
        # именно обработчик start_at, а не какое-то другое сохранение
        handler = html[html.index("box.dataset.startAt = startAtInput.value;"):]
        handler = handler[:handler.index('.catch(')]
        self.assertIn("window.__refreshHeats()", handler)

    def test_dns_confirmation_depends_on_running_state(self):
        html = _read('templates', 'races.html')
        self.assertIn('var onCourse = dnsRow && dnsRow.dataset.status === \'running\';', html)
        self.assertIn('Участник уже на дистанции — отметить как не стартовавшего?', html)
        self.assertIn('Участник не выйдет на старт.', html)

    def test_time_edit_buttons_are_touch_sized(self):
        tpl = _read('templates', '_heats_list.html')
        self.assertEqual(tpl.count('class="heat-time-edit'), 4)
        self.assertEqual(tpl.count('class="heat-time-del"'), 2)
        css = _read('templates', 'races.html')
        coarse = css[css.index('@media (pointer: coarse)'):]
        self.assertIn('.heat-time-edit', coarse)
        self.assertIn('min-height: 44px', coarse)
        self.assertIn('min-width: 44px', coarse)


class SaveBarRegressionsTest(ChronoTestCase):
    def test_empty_save_bar_hidden_in_both_templates(self):
        for name in ('participants.html', 'categories.html'):
            html = _read('templates', name)
            self.assertIn('<div class="save-bar" hidden>', html, name)
            self.assertIn('.save-bar[hidden] { display: none; }', html, name)
            self.assertIn("if (bar) bar.hidden = !text;", html, name)


class PenaltiesMobileRegressionsTest(ChronoTestCase):
    def test_select_can_shrink_within_card(self):
        html = _read('templates', 'penalties.html')
        self.assertRegex(html, r'\.pen-form select[^{]*\{[^}]*min-width:\s*0;[^}]*max-width:\s*100%')
        self.assertIn('.pen-form select[name="race_id"] { flex: 1 1 100%; }', html)


class RaceChartThemeRegressionsTest(ChronoTestCase):
    def test_dark_chart_tab_uses_theme_tokens(self):
        css = _read('static', 'race-chart.css')
        self.assertIn('.rc-tab.on { background: var(--primary-soft); border-color: var(--info-border); color: var(--primary-deep); }', css)
        self.assertNotIn('color: #1e40af', css)

    def test_chart_primitives_use_theme_classes_not_light_hardcodes(self):
        css = _read('static', 'race-chart.css')
        for cls in ('rc-grid-line', 'rc-chart-track', 'rc-chart-point',
                    'rc-axis-text', 'rc-axis-muted', 'rc-chart-value'):
            self.assertIn('.' + cls, css, cls)
        js = _read('static', 'race-chart.js')
        for hard in ("fill:'#f3f4f6'", "fill:'#fff'", "stroke:'#eef0f3'",
                     "fill:'#374151'", "fill:'#9ca3af'"):
            self.assertNotIn(hard, js, hard)
        for cls in ('rc-grid-line', 'rc-chart-track', 'rc-chart-point',
                    'rc-axis-text', 'rc-axis-muted', 'rc-chart-value'):
            self.assertIn(cls, js, cls)

    def test_chart_controls_have_mobile_touch_release(self):
        css = _norm(_read('static', 'race-chart.css'))
        self.assertIn('@media (pointer: coarse)', css)
        self.assertIn('.rc-tab { min-height: 44px', css)


class ThemeContrastRegressionsTest(ChronoTestCase):
    def test_button_primary_uses_dedicated_tokens(self):
        css = ui_css()
        self.assertIn('--btn-primary-bg: #2563eb; --btn-primary-hover: #1d4ed8;', css)
        self.assertIn('.btn-primary { background: var(--btn-primary-bg); border-color: var(--btn-primary-bg); color: var(--on-primary); }', css)
        self.assertIn('.btn-primary:hover { background: var(--btn-primary-hover); }', css)

    def test_dark_weather_button_has_explicit_inverse_tokens(self):
        # Токены не дают светлому тексту оказаться на светло-циановом фоне dark.
        self.assertIn('--weather-btn-bg: #67e8f9; --weather-btn-hover: #a5f3fc; --weather-btn-text: #083344;', ui_css())
        html = _read('templates', 'protocol.html')
        self.assertIn('background: var(--weather-btn-bg); color: var(--weather-btn-text);', html)
        self.assertIn('.btn-weather:hover { background: var(--weather-btn-hover); }', html)
        self.assertIn('.btn-weather { min-height: 44px; }', html)

    def test_mobile_burger_hover_keeps_contrast(self):
        css = ui_css()
        self.assertIn('.nav-burger:hover { color: var(--nav-on-text); background: rgba(147,197,253,.15); }', css)


class ServerAdminHeaderRegressionsTest(ChronoTestCase):
    def test_update_and_downloads_render_marked_header(self):
        self.login_admin()
        for path in ('/update', '/downloads'):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn('<header class="server-admin">', html, path)
            self.assertIn('class="nav-link header-back"', html, path)
        css = ui_css()
        self.assertIn('.header-back {', css)
        self.assertIn('color: var(--nav-link); text-decoration: none;', _norm(css))
        self.assertIn('header.server-admin h1 { display: inline; }', css)
        self.assertIn('.header-back { min-height: 44px;', css)


class MobileMismatchRegressionsTest(ChronoTestCase):
    def test_mobile_builder_keeps_specific_mismatch_reason(self):
        tpl = _read('templates', 'participants.html')
        self.assertNotIn("'⚠ категория'", tpl)
        self.assertIn("const mismatchLabel = row.querySelector('.mismatch-note');", tpl)
        self.assertIn("'m-warn m-person-mismatch'", tpl)


class TouchTargetRegressionsTest(ChronoTestCase):
    def test_laps_and_settings_and_manage_coarse_rules_exist(self):
        laps = _norm(_read('templates', 'laps.html'))
        self.assertIn('.m-lap-actions button { height: auto; min-height: 44px; min-width: 44px;', laps)
        self.assertIn('.m-lap-toolbar .btn { min-height: 44px; }', laps)
        comp = _norm(_read('templates', 'competitions.html'))
        self.assertIn('.dso-chip { min-height: 44px;', comp)
        manage = _norm(_read('templates', 'manage.html'))
        self.assertIn('.menu > summary { width: 44px; height: 44px; }', manage)
        self.assertIn('.mi { min-height: 44px; }', manage)


class DashboardAndPublicRegressionsTest(ChronoTestCase):
    def test_dashboard_participant_word_is_pluralized(self):
        cases = [(0, 'участников'), (1, 'участник'), (2, 'участника'),
                 (4, 'участника'), (5, 'участников'), (11, 'участников'),
                 (21, 'участник'), (22, 'участника'), (25, 'участников')]
        src = _read('templates', '_dashboard_heats.html')
        self.assertIn('{{ participants_word(item.total) }}', src)
        macro = re.search(r'{% macro participants_word.*?{% endmacro %}', src, re.S)
        self.assertIsNotNone(macro)
        # Только изолированный макрос: не рендерим страницу и не открываем БД.
        tpl = chrono.app.jinja_env.from_string(macro.group(0))
        module = tpl.make_module()
        for n, word in cases:
            self.assertEqual(module.participants_word(n), word, n)

    def test_dashboard_table_gets_compact_cells_at_360(self):
        html = _read('templates', 'dashboard.html')
        self.assertIn('@media (max-width: 380px)', html)
        self.assertIn('#dashboard-body .tw table th,', html)
        self.assertIn('padding-left: 2px; padding-right: 2px;', _norm(html))

    def test_finish_board_position_header_not_clipped(self):
        html = _read('templates', 'finish_screen.html')
        self.assertIn('.fs-table .col-pos { width: 38px; }', html)
        self.assertIn('.fs-table th:first-child,', html)
        self.assertIn('padding-left: 0; padding-right: 0; text-align: center;', _norm(html))

    def test_mobile_links_show_full_address_and_buttons_on_next_line(self):
        html = _read('templates', 'competition_links.html')
        self.assertIn('.links-grid .link-input { flex-basis: 100%; width: 100%; }', html)
        self.assertIn('.links-grid .link-row > .btn { flex: 1 1 100px; }', html)
        self.assertIn('if (!input.title) input.title = input.value;', html)
