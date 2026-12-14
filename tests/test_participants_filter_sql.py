# -*- coding: utf-8 -*-
"""C4/C8 (остаток): SQL-фильтры кириллицы и live-фильтры участников.

Проверяем:
- на соединении SQLite зарегистрированы Unicode-lower(), NOCASE и chrono_norm();
- поиск q и фильтры город/команда регистронезависимы для кириллицы и идут в SQL
  (а не перебором всех строк в Python);
- пагинация сохраняет q, город, команду, размер страницы;
- q попадает в ссылки сортировки;
- nonum / noheat / mismatch продолжают работать вместе с SQL-фильтрами;
- разметка live-фильтров (fetch-подмена списка, URL, скролл) присутствует.
"""
import re
from html import unescape
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from tests.support import ChronoTestCase

ROW_RE = re.compile(r'<tr class="part-row')
NEXT_RE = re.compile(r'<a class="btn btn-ghost btn-sm" href="([^"]+)" rel="next">')
SORT_NAME_RE = re.compile(
    r'<th[^>]*sortable[^>]*>\s*<a href="([^"]+)"[^>]*>\s*ФИО')


class SqlFilterRegistrationTest(ChronoTestCase):
    """Кастомные функции на соединении: кириллица без ICU."""

    def test_lower_is_python_unicode_lower(self):
        row = self.conn.execute("SELECT lower('ПРИВЕТ')").fetchone()
        self.assertEqual(row[0], 'привет')

    def test_nocase_collation_is_cyrillic_aware(self):
        row = self.conn.execute("SELECT 'ПРИВЕТ' = 'привет' COLLATE NOCASE").fetchone()
        self.assertEqual(row[0], 1)

    def test_chrono_norm_matches_python_norm_name(self):
        row = self.conn.execute(
            "SELECT chrono_norm('  Пётр   Иванов ')").fetchone()
        self.assertEqual(row[0], 'петр иванов')


class ParticipantsSqlFilterTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']
        self.cat = self.add_category('Юноши', laps=1)
        with self.conn:
            self.conn.execute(
                'UPDATE categories SET gender = ?, year_from = ?, year_to = ? WHERE id = ?',
                ('M', 2010, 2012, self.cat))

    # ---------- помощники ----------
    def _page(self, **params):
        from urllib.parse import urlencode
        base = f'/competitions/{self.cid}'
        url = base + ('?' + urlencode(params, doseq=True) if params else '')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def _add(self, name, number=None, city='', team='', year=2011,
             category_id=None):
        with self.conn:
            pid = self.conn.execute(
                'INSERT INTO participants (competition_id, number, full_name, gender, '
                'birth_year, category_id, city, team) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (self.cid, number, name, 'M', year,
                 self.cat if category_id is None else category_id, city, team)
            ).lastrowid
        return pid

    def _add_heat(self, pids):
        with self.conn:
            hid = self.conn.execute(
                "INSERT INTO heats (competition_id, heat_number, status, format, start_order) "
                "VALUES (?, 1, 'pending', 'mass', 'number')", (self.cid,)).lastrowid
            for pid in pids:
                self.conn.execute(
                    "INSERT INTO heat_participants (heat_id, participant_id, status) "
                    "VALUES (?, ?, 'active')", (hid, pid))
        return hid

    # ---------- поиск и фильтры ----------
    def test_search_q_is_case_insensitive_for_cyrillic(self):
        self._add('Пётр Иванов', 7, 'Белгород', 'Ветер')
        self._add('Анна Смирнова', 8, 'Москва', 'Ветер')
        html = self._page(q='иВаНоВ')
        self.assertEqual(len(ROW_RE.findall(html)), 1)
        self.assertIn('Пётр Иванов', html)
        self.assertNotIn('Анна Смирнова', html)
        # «ё» и «е» считаются одной буквой — как в прежнем Python-фильтре
        html = self._page(q='петр')
        self.assertEqual(len(ROW_RE.findall(html)), 1)
        self.assertIn('Пётр Иванов', html)

    def test_search_q_finds_number(self):
        self._add('Пётр Иванов', 7, 'Белгород')
        self._add('Анна Смирнова', 8, 'Москва')
        html = self._page(q='7')
        self.assertIn('Пётр Иванов', html)
        self.assertNotIn('Анна Смирнова', html)

    def test_city_and_team_filters_are_case_insensitive(self):
        self._add('Пётр Иванов', 7, 'Белгород', 'Клуб Ветер')
        self._add('Анна Смирнова', 8, 'Москва', 'Клуб Ветер')
        self._add('Иван Петров', 9, 'белгород', 'Другая команда')

        html = self._page(city='бЕлГоРоД')
        rows_upper = len(ROW_RE.findall(html))
        self.assertEqual(rows_upper, 2)
        self.assertIn('Пётр Иванов', html)
        self.assertIn('Иван Петров', html)
        self.assertNotIn('Анна Смирнова', html)

        html = self._page(team='вЕтЕр')
        self.assertEqual(len(ROW_RE.findall(html)), 2)
        self.assertIn('Пётр Иванов', html)
        self.assertIn('Анна Смирнова', html)
        self.assertNotIn('Иван Петров', html)

    def test_city_filter_runs_in_sql_not_python(self):
        """Если бы город фильтровался в Python, _norm_name вызвался бы на каждую строку."""
        for i in range(1, 41):
            self._add('Белгородский %02d' % i, i, 'Белгород', 'Клуб')
        for i in range(41, 61):
            self._add('Московский %02d' % i, i, 'Москва', 'Клуб')

        from chrono.views import catalog as catalog_views
        original = catalog_views._norm_name
        calls = []

        def spy(value):
            calls.append(value)
            return original(value)

        with mock.patch.object(catalog_views, '_norm_name', side_effect=spy):
            html = self._page(city='белгород')
        self.assertEqual(len(ROW_RE.findall(html)), 40)
        self.assertIn('Белгородский 01', html)
        self.assertNotIn('Московский 41', html)
        # один вызов на построение SQL-шаблона (не на каждого участника)
        self.assertLessEqual(len(calls), 3,
                             'city-фильтр перебирает строки в Python: %d вызовов' % len(calls))

    def test_filters_and_q_survive_pagination(self):
        for i in range(1, 61):
            self._add('Участник %02d' % i, i, 'Белгород', 'Клуб')
        for i in range(61, 71):
            self._add('Участник %02d' % i, i, 'Москва', 'Клуб')

        html = self._page(city='белгород', q='Участник', per=50)
        self.assertEqual(len(ROW_RE.findall(html)), 50)
        href = NEXT_RE.search(html)
        self.assertIsNotNone(href)
        parts = urlsplit(unescape(href.group(1)))
        params = parse_qs(parts.query)
        self.assertEqual(params.get('city'), ['белгород'])
        self.assertEqual(params.get('q'), ['Участник'])
        self.assertEqual(params.get('per'), ['50'])

        html2 = self._page(city='белгород', q='Участник', per=50, page=2)
        self.assertEqual(len(ROW_RE.findall(html2)), 10)
        self.assertNotIn('Участник 61', html2)

    def test_q_is_kept_in_sort_urls(self):
        self._add('Пётр Иванов', 7, 'Белгород')
        html = self._page(q='Иванов', city='белгород')
        match = SORT_NAME_RE.search(html)
        self.assertIsNotNone(match, 'не найдена ссылка сортировки по ФИО')
        params = parse_qs(urlsplit(unescape(match.group(1))).query)
        self.assertEqual(params.get('q'), ['Иванов'])
        self.assertEqual(params.get('city'), ['белгород'])

    # ---------- сложные фильтры остаются рабочими ----------
    def test_nonum_noheat_mismatch_still_work_with_sql_filters(self):
        good = self._add('Хороший Участник', 1, 'Белгород', 'Клуб', year=2011)
        bad_age = self._add('Не По Возрасту', 2, 'Белгород', 'Клуб', year=2000)
        no_number = self._add('Без Номера', None, 'Белгород', 'Клуб', year=2011)
        self._add_heat([good, bad_age])

        html = self._page(mismatch=1, city='белгород')
        self.assertIn('Не По Возрасту', html)
        self.assertNotIn('Хороший Участник', html)
        self.assertNotIn('Без Номера', html)

        html = self._page(nonum=1, city='белгород')
        self.assertIn('Без Номера', html)
        self.assertNotIn('Хороший Участник', html)

        html = self._page(noheat=1, city='белгород')
        self.assertIn('Без Номера', html)
        self.assertNotIn('Хороший Участник', html)

    # ---------- live-фильтры ----------
    def test_live_filter_markup_present(self):
        self._add('Пётр Иванов', 7, 'Белгород')
        html = self._page()
        for needle in ('id="participants-empty"', 'id="participants-modals"',
                       'id="participants-pager"', 'DOMParser',
                       'history.replaceState', 'X-Requested-With',
                       'chronoRebuildParticipantsCards', 'chronoRefreshBulk',
                       'AbortController', 'window.scrollTo'):
            self.assertIn(needle, html, needle)

    def test_empty_result_keeps_list_container_for_live_update(self):
        self._add('Пётр Иванов', 7, 'Белгород')
        html = self._page(q='Нет Такого Человека')
        self.assertEqual(len(ROW_RE.findall(html)), 0)
        self.assertIn('id="participants-empty"', html)
        self.assertIn('По выбранным фильтрам участников нет', html)
        # таблица остаётся в разметке — live-фильтру есть куда подменять строки
        self.assertIn('id="participants-table"', html)
