# -*- coding: utf-8 -*-
"""Меню участника в хронометраже: отмена и DNF, возврат со «Стартов»."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class ManualMenuTest(ChronoTestCase):
    def _setup(self, laps_total=2, laps_done=0, status='running', finish=None, heat_status='running',
               min_lap=0):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', laps_total, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(minutes=10)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = ?, format = 'itt', min_lap_time = ? WHERE id = ?",
                              (heat_status, min_lap, hid))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status, finish_time) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, cid, hid, laps_total, laps_total, _iso(start), status, finish))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        with self.conn:
            for n in range(1, laps_done + 1):
                self.conn.execute(
                    'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                    (rid, n, _iso(start + timedelta(minutes=n))))
        return rid, hid

    def _race(self, rid):
        return self.conn.execute('SELECT * FROM races WHERE id = ?', (rid,)).fetchone()

    def _laps(self, rid):
        return [r['lap_number'] for r in self.conn.execute(
            'SELECT lap_number FROM laps WHERE race_id = ? ORDER BY lap_number', (rid,)).fetchall()]

    def test_finish_on_leader_shows_actual_laps(self):
        rid, hid = self._setup(laps_total=2)
        with self.conn:
            self.conn.execute('UPDATE races SET laps_total = 1, planned_laps = 2 WHERE id = ?', (rid,))
            self.conn.execute('UPDATE heats SET finish_on_leader = 1 WHERE id = ?', (hid,))
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('Круги: 0 / 1', html)
        self.assertIn('после лидера', html)
        self.assertIn('ФИНИШ', html)

    def test_manual_page_has_no_undo_button_or_finish_popup(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertNotIn('m-undo-form-inline', html)
        self.assertNotIn('m-undo-btn-inline', html)
        self.assertNotIn('showFinishOverlay', html)
        self.assertNotIn('class="finish-overlay"', html)
        self.assertNotIn('Ctrl+Z', html)

    def test_manual_page_has_offline_banner(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('id="offline-toggle"', html)
        self.assertIn('id="offline-panel"', html)
        self.assertIn('ChronoOfflineNative', html)
        self.assertIn('queueEvent', html)
        self.assertIn('setCompetition', html)
        self.assertIn('offline-clear', html)
        self.assertIn('clearOld', html)
        self.assertIn('saveSnapshot', html)
        self.assertIn('competition_id', html)
        # B5: hidden побеждает локальный display:inline-flex, и пилюля скрыта,
        # пока нативный мост не сообщит очередь/конфликт.
        self.assertIn('[hidden] { display: none !important; }', html)
        self.assertIn('class="m-offline-toggle" hidden', html)
        self.assertIn('if (!nativeBridge) { if (toggle) toggle.hidden = true; return; }', html)

    def test_manual_page_has_mobile_mininav(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('class="m-mininav"', html)
        self.assertIn('← Старт', html)
        self.assertIn('Итоги', html)
        name = self.conn.execute(
            'SELECT name FROM competitions WHERE id = ?', (self.comp['id'],)).fetchone()['name']
        self.assertIn(name, html)
        # B4: единственная вкладка «Ручной» была мёртвой — больше не выводится.
        self.assertNotIn('📱 Ручной', html)
        self.assertNotIn('timing-tabs', html)

    def test_manual_page_mininav_hidden_in_embed(self):
        self._setup()
        html = self.client.get('/manual?embed=1').get_data(as_text=True)
        self.assertNotIn('class="m-mininav"', html)
        self.assertNotIn('← Старт', html)
        self.assertIn('switch=1', html)
        self.assertIn('Сменить', html)

    def test_manual_page_has_visible_undo_and_dnf(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('.m-row-actions { display: flex; flex-direction: row;', html)
        self.assertIn('data-action="undo"', html)
        self.assertIn('data-action="dnf"', html)
        self.assertIn('data-menu-race=', html)  # долгий тап/⋮ остаются ускорением
        # на мобильном действия видимы; на десктопе свёрнуты за ⋮, но открываются
        self.assertIn('.m-active-row.m-actions-open .m-row-actions { display: flex; }', html)

    def test_manual_page_has_placeholder_chip_and_safe_area(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('placeholder="№ или 8,15"', html)
        self.assertIn('#m-number::placeholder', html)
        self.assertIn('.m-point-chip {', html)
        self.assertIn('min-height: 44px', html)
        self.assertIn('env(safe-area-inset-top)', html)
        self.assertIn('env(safe-area-inset-bottom)', html)

    def test_manual_page_has_offline_lap_attrs(self):
        self._setup(min_lap=5)
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('data-min-lap="5', html)
        self.assertIn('data-last-mark=', html)
        self.assertIn('data-rendered-ms=', html)
        self.assertIn('data-eta-next-secs=', html)
        self.assertIn('name="json" value="1"', html)

    def test_manual_page_has_competition_switch_in_app(self):
        self._setup()
        html = self.client.get('/manual?embed=1').get_data(as_text=True)
        self.assertIn('switch=1', html)
        self.assertIn('Сменить', html)

    def test_switch_page_shows_chooser(self):
        self._setup()
        resp = self.client.get('/?embed=1&switch=1')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('/manual/select/', html)

    def test_manual_action_json_rejects_fast_lap(self):
        rid, hid = self._setup(min_lap=100000)
        resp = self.client.post('/manual/action', data={
            'competition_id': self.comp['id'],
            'number': '7',
            'json': '1',
        })
        data = resp.get_json()
        self.assertFalse(data['ok'])
        self.assertIn('слишком быстро', data['message'])

    def test_manual_page_has_row_actions_and_refresh_guard(self):
        self._setup()
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('m-row-menu-btn', html)
        self.assertIn('m-row-actions', html)
        self.assertIn('data-action="undo"', html)
        self.assertIn('data-action="dnf"', html)
        # действия видны сразу; долгий тап/⋮ остаются ускорением,
        # автообновление не перерисовывает открытую строку
        self.assertIn('m-actions-open', html)
        self.assertIn('if (expandedRaceId && !force) return true;', html)

    def test_undo_has_no_time_limit(self):
        rid, hid = self._setup()
        self.client.post('/manual/action', data={
            'competition_id': self.comp['id'], 'number': '7', 'json': '1'})
        with self.client.session_transaction() as sess:
            sess['last_action']['time'] = sess['last_action']['time'] - 120
        resp = self.client.post('/manual/undo', data={'competition_id': self.comp['id']})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(len(self._laps(rid)), 0)

    def test_dnf_from_manual_removes_participant(self):
        rid, hid = self._setup(laps_done=1)
        resp = self.client.post(f'/manual/race/{rid}/dnf')
        data = resp.get_json()
        self.assertTrue(data['ok'])
        race = self._race(rid)
        self.assertEqual(race['status'], 'dnf')
        self.assertIsNone(race['finish_time'])
        html = self.client.get('/manual/active?cid=1').get_data(as_text=True)
        self.assertNotIn('data-number="7"', html)
        log = self.conn.execute(
            "SELECT * FROM timing_log WHERE action = 'dnf' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(log)
        self.assertIn('DNF', log['detail'])

    def test_undo_finish_from_menu(self):
        rid, hid = self._setup(laps_done=2, status='ok', finish='2026-11-28T10:02:00', heat_status='finished')
        resp = self.client.post(f'/manual/race/{rid}/undo')
        self.assertTrue(resp.get_json()['ok'])
        race = self._race(rid)
        self.assertEqual(race['status'], 'running')
        self.assertIsNone(race['finish_time'])
        self.assertEqual(self._laps(rid), [1])
        heat = self.conn.execute('SELECT status FROM heats WHERE id = ?', (hid,)).fetchone()
        self.assertEqual(heat['status'], 'running')

    def test_undo_last_lap_from_menu(self):
        rid, hid = self._setup(laps_done=1)
        resp = self.client.post(f'/manual/race/{rid}/undo')
        self.assertTrue(resp.get_json()['ok'])
        self.assertEqual(self._laps(rid), [])
        self.assertEqual(self._race(rid)['status'], 'running')

    def test_undo_nothing(self):
        rid, hid = self._setup()
        resp = self.client.post(f'/manual/race/{rid}/undo')
        self.assertFalse(resp.get_json()['ok'])

    def test_heat_view_with_dnf_does_not_crash(self):
        from chrono.timing import _build_heat_view
        rid, hid = self._setup(laps_done=1)
        self.client.post(f'/manual/race/{rid}/dnf')
        heat = self.conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        view = _build_heat_view(self.conn, heat)
        races = [r for c in view['categories'] for r in c['races']]
        dnf = next(r for r in races if r['id'] == rid)
        self.assertEqual(dnf['status'], 'dnf')
        self.assertEqual(dnf['gap_kind'], '')

    def test_restore_after_dnf_from_races(self):
        rid, hid = self._setup(laps_done=1)
        self.client.post(f'/manual/race/{rid}/dnf')
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn(f'/races/{rid}/undnf', html)
        self.client.post(f'/races/{rid}/undnf')
        race = self._race(rid)
        self.assertEqual(race['status'], 'running')
        self.assertIsNone(race['finish_time'])
        html = self.client.get('/manual/active?cid=1').get_data(as_text=True)
        self.assertIn('data-number="7"', html)
        log = self.conn.execute(
            "SELECT * FROM timing_log WHERE action = 'undnf' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(log)
