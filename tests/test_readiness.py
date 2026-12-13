# -*- coding: utf-8 -*-
"""C3: честная «Готовность к старту» — качественные счётчики и фильтры-ссылки."""
import re

from tests.support import ChronoTestCase


CHIP_RE = re.compile(
    r'<a class="status-chip([^"]*)"\s+href="([^"]*)"[^>]*>(.*?)</a>', re.S)


class ReadinessTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()
        self.cid = self.comp['id']

    # ---------- помощники ----------
    def _html(self):
        resp = self.client.get('/competitions')
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def _chip(self, html, label):
        """Вернуть (классы, href, текст) чипа по началу подписи."""
        for m in CHIP_RE.finditer(html):
            text = ' '.join(re.sub(r'<[^>]+>', ' ', m.group(3)).split())
            if text.startswith(label):
                return m.group(1).split(), m.group(2), text
        raise AssertionError('чип «%s» не найден' % label)

    def _category(self, name='Юноши', gender=None, year_from=None, year_to=None):
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO categories (competition_id, name, laps_total, sort_order, '
                'gender, year_from, year_to) VALUES (?, ?, 1, 0, ?, ?, ?)',
                (self.cid, name, gender, year_from, year_to))
        return cur.lastrowid

    def _participant(self, number, name, category_id=None, gender='M', birth_year=None):
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO participants (competition_id, number, full_name, gender, '
                'birth_year, category_id) VALUES (?, ?, ?, ?, ?, ?)',
                (self.cid, number, name, gender, birth_year, category_id))
        return cur.lastrowid

    def _heat(self, pid=None, start_at='2026-12-13T10:00'):
        hid = self.add_heat(1)
        if pid is not None:
            self.add_to_heat(hid, [pid])
        with self.conn:
            self.conn.execute('UPDATE heats SET start_at = ? WHERE id = ?', (start_at, hid))
        return hid

    # ---------- счётчики ----------
    def test_no_category_chip_is_todo(self):
        cat = self.add_category('Юноши')
        self.add_participant(1, 'С Категорией', cat)
        self.add_participant(2, 'Без Категории')
        classes, href, text = self._chip(self._html(), 'Без категории')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Без категории 1')
        self.assertIn('cat=0', href)

    def test_no_number_chip_is_todo(self):
        cat = self.add_category('Юноши')
        self.add_participant(1, 'С Номером', cat)
        self.add_participant(None, 'Без Номера', cat)
        classes, href, text = self._chip(self._html(), 'Без номера')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Без номера 1')
        self.assertIn('nonum=1', href)

    def test_not_in_heats_chip_is_todo(self):
        cat = self.add_category('Юноши')
        in_heat = self.add_participant(1, 'В Старте', cat)
        self.add_participant(2, 'Вне Старта', cat)
        self._heat(in_heat)
        classes, href, text = self._chip(self._html(), 'Не в стартах')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Не в стартах 1')
        self.assertIn('noheat=1', href)

    def test_empty_heat_chip_is_todo(self):
        self._heat()
        classes, href, text = self._chip(self._html(), 'Пустые старты')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Пустые старты 1')

    def test_heat_without_start_at_chip_is_todo(self):
        cat = self.add_category('Юноши')
        pid = self.add_participant(1, 'Участник', cat)
        self._heat(pid, start_at=None)
        classes, href, text = self._chip(self._html(), 'Без планового времени')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Без планового времени 1')

    def test_mismatch_chip_is_todo(self):
        cat = self._category('Мальчики', gender='M', year_from=2010, year_to=2012)
        self._participant(1, 'Верный Возраст', cat, birth_year=2011)
        self._participant(2, 'Неверный Возраст', cat, birth_year=2000)
        classes, href, text = self._chip(self._html(), 'Не по возрасту/полу')
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Не по возрасту/полу 1')
        self.assertIn('mismatch=1', href)

    def test_all_clean_chips_are_ready(self):
        cat = self.add_category('Общая')
        pid = self.add_participant(1, 'Готовый Участник', cat)
        self._heat(pid)
        html = self._html()
        for label in ('Без категории', 'Без номера', 'Не в стартах',
                      'Не по возрасту/полу', 'Пустые старты', 'Без планового времени',
                      'Старты'):
            classes, _href, _text = self._chip(html, label)
            self.assertIn('ready', classes, label)
            self.assertNotIn('todo', classes, label)
        classes, _href, _text = self._chip(html, 'Номера')
        self.assertIn('ready', classes)

    def test_tags_chip_is_neutral(self):
        cat = self.add_category('Общая')
        self.add_participant(1, 'С Номером', cat)
        classes, _href, text = self._chip(self._html(), 'Метки')
        self.assertNotIn('todo', classes)
        self.assertNotIn('ready', classes)
        self.assertEqual(text, 'Метки 0 / 1')

    def test_partial_numbers_chip_is_todo_not_empty_class(self):
        cat = self.add_category('Юноши')
        self.add_participant(1, 'С Номером', cat)
        self.add_participant(None, 'Без Номера', cat)
        classes, _href, text = self._chip(self._html(), 'Номера')
        self.assertTrue(classes)
        self.assertIn('todo', classes)
        self.assertEqual(text, 'Номера 1 / 2')

    # ---------- фильтры-ссылки ----------
    def test_chip_links_filter_participants(self):
        cat = self.add_category('Общая')
        p_cat = self.add_participant(1, 'Альфа В Категории', cat)
        p_nocat = self.add_participant(2, 'Бета Без Категории')
        p_nonum = self.add_participant(None, 'Гамма Без Номера', cat)
        p_noheat = self.add_participant(4, 'Дельта Без Старта', cat)
        # все, кроме «Дельта», состоят в незавершённом старте
        hid = self._heat(p_cat)
        self.add_to_heat(hid, [p_nocat, p_nonum])

        html = self._html()
        checks = (
            ('Без категории', 'cat=0', 'Бета Без Категории', 'Альфа В Категории'),
            ('Без номера', 'nonum=1', 'Гамма Без Номера', 'Альфа В Категории'),
            ('Не в стартах', 'noheat=1', 'Дельта Без Старта', 'Альфа В Категории'),
        )
        for label, needle, expected, absent in checks:
            _classes, href, _text = self._chip(html, label)
            self.assertIn(needle, href)
            page = self.client.get(href).get_data(as_text=True)
            self.assertIn(expected, page, label)
            self.assertNotIn(absent, page, label)

    def test_mismatch_link_filters_participants(self):
        cat = self._category('Мальчики', gender='M', year_from=2010, year_to=2012)
        self._participant(1, 'Верный Возраст', cat, birth_year=2011)
        self._participant(2, 'Неверный Возраст', cat, birth_year=2000)
        _classes, href, _text = self._chip(self._html(), 'Не по возрасту/полу')
        self.assertIn('mismatch=1', href)
        page = self.client.get(href).get_data(as_text=True)
        self.assertIn('Неверный Возраст', page)
        self.assertNotIn('Верный Возраст', page)
