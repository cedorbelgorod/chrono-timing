# -*- coding: utf-8 -*-
"""C9: счётчик «без категории / без старта» и разделение группы между стартами.

Сценарий: групповая категория на ~100 человек, которую надо разбить на два
заезда. Проверяем, что:
- счётчики на /races совпадают с фильтрами списка участников (cat=0 / noheat=1);
- «разделить группу» создаёт второй старт и переносит в него только выбранных;
- ни один участник не оказывается активным сразу в двух стартах;
- обычное создание старта и запуск не сломаны.
"""
import re

from tests.support import ChronoTestCase, chrono


class RacesGapCounterTest(ChronoTestCase):
    def test_counter_matches_participant_filters(self):
        self.login_admin()
        cat = self.add_category('Категория А', 1)
        in_heat = self.add_participant(1, 'В Старте', cat)
        no_cat = self.add_participant(2, 'Без Категории', None)
        no_heat = self.add_participant(3, 'Без Старта', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [in_heat])

        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('cat=0', html)
        self.assertIn('noheat=1', html)
        no_cat_counter = re.search(r'без категории:\s*<b>(\d+)</b>', html)
        no_heat_counter = re.search(r'без старта:\s*<b>(\d+)</b>', html)
        self.assertIsNotNone(no_cat_counter, 'нет счётчика «без категории»')
        self.assertIsNotNone(no_heat_counter, 'нет счётчика «без старта»')
        self.assertEqual(int(no_cat_counter.group(1)), 1)
        self.assertEqual(int(no_heat_counter.group(1)), 2)

        # ссылка ведёт ровно в тот же список, что и фильтр
        only_nocat = self.client.get(
            '/competitions/%s?cat=0' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Без Категории', only_nocat)
        self.assertNotIn('Без Старта', only_nocat)
        self.assertNotIn('В Старте', only_nocat)

        noheat_page = self.client.get(
            '/competitions/%s?noheat=1' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Без Категории', noheat_page)
        self.assertIn('Без Старта', noheat_page)
        self.assertNotIn('В Старте', noheat_page)

    def test_counter_hidden_when_everyone_is_placed(self):
        self.login_admin()
        cat = self.add_category('Категория А', 1)
        pid = self.add_participant(1, 'В Старте', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [pid])
        html = self.client.get('/races').get_data(as_text=True)
        self.assertNotIn('В стартах не видно:', html)


class SplitHeatTest(ChronoTestCase):
    def _group(self, riders=4):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Группа', 1, 1)
        pids = [self.add_participant(i + 1, 'Участник %d' % (i + 1), cat)
                for i in range(riders)]
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, pids)
        with self.conn:
            self.conn.execute(
                'INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?)',
                (hid, cat))
        return hid, cat, pids

    def _active_members(self, hid):
        return {r['participant_id'] for r in self.conn.execute(
            "SELECT participant_id FROM heat_participants "
            "WHERE heat_id = ? AND status = 'active'", (hid,)).fetchall()}

    def _heat_categories(self, hid):
        return {r['category_id'] for r in self.conn.execute(
            'SELECT category_id FROM heat_categories WHERE heat_id = ?', (hid,)).fetchall()}

    def _heats(self):
        return self.conn.execute(
            'SELECT * FROM heats ORDER BY heat_number').fetchall()

    def test_split_creates_second_heat_without_overlap(self):
        hid, cat, pids = self._group(4)
        resp = self.client.post('/races/split_heat', data={
            'heat_id': hid,
            'participant_ids': pids[2:],
            'name': 'Второй заезд',
        })
        self.assertEqual(resp.status_code, 302)

        heats = self._heats()
        self.assertEqual(len(heats), 2)
        new = heats[1]
        self.assertEqual(new['heat_number'], 2)
        self.assertEqual(new['name'], 'Второй заезд')
        self.assertEqual(new['status'], 'pending')
        self.assertEqual(new['format'], 'mass')

        # перенос, а не копирование: каждый участник активен ровно в одном старте
        self.assertEqual(self._active_members(hid), set(pids[:2]))
        self.assertEqual(self._active_members(new['id']), set(pids[2:]))
        for pid in pids:
            rows = self.conn.execute(
                "SELECT heat_id FROM heat_participants "
                "WHERE participant_id = ? AND status = 'active'", (pid,)).fetchall()
            self.assertEqual(len(rows), 1, 'участник %s в нескольких стартах' % pid)

        # категория теперь у обоих стартов — это и есть «несколько стартов на категорию»
        self.assertIn(cat, self._heat_categories(hid))
        self.assertIn(cat, self._heat_categories(new['id']))

        # новый старт запускается отдельно и берёт только своих
        started = chrono._start_heat(self.conn, self.heat(new['id']))
        self.assertEqual(started, 2)
        self.assertEqual(self.heat(new['id'])['status'], 'running')
        self.assertEqual(self.heat(hid)['status'], 'pending')
        for pid in pids[2:]:
            self.assertEqual(self.race_row(pid)['status'], 'running')
        for pid in pids[:2]:
            self.assertIsNone(self.race_row(pid))

    def test_split_rejects_participant_active_in_another_heat(self):
        hid, cat, pids = self._group(4)
        # защита от двойного участия: p4 уже активен в другом старте
        other = self.add_heat(2, 'mass')
        self.add_to_heat(other, [pids[3]])

        resp = self.client.post('/races/split_heat', data={
            'heat_id': hid,
            'participant_ids': [pids[2], pids[3]],
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('уже активен в старте', resp.get_data(as_text=True))
        self.assertEqual(len(self._heats()), 2)          # новый старт не создан
        self.assertEqual(self._active_members(hid), set(pids))

    def test_split_rejects_running_heat(self):
        hid, cat, pids = self._group(4)
        self.assertIsNotNone(chrono._start_heat(self.conn, self.heat(hid)))
        resp = self.client.post('/races/split_heat', data={
            'heat_id': hid,
            'participant_ids': [pids[0]],
        }, follow_redirects=True)
        self.assertIn('только старт, который ещё не запущен',
                      resp.get_data(as_text=True))
        self.assertEqual(len(self._heats()), 1)

    def test_split_rejects_full_selection(self):
        hid, cat, pids = self._group(3)
        resp = self.client.post('/races/split_heat', data={
            'heat_id': hid,
            'participant_ids': pids,
        }, follow_redirects=True)
        self.assertIn('Оставьте хотя бы одного участника',
                      resp.get_data(as_text=True))
        self.assertEqual(len(self._heats()), 1)
        self.assertEqual(self._active_members(hid), set(pids))

    def test_split_also_available_after_first_split(self):
        """После разделения у категории два старта; каждый можно делить дальше."""
        hid, cat, pids = self._group(4)
        self.client.post('/races/split_heat', data={
            'heat_id': hid,
            'participant_ids': [pids[2], pids[3]],
        })
        new = self._heats()[1]
        resp = self.client.post('/races/split_heat', data={
            'heat_id': new['id'],
            'participant_ids': [pids[3]],
        }, follow_redirects=True)
        self.assertIn('разделён', resp.get_data(as_text=True))
        heats = self._heats()
        self.assertEqual(len(heats), 3)
        self.assertEqual(self._active_members(hid), set(pids[:2]))
        self.assertEqual(self._active_members(new['id']), {pids[2]})
        self.assertEqual(self._active_members(heats[2]['id']), {pids[3]})

    def test_create_heat_and_start_still_work(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Новая группа', 2, 1)
        pids = [self.add_participant(i + 1, 'Новый %d' % (i + 1), cat)
                for i in range(2)]

        resp = self.client.post('/races/create_heat', data={
            'competition_id': self.comp['id'],
            'participant_ids': pids,
            'min_lap_time': '5',
            'start_now': '0',
        })
        self.assertEqual(resp.status_code, 302)
        heat = self.conn.execute(
            'SELECT * FROM heats ORDER BY id DESC LIMIT 1').fetchone()
        self.assertEqual(heat['status'], 'pending')
        self.assertIn(cat, self._heat_categories(heat['id']))
        self.assertEqual(self._active_members(heat['id']), set(pids))

        resp = self.client.post('/heats/%s/start' % heat['id'])
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.heat(heat['id'])['status'], 'running')
        for pid in pids:
            self.assertEqual(self.race_row(pid)['status'], 'running')
