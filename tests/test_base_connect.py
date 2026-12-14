# -*- coding: utf-8 -*-
"""Задача B9 + остаток E4: глобальный индикатор связи в base.html.

Проверяем, что правка каркаса (её наследуют все шаблоны):
- добавляет тонкую полоску «Нет связи» с role="status"/aria-live;
- по умолчанию полоска скрыта (hidden) и в онлайне не занимает места;
- слушает online/offline и учитывает navigator.onLine;
- стилизована токенами var(--*), без хардкод-цветов;
- содержит @media (prefers-reduced-motion: reduce), гасящий анимации.
"""
import re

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


def _net_strip_rules(css):
    """Пары (селектор, тело) для правил, затрагивающих .net-strip."""
    rules = []
    for m in re.finditer(r'([^{}]*\.net-strip[^{}]*)\{([^{}]*)\}', css):
        rules.append((' '.join(m.group(1).split()), m.group(2)))
    return rules


def _tag(html, element_id):
    m = re.search(r'<[^>]*id="%s"[^>]*>' % re.escape(element_id), html)
    if not m:
        raise AssertionError('не найден элемент #%s' % element_id)
    return m.group(0)


class BaseConnectStripTest(ChronoTestCase):
    """Полоска связи присутствует на любой странице, наследующей base.html."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.html = self.client.get('/competitions').get_data(as_text=True)

    # ---------- разметка ----------
    def test_strip_present_on_page(self):
        self.assertIn('id="net-strip"', self.html)
        self.assertIn('class="net-strip"', self.html)
        self.assertIn('Нет связи — изменения не сохраняются', self.html)

    def test_offline_text_for_admin(self):
        """В админке предупреждаем, что изменения не сохраняются."""
        self.assertIn('Нет связи — изменения не сохраняются', self.html)
        self.assertNotIn('Нет связи — данные могут быть неактуальны', self.html)

    def test_offline_text_for_public_page(self):
        """На публичной странице — про актуальность данных, не про изменения."""
        url = '/p/%s/results' % self.comp['slug']
        html = self.public_client().get(url).get_data(as_text=True)
        self.assertIn('id="net-strip"', html)
        self.assertIn('Нет связи — данные могут быть неактуальны', html)
        self.assertNotIn('Нет связи — изменения не сохраняются', html)
        tag = _tag(html, 'net-strip')
        self.assertIn('data-offline-text="Нет связи — данные могут быть неактуальны"', tag)
        self.assertIn('role="status"', tag)
        self.assertIn('hidden', tag)

    def test_strip_is_accessible(self):
        tag = _tag(self.html, 'net-strip')
        self.assertIn('role="status"', tag)
        self.assertIn('aria-live="polite"', tag)

    def test_strip_hidden_by_default(self):
        """В онлайне полоска не должна занимать место в вёрстке."""
        tag = _tag(self.html, 'net-strip')
        self.assertRegex(tag, r'\shidden(?:\s|>|=)')
        # hidden должен реально прятать: у .net-strip задан display:flex,
        # который иначе перебил бы пользовательское правило [hidden].
        # Каркасный CSS теперь в static/chrono-ui.css (E4-perf).
        self.assertIn('.net-strip[hidden]', ui_css())
        rules = dict(_net_strip_rules(ui_css()))
        body = ' '.join(rules.get('.net-strip[hidden]', '').split())
        self.assertIn('display: none', body)

    def test_strip_present_on_other_pages(self):
        """Правка в base.html, а не в отдельном шаблоне."""
        for url in ('/races', '/manual', '/competitions'):
            html = self.client.get(url).get_data(as_text=True)
            self.assertIn('id="net-strip"', html, url)
            self.assertIn('role="status"', _tag(html, 'net-strip'), url)

    # ---------- слушатели ----------
    def test_online_offline_listeners(self):
        # Слушатели вынесены в static/chrono-ui.js (E4-perf).
        js = ui_js()
        self.assertIn("window.addEventListener('offline'", js)
        self.assertIn("window.addEventListener('online'", js)
        self.assertIn('navigator.onLine', js)

    def test_initial_offline_state_is_rendered(self):
        self.assertIn('if (navigator.onLine === false) showOffline();', ui_js())

    def test_restored_notice_is_short(self):
        """Возврат связи — короткое сообщение и автоскрытие, без спама."""
        js = ui_js()
        self.assertIn('Связь восстановлена', js)
        self.assertIn('setTimeout', js)

    def test_autosave_block_untouched(self):
        """Индикатор не подменяет логику автосохранения."""
        self.assertIn('data-autosave-url', self.html)
        self.assertIn("'⚠ Нет связи с сервером'", self.html)


class BaseConnectCssTest(ChronoTestCase):
    """Стиль полоски — токены проекта, без хардкод-цветов."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.css = ui_css()  # каркасный CSS вынесен в static/chrono-ui.css (E4-perf)

    def test_css_uses_design_tokens(self):
        rules = _net_strip_rules(self.css)
        self.assertTrue(rules, 'нет правил .net-strip')
        joined = ' '.join(body for _, body in rules)
        self.assertIn('var(--', joined)
        self.assertIn('var(--danger-soft)', joined)
        self.assertIn('var(--danger-text)', joined)

    def test_css_has_no_hardcoded_colors(self):
        for selector, body in _net_strip_rules(self.css):
            self.assertNotRegex(body, r'#[0-9a-fA-F]{3,8}', selector)
            self.assertNotRegex(body, r'\brgba?\(', selector)

    def test_strip_is_not_a_copy_of_card_or_btn(self):
        rules = _net_strip_rules(self.css)
        selectors = ' '.join(sel for sel, _ in rules)
        self.assertNotIn('.card', selectors)
        self.assertNotIn('.btn', selectors)


class BaseReducedMotionTest(ChronoTestCase):
    """E4: prefers-reduced-motion сокращает анимации, не ломая показ/скрытие."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        self.css = ui_css()  # каркасный CSS вынесен в static/chrono-ui.css (E4-perf)

    def test_reduced_motion_media_present(self):
        self.assertIn('@media (prefers-reduced-motion: reduce)', self.css)

    def test_reduced_motion_disables_animations_and_transitions(self):
        css = self.css
        block = _media_block(css, '@media (prefers-reduced-motion: reduce)')
        self.assertIn('animation-duration', block)
        self.assertIn('animation-iteration-count', block)
        self.assertIn('transition-duration', block)
        # бесконечная точка «Сейчас идёт» должна быть выключена явно
        self.assertIn('.nav-dot', block)
        self.assertIn('animation: none', block)
        # не трогаем display: шторки/меню должны продолжать открываться
        self.assertNotIn('display:', block)

    def test_reduced_motion_does_not_break_visibility(self):
        css = self.css
        block = _media_block(css, '@media (prefers-reduced-motion: reduce)')
        self.assertNotIn('visibility:', block)
        self.assertNotIn('opacity:', block)
