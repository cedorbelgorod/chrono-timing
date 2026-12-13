# -*- coding: utf-8 -*-
"""C5 + C4: непрерывное добавление из очереди и пагинация списка участников.

Проверяем наблюдаемое поведение страницы участников:
- «Добавить и ещё» оставляет панель открытой и возвращает фокус на ФИО;
- клавиатурная навигация (Enter — далее, Ctrl+Enter — сохранить) присутствует;
- список отдаётся страницами, переключатель размера и фильтры сохраняются;
- фильтры nonum/noheat/mismatch и поиск работают вместе с пагинацией;
- в ответе нет одновременной десктоп-таблицы и мобильных карточек (один рендер);
- дубль ФИО+год при ручном добавлении даёт предупреждение.
"""
import os
import re

from tests.support import ChronoTestCase

ROW_RE = re.compile(r'<tr class="part-row')
ROWS = '<tr class="part-row'
NEXT_RE = re.compile(r'<a class="btn btn-ghost btn-sm" href="([^"]+)" rel="next">')
PANEL_RE = re.compile(r'<section class="add-panel" id="add-panel"([^>]*)>')


class ParticipantsFlowTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    # ---------- помощники ----------
    def _url(self, **params):
        from urllib.parse import urlencode
        base = f'/competitions/{self.cid}'
        return base + ('?' + urlencode(params) if params else '')

    def _page(self, **params):
        resp = self.client.get(self._url(**params))
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def _add(self, **data):
        payload = {'gender': 'M'}
        payload.update(data)
        return self.client.post(f'/competitions/{self.cid}/participants/add',
                                data=payload, follow_redirects=True)

    def _populate(self, count=60, category_id=None):
        """60 участников: 5 «чистых» и 55 с проблемами (без номера/старта/возраста)."""
        cat = category_id if category_id is not None else self.add_category('Юноши', laps=1)
        with self.conn:
            self.conn.execute(
                'UPDATE categories SET gender = ?, year_from = ?, year_to = ? WHERE id = ?',
                ('M', 2010, 2012, cat))
            hid = self.conn.execute(
                "INSERT INTO heats (competition_id, heat_number, status, format, start_order) "
                "VALUES (?, 1, 'pending', 'mass', 'number')", (self.cid,)).lastrowid
            for i in range(1, count + 1):
                good = i <= 5
                pid = self.conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name, gender, '
                    'birth_year, category_id, city, team) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (self.cid, i if good else None,
                     'Участник %02d' % i,
                     'M', 2011 if good else 2000, cat, 'Белгород', 'Клуб')
                ).lastrowid
                if good:
                    self.conn.execute(
                        "INSERT INTO heat_participants (heat_id, participant_id, status) "
                        "VALUES (?, ?, 'active')", (hid, pid))
        return cat

    # ---------- C5: непрерывное добавление ----------
    def test_add_and_more_keeps_panel_open(self):
        self.add_category('Тестовая')
        html = self._add(full_name='Первый Очередной', birth_year='2010',
                         add_mode='more').get_data(as_text=True)
        panel_attrs = PANEL_RE.search(html).group(1)
        self.assertNotIn('hidden', panel_attrs)
        # оба варианта сохранения на месте
        self.assertIn('name="add_mode" value="more"', html)
        self.assertIn('name="add_mode" value="close"', html)
        self.assertIn('Добавить и ещё', html)

    def test_regular_add_closes_panel(self):
        self.add_category('Тестовая')
        html = self._add(full_name='Второй Очередной', birth_year='2011',
                         add_mode='close').get_data(as_text=True)
        panel_attrs = PANEL_RE.search(html).group(1)
        self.assertIn('hidden', panel_attrs)

    def test_add_panel_restores_focus_and_keeps_sticky_fields(self):
        self.add_category('Тестовая')
        html = self._add(full_name='Третий Очередной', add_mode='more').get_data(as_text=True)
        # фокус на ФИО при открытой панели
        self.assertIn("panel.querySelector('input[name=\"full_name\"]')", html)
        self.assertIn('restoreSticky()', html)
        self.assertIn("sessionStorage", html)
        self.assertIn("'category_id', 'city', 'team'", html)

    def test_enter_navigation_markup(self):
        self.add_category('Тестовая')
        self.add_participant(1, 'Первый Участник')
        html = self._page()
        self.assertIn('data-enter-nav="1"', html)
        # Enter — следующее поле / строка, Ctrl+Enter — сохранить
        self.assertIn('e.ctrlKey || e.metaKey', html)
        self.assertIn('fields[i + 1]', html)
        self.assertIn('navFields()', html)
        self.assertIn("e.key === 'Enter'", html)
        # «/» — быстрый фокус в поиск
        self.assertIn("e.key !== '/'", html)

    def test_people_suggestions_threshold_raised(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'static', 'people.js')
        with open(path, encoding='utf-8') as fh:
            js = fh.read()
        self.assertNotIn('list.length >= 5', js)
        self.assertIn('list.length === 0', js)
        self.assertIn('list.slice(0, 12)', js)

    def test_duplicate_name_and_year_warns_without_insert(self):
        self.add_category('Тестовая')
        self._add(full_name='Иванов Иван', birth_year='2010', number='7')
        resp = self._add(full_name='Иванов Иван', birth_year='2010', number='8')
        html = resp.get_data(as_text=True)
        self.assertIn('Похожий участник уже есть', html)
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND full_name = ?',
            (self.cid, 'Иванов Иван')).fetchone()[0]
        self.assertEqual(count, 1)

    def test_same_name_other_year_is_not_duplicate(self):
        self.add_category('Тестовая')
        self._add(full_name='Петров Пётр', birth_year='2010')
        resp = self._add(full_name='Петров Пётр', birth_year='2011')
        self.assertNotIn('Похожий участник уже есть', resp.get_data(as_text=True))
        count = self.conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND full_name = ?',
            (self.cid, 'Петров Пётр')).fetchone()[0]
        self.assertEqual(count, 2)

    # ---------- C4: пагинация ----------
    def test_pagination_limits_rows_and_has_switch(self):
        self._populate(60)
        html = self._page()
        self.assertEqual(len(ROW_RE.findall(html)), 50)
        self.assertIn('id="participants-pager"', html)
        self.assertIn('страница 1 из 2', html)
        # переключатель размера страницы
        self.assertRegex(html, r'href="[^"]*per=100[^"]*">100<')
        self.assertRegex(html, r'href="[^"]*per=200[^"]*">200<')
        # страница 2 отдаёт остаток
        second = self._page(page=2)
        self.assertEqual(len(ROW_RE.findall(second)), 10)
        self.assertIn('страница 2 из 2', second)

    def test_empty_filter_result_has_explanation(self):
        self._populate(10)
        html = self._page(q='НетТакогоЧеловека')
        self.assertEqual(len(ROW_RE.findall(html)), 0)
        self.assertIn('По выбранным фильтрам участников нет', html)
        self.assertNotIn('Пока нет участников', html)

    def test_bad_per_and_page_are_safe(self):
        self._populate(60)
        html = self._page(per=999, page=99)
        self.assertEqual(len(ROW_RE.findall(html)), 10)  # последняя страница при per=50
        self.assertIn('страница 2 из 2', html)

    def test_per_page_switch_limits_rows(self):
        self._populate(60)
        html = self._page(per=50)
        self.assertEqual(len(ROW_RE.findall(html)), 50)
        href = NEXT_RE.search(html).group(1)
        self.assertIn('per=50', href)

    def test_filters_survive_pagination(self):
        self._populate(60)
        checks = (
            ('nonum=1', 'nonum=1', {'nonum': 1}, None),
            ('noheat=1', 'noheat=1', {'noheat': 1}, None),
            ('mismatch=1', 'mismatch=1', {'mismatch': 1}, None),
            ('city', 'city=', {'city': 'белгород'}, 'value="белгород"'),
            ('order=name', 'order=name', {'order': 'name'}, None),
        )
        for label, href_needle, params, html_needle in checks:
            html = self._page(**params)
            if html_needle:
                self.assertIn(html_needle, html, label)
            rows = len(ROW_RE.findall(html))
            self.assertLessEqual(rows, 50, label)
            href = NEXT_RE.search(html)
            self.assertIsNotNone(href, label)
            self.assertIn(href_needle, href.group(1), label)

    def test_nonum_noheat_mismatch_counts_with_pagination(self):
        self._populate(60)
        # без номера, вне стартов и не по возрасту — одна и та же группа 55 человек
        for flag in ('nonum=1', 'noheat=1', 'mismatch=1'):
            html = self._page(**{flag.split('=')[0]: 1})
            self.assertIn('найдено 55', html, flag)
            self.assertEqual(len(ROW_RE.findall(html)), 50, flag)
            self.assertIn(flag, NEXT_RE.search(html).group(1), flag)
            # «чистые» участники в фильтр не попадают
            self.assertNotIn('Участник 01', html, flag)

    def test_search_works_across_pages(self):
        self._populate(60)
        html = self._page(q='Участник 55')
        self.assertEqual(len(ROW_RE.findall(html)), 1)
        self.assertIn('Участник 55', html)
        # сводка «показано N из всех» учитывает серверный поиск
        self.assertIn('показано <b>1</b> из <b>60</b>', html)
        self.assertNotIn('Участник 56', html)

    # ---------- C4: одинарный рендер ----------
    def test_single_render_desktop_table_without_mobile_cards(self):
        cat = self.add_category('Категория А')
        self.add_participant(1, 'Первый Участник', cat)
        self.add_participant(2, 'Второй Участник', cat)
        self.add_participant(3, 'Третий Участник', cat)
        html = self._page()
        self.assertIn('id="participants-table"', html)
        self.assertIn('<table id="participants-table"', html)
        # мобильные карточки не отдаются сервером — их строит скрипт на узком экране
        self.assertNotIn('class="m-person', html)
        self.assertIn('id="m-part-list"', html)
        self.assertIn('body.classList.add(\'m-cards\')', html)
        self.assertIn("matchMedia('(max-width: 900px)')", html)
        # модалка «город/команда» — по одной на участника, без дублей
        self.assertEqual(html.count('class="part-modal"'), 3)

    def test_mobile_view_keeps_edit_sheet(self):
        self.add_category('Категория А')
        self.add_participant(1, 'Первый Участник')
        html = self._page()
        self.assertIn('id="m-edit-sheet"', html)
        self.assertIn('id="m-edit-save"', html)
        self.assertIn('data-del-url="/participants/', html)
