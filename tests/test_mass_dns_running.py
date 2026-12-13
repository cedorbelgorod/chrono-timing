# -*- coding: utf-8 -*-
"""A7: DNS во время идущего группового старта и при завершении.

Воспроизводящие тесты бага «неявившийся получает DNF вместо DNS»:
до правки heat_set_dns/heat_undns требовали pending, а диалог завершения
умел только DNF.
"""
from datetime import datetime

from tests.support import ChronoTestCase, chrono
from chrono.timing import _heat_startlist_data


class MassDnsRunningTest(ChronoTestCase):
    def _mass_heat(self, riders=2, laps=2):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', laps, 1)
        pids = [self.add_participant(i + 1, f'Гонщик {i + 1}', cat) for i in range(riders)]
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, pids)
        self.assertIsNotNone(chrono._start_heat(self.conn, self.heat(hid)))
        return hid, pids

    def _hp(self, hid, pid):
        return self.conn.execute(
            'SELECT status FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid, pid)).fetchone()

    def _set_dns(self, hid, pid):
        return self.client.post(f'/heats/{hid}/set_dns', data={'pid': pid},
                                headers={'X-Requested-With': 'fetch'}).get_json()

    def _undns(self, hid, pid):
        return self.client.post(f'/heats/{hid}/undns', data={'pid': pid},
                                headers={'X-Requested-With': 'fetch'}).get_json()

    def _protocol_row(self, hid, pid):
        comp = self.conn.execute('SELECT * FROM competitions WHERE id = ?',
                                 (self.comp['id'],)).fetchone()
        data = _heat_startlist_data(self.conn, self.heat(hid), comp)
        return next(r for r in data['rows'] if r['participant_id'] == pid)

    # ---------- DNS во время идущего группового старта ----------
    def test_dns_running_mass_no_marks(self):
        hid, pids = self._mass_heat()
        pid = pids[1]
        before = self.race_row(pid)
        data = self._set_dns(hid, pid)
        self.assertTrue(data['ok'], data)
        self.assertIn('DNS', data['message'])

        race = self.race_row(pid)
        self.assertEqual(race['status'], 'dns')
        self.assertIsNone(race['finish_time'])
        # время старта сохраняется для аудита
        self.assertEqual(race['start_time'], before['start_time'])
        self.assertEqual(self._hp(hid, pid)['status'], 'dns')
        # второй участник ещё едет — старт не закрыт
        self.assertEqual(self.heat(hid)['status'], 'running')

        # в стартовом протоколе именно DNS, а не DNF
        self.assertEqual(self._protocol_row(hid, pid)['status'], 'dns')

        log = self.conn.execute(
            "SELECT detail FROM timing_log WHERE action = 'dns' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn('старт уже шёл', log['detail'])

    def test_dns_refused_when_participant_has_manual_lap(self):
        hid, pids = self._mass_heat()
        pid = pids[1]
        self.assertTrue(self.lap(2)['ok'])
        data = self._set_dns(hid, pid)
        self.assertFalse(data['ok'])
        self.assertIn('DNF', data['message'])
        self.assertEqual(self.race_row(pid)['status'], 'running')
        self.assertEqual(self._hp(hid, pid)['status'], 'active')

    def test_dns_refused_when_participant_has_auto_lap(self):
        hid, pids = self._mass_heat()
        pid = pids[1]
        race = self.race_row(pid)
        now = datetime.now().isoformat(timespec='seconds')
        with self.conn:
            self.conn.execute(
                'INSERT INTO auto_laps (race_id, lap_number, scan_time, rfid_tag) '
                'VALUES (?, 1, ?, ?)', (race['id'], now, 'TAG-1'))
        data = self._set_dns(hid, pid)
        self.assertFalse(data['ok'])
        self.assertIn('DNF', data['message'])
        self.assertEqual(self.race_row(pid)['status'], 'running')

    def test_dns_refused_when_participant_has_checkpoint_split(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 2, 1)
        pids = [self.add_participant(1, 'Гонщик 1', cat),
                self.add_participant(2, 'Гонщик 2', cat)]
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, pids)
        # отсечки нельзя менять во время старта — создаём до запуска
        self.client.post('/checkpoints/save', data={
            'name': 'Мост', 'sort_order': '10', 'relative_pct': '50', 'active': '1'})
        cp = self.conn.execute('SELECT id FROM checkpoints ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNotNone(cp)
        self.assertIsNotNone(chrono._start_heat(self.conn, self.heat(hid)))

        pid = pids[1]
        race = self.race_row(pid)
        now = datetime.now().isoformat(timespec='seconds')
        with self.conn:
            self.conn.execute(
                'INSERT INTO race_splits (race_id, checkpoint_id, lap_number, time, source, created_at) '
                "VALUES (?, ?, 1, ?, 'manual', ?)", (race['id'], cp['id'], now, now))
        data = self._set_dns(hid, pid)
        self.assertFalse(data['ok'])
        self.assertIn('DNF', data['message'])
        self.assertEqual(self.race_row(pid)['status'], 'running')

    def test_undns_returns_to_running_with_same_start_time(self):
        hid, pids = self._mass_heat()
        pid = pids[1]
        before = self.race_row(pid)
        self.assertTrue(self._set_dns(hid, pid)['ok'])
        data = self._undns(hid, pid)
        self.assertTrue(data['ok'], data)

        self.assertEqual(self._hp(hid, pid)['status'], 'active')
        race = self.race_row(pid)
        self.assertEqual(race['status'], 'running')
        self.assertEqual(race['start_time'], before['start_time'])
        self.assertEqual(self.heat(hid)['status'], 'running')
        log = self.conn.execute(
            "SELECT detail FROM timing_log WHERE action = 'undns' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn('идущий старт', log['detail'])

    def test_dns_last_active_finishes_heat(self):
        hid, pids = self._mass_heat(riders=1)
        self.assertEqual(self.heat(hid)['status'], 'running')
        data = self._set_dns(hid, pids[0])
        self.assertTrue(data['ok'], data)
        self.assertEqual(self.race_row(pids[0])['status'], 'dns')
        self.assertEqual(self.heat(hid)['status'], 'finished')

    # ---------- завершение старта ----------
    def test_force_finish_with_dns_ids(self):
        hid, pids = self._mass_heat()
        race_dns = self.race_row(pids[1])
        race_dnf = self.race_row(pids[0])
        resp = self.client.post(f'/heats/{hid}/force_finish', data={
            'dnf_race_ids': str(race_dnf['id']),
            'dns_race_ids': str(race_dns['id'])})
        self.assertIn(resp.status_code, (200, 302))
        self.assertEqual(self.race_row(pids[1])['status'], 'dns')
        self.assertEqual(self.race_row(pids[0])['status'], 'dnf')
        self.assertEqual(self._hp(hid, pids[1])['status'], 'dns')
        self.assertEqual(self.heat(hid)['status'], 'finished')

    def test_force_finish_dns_with_marks_becomes_dnf(self):
        hid, pids = self._mass_heat()
        pid = pids[1]
        self.assertTrue(self.lap(2)['ok'])
        race = self.race_row(pid)
        self.client.post(f'/heats/{hid}/force_finish', data={
            'dns_race_ids': str(race['id'])})
        # с отметками DNS неверен: участнику записан DNF
        self.assertEqual(self.race_row(pid)['status'], 'dnf')

    def test_heat_mark_dnf_accepts_dns_race_ids(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        pid = self.add_participant(1, 'Неявка', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [pid])
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'finished' WHERE id = ?", (hid,))
            cur = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status) VALUES (?, ?, ?, 1, 1, ?, 'dnf')",
                (pid, self.comp['id'], hid, datetime.now().isoformat(timespec='seconds')))
        rid = cur.lastrowid
        resp = self.client.post(f'/heats/{hid}/mark_dnf', data={'dns_race_ids': str(rid)})
        self.assertIn(resp.status_code, (200, 302))
        race = self.race_row(pid)
        self.assertEqual(race['status'], 'dns')
        self.assertIsNone(race['finish_time'])
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM laps WHERE race_id = ?', (rid,)).fetchone()[0], 0)

    # ---------- разметка ----------
    def test_buttons_shown_for_running_mass(self):
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('class="so-dns"', html)
        # после отметки круга DNS не предлагаем — это DNF
        self.assertTrue(self.lap(2)['ok'])
        html = self.client.get('/races').get_data(as_text=True)
        self.assertEqual(html.count('class="so-dns"'), 1)
        # ошибочный DNS возвращается
        self.assertTrue(self._set_dns(hid, pids[0])['ok'])
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('class="so-undns"', html)

    def test_finish_dialog_offers_dns(self):
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('dns_race_ids', html)
        self.assertIn('DNS (не стартовал)', html)
        self.assertIn('finish-status', html)
        # dashboard использует тот же data-finish-check — не сломан
        dash = self.client.get('/dashboard')
        self.assertEqual(dash.status_code, 200)
        self.assertIn('data-finish-check', dash.get_data(as_text=True))

    def test_running_mass_live_table_is_collapsed(self):
        """Одна таблица порядка на виду, живая таблица гонки — в details.so-more."""
        hid, pids = self._mass_heat()
        html = self.client.get('/races').get_data(as_text=True)
        # ровно одна таблица порядка старта: вторую «простыню» не рендерим
        self.assertEqual(html.count('class="so-table"'), 1)
        opened = html.find('data-detail-key="so-more"')
        self.assertGreater(opened, -1)
        race_table = html.find('Прошло')  # заголовок живой таблицы гонки
        self.assertGreater(race_table, opened)
        closed = html.find('</details>', opened)
        self.assertGreater(closed, race_table)
        self.assertIn('Подробности: время на дистанции', html)

    def test_log_label_for_dns_during_start(self):
        hid, pids = self._mass_heat()
        self.assertTrue(self._set_dns(hid, pids[1])['ok'])
        html = self.client.get('/logs').get_data(as_text=True)
        self.assertIn('DNS (во время старта)', html)
        # специфика продублирована в колонке подробностей
        self.assertIn('старт уже шёл', html)

    # ---------- регресс ITT ----------
    def test_itt_running_still_forbidden(self):
        self.login_admin()
        self.set_format('itt')
        cat = self.add_category('Разделка', 1, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        hid = self.add_heat(1, 'itt')
        self.add_to_heat(hid, [p1, p2])
        self.assertIsNotNone(chrono._start_heat(self.conn, self.heat(hid)))

        data = self._set_dns(hid, p1)
        self.assertFalse(data['ok'])
        self.assertIn('запущен', data['message'])

        with self.conn:
            self.conn.execute(
                "UPDATE heat_participants SET status = 'dns' "
                'WHERE heat_id = ? AND participant_id = ?', (hid, p2))
        data = self._undns(hid, p2)
        self.assertFalse(data['ok'])
        self.assertIn('запущен', data['message'])
        self.assertEqual(self._hp(hid, p2)['status'], 'dns')

    def test_pending_dns_behavior_unchanged(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2])
        self.assertTrue(self._set_dns(hid, p2)['ok'])
        self.assertEqual(self._hp(hid, p2)['status'], 'dns')
        # до старта DNS-заезд не создаётся
        self.assertIsNone(self.race_row(p2))
        self.assertTrue(self._undns(hid, p2)['ok'])
        self.assertEqual(self._hp(hid, p2)['status'], 'active')
