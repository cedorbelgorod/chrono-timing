# -*- coding: utf-8 -*-
"""Конвейер выдачи стартовых номеров: AJAX, Enter, JSON-поиск и массовая выдача."""
from tests.support import ChronoTestCase


class NumbersConveyorTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    # ---------- помощники ----------
    def _add(self, number, name, category_id=None):
        return self.add_participant(number, name, category_id)

    def _issue(self, pid, number=''):
        return self.client.post(
            f'/competitions/{self.cid}/numbers/issue',
            data={'pid': str(pid), 'number': number})

    def _bulk(self, pids=None):
        data = {'pid': [str(pid) for pid in pids]} if pids else {}
        return self.client.post(f'/competitions/{self.cid}/numbers/bulk', data=data)

    def _number(self, pid):
        row = self.conn.execute('SELECT number FROM participants WHERE id = ?', (pid,)).fetchone()
        return row['number'] if row else None

    def _all_numbers(self):
        return [r['number'] for r in self.conn.execute(
            'SELECT number FROM participants WHERE competition_id = ?', (self.cid,)).fetchall()]

    # ---------- AJAX-выдача ----------
    def test_ajax_issue_returns_json_without_redirect(self):
        pid = self._add(None, 'Иванов Иван')
        resp = self._issue(pid, '12')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, 'application/json')
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['number'], 12)
        self.assertEqual(data['pid'], pid)
        self.assertEqual(data['without'], 0)
        self.assertEqual(data['next_number'], 13)
        self.assertEqual(self._number(pid), 12)
        self.assertIn('Выдан', data['message'])

    def test_empty_enter_issues_next_free_number(self):
        self._add(1, 'Первый Участник')
        self._add(3, 'Третий Участник')
        pid = self._add(None, 'Без Номера')
        resp = self._issue(pid, '')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['number'], 4)  # max(1, 3) + 1
        self.assertEqual(data['next_number'], 5)
        self.assertEqual(data['without'], 0)
        self.assertEqual(self._number(pid), 4)

    def test_occupied_number_reports_owner_and_keeps_data(self):
        owner = self._add(5, 'Занятый Номер')
        pid = self._add(None, 'Новый Участник')
        resp = self._issue(pid, '5')
        self.assertEqual(resp.status_code, 409)
        data = resp.get_json()
        self.assertFalse(data['ok'])
        self.assertIn('занят', data['error'])
        self.assertIn('Занятый Номер', data['error'])
        # данные не испортились: занятый номер остался у владельца, новому не выдан
        self.assertEqual(self._number(owner), 5)
        self.assertIsNone(self._number(pid))

    def test_form_post_still_works_without_js(self):
        pid = self._add(None, 'Без Скриптов')
        resp = self.client.post(
            f'/competitions/{self.cid}/numbers',
            data={'pid': str(pid), 'number': '', 'q': ''})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._number(pid), 1)

    # ---------- JSON-поиск ----------
    def test_json_search_finds_by_name_and_number(self):
        self._add(7, 'Иванов Иван')
        self._add(None, 'Петров Пётр')

        by_name = self.client.get(
            f'/competitions/{self.cid}/numbers/search?q=иВаН').get_json()
        self.assertTrue(by_name['ok'])
        self.assertEqual(by_name['count'], 1)
        self.assertEqual(by_name['items'][0]['full_name'], 'Иванов Иван')
        self.assertEqual(by_name['items'][0]['number'], 7)

        by_number = self.client.get(
            f'/competitions/{self.cid}/numbers/search?q=7').get_json()
        self.assertEqual([p['full_name'] for p in by_number['items']], ['Иванов Иван'])

        empty = self.client.get(
            f'/competitions/{self.cid}/numbers/search').get_json()
        self.assertEqual(empty['count'], 2)
        self.assertEqual(empty['without'], 1)
        self.assertEqual(empty['next_number'], 8)

    # ---------- массовая выдача ----------
    def test_bulk_assigns_sequential_numbers_without_duplicates_or_overwrites(self):
        occupied_a = self._add(2, 'Альфа Занятая')
        occupied_b = self._add(5, 'Бета Занятая')
        first = self._add(None, 'Волков Иван')
        second = self._add(None, 'Громов Пётр')

        resp = self._bulk()
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['without'], 0)
        self.assertEqual(data['skipped'], 0)
        by_name = {item['full_name']: item['number'] for item in data['issued']}
        self.assertEqual(by_name, {'Волков Иван': 6, 'Громов Пётр': 7})

        self.assertEqual(self._number(first), 6)
        self.assertEqual(self._number(second), 7)
        self.assertEqual(self._number(occupied_a), 2)
        self.assertEqual(self._number(occupied_b), 5)
        numbers = self._all_numbers()
        self.assertEqual(len(numbers), len(set(numbers)))

    def test_bulk_is_noop_when_everyone_has_a_number(self):
        pid = self._add(10, 'Уже С Номером')
        data = self._bulk().get_json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['count'], 0)
        self.assertEqual(data['without'], 0)
        self.assertEqual(self._number(pid), 10)

    # ---------- разметка ----------
    def test_markup_has_enter_conveyor_and_bulk_action(self):
        self._add(None, 'Иванов Иван')
        html = self.client.get(
            f'/competitions/{self.cid}/numbers').get_data(as_text=True)
        self.assertIn('id="num-page"', html)
        self.assertIn('data-issue-url=', html)
        self.assertIn('data-search-url=', html)
        self.assertIn('data-next-number=', html)
        self.assertIn('id="num-status"', html)
        self.assertIn('Осталось без номера:', html)
        self.assertIn('id="num-bulk"', html)
        self.assertIn('Выдать номера по порядку', html)
        self.assertIn('data-url=', html)
        self.assertIn('enterkeyhint="next"', html)
        self.assertIn('focusNextWithout', html)
