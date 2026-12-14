# -*- coding: utf-8 -*-
"""Ф2 триатлона: жизненный цикл этапов, транзит, старты этапов, DNF/DNS, single."""
from tests.support import ChronoTestCase

from chrono.manual_helpers import _get_manual_data
from chrono.timing import prepare_race


class TriathlonTimingTest(ChronoTestCase):
    def setUp(self):
        super().setUp()
        self.login_admin()

    # ---------- помощники ----------
    def _make_heat(self, stages, fmt='mass', transit='record', auto=0,
                   cat_name='Общая', cat_laps=9, heat_number=1,
                   participants=((1, 'Первый Участник'), (2, 'Второй Участник'))):
        cat = self.add_category(cat_name, cat_laps, 1)
        pids = []
        for number, name in participants:
            pids.append(self.add_participant(number, name, cat))
        hid = self.add_heat(heat_number, fmt)
        with self.conn:
            self.conn.execute(
                "UPDATE heats SET kind = 'triathlon', transit_mode = ?, auto_next_start = ? "
                'WHERE id = ?', (transit, auto, hid))
            for ort, sport, laps, transit_after, start_mode in stages:
                self.conn.execute(
                    'INSERT INTO heat_stages (heat_id, ord, sport, laps_default, '
                    'transit_after, start_mode) VALUES (?, ?, ?, ?, ?, ?)',
                    (hid, ort, sport, laps, transit_after, start_mode))
        self.add_to_heat(hid, pids)
        return hid, cat, pids

    def _stage_ids(self, hid):
        return [r['id'] for r in self.conn.execute(
            'SELECT id FROM heat_stages WHERE heat_id = ? ORDER BY ord', (hid,)).fetchall()]

    def _race_stages(self, rid):
        return self.conn.execute(
            'SELECT rs.*, hs.ord FROM race_stages rs '
            'JOIN heat_stages hs ON hs.id = rs.heat_stage_id '
            'WHERE rs.race_id = ? ORDER BY hs.ord', (rid,)).fetchall()

    def _start_heat(self, hid):
        resp = self.client.post('/heats/%s/start' % hid)
        self.assertEqual(resp.status_code, 302)

    def _finish(self, rid):
        return self.client.post('/manual/race/%s/stage/finish' % rid).get_json()

    def _transit_out(self, rid):
        return self.client.post('/manual/race/%s/transit_out' % rid).get_json()

    def _stage_start(self, rid):
        return self.client.post('/manual/race/%s/stage_start' % rid).get_json()

    # ---------- старт ----------
    def test_mass_start_creates_race_stages(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 3, 1, 'individual'), (2, 'bike', 2, 1, 'individual')],
            fmt='mass', transit='skip')
        self._start_heat(hid)
        races = self.conn.execute(
            'SELECT * FROM races WHERE heat_id = ? ORDER BY id', (hid,)).fetchall()
        self.assertEqual(len(races), 2)
        for race in races:
            rows = self._race_stages(race['id'])
            self.assertEqual([r['ord'] for r in rows], [1, 2])
            self.assertEqual(rows[0]['status'], 'running')
            self.assertEqual(rows[0]['start_time'], race['start_time'])
            self.assertEqual(rows[1]['status'], 'pending')
            self.assertIsNone(rows[1]['start_time'])
            self.assertIsNone(rows[1]['finish_time'])

    def test_itt_board_start_creates_stage_and_dns_stages(self):
        self.set_format('itt')
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 1, 'individual'), (2, 'bike', 1, 1, 'individual')],
            fmt='itt', transit='skip')
        self.board('begin')
        self.assertEqual(self.heat(hid)['status'], 'running')
        self.assertIsNone(self.race_row(pids[0]))
        state = self.board_state()
        self.assertTrue(state['triathlon'])
        self.assertEqual([s['ord'] for s in state['stages']], [1, 2])
        self.assertEqual(state['stages'][1]['start_mode'], 'individual')
        html = self.client.get('/manual?mode=start').get_data(as_text=True)
        self.assertIn('id="tri-panel"', html)

        self.board('start')
        race1 = self.race_row(pids[0])
        self.assertIsNotNone(race1)
        rows = self._race_stages(race1['id'])
        self.assertEqual((rows[0]['status'], rows[1]['status']), ('running', 'pending'))
        self.assertEqual(rows[0]['start_time'], race1['start_time'])

        # DNS участника на табло: заезд dns, этапы тоже dns
        self.board('skip')
        race2 = self.race_row(pids[1])
        self.assertEqual(race2['status'], 'dns')
        rows2 = self._race_stages(race2['id'])
        self.assertEqual([r['status'] for r in rows2], ['dns', 'dns'])

    # ---------- круги ----------
    def test_laps_write_stage_id_and_count_by_stage(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 2, 1, 'individual'), (2, 'bike', 1, 0, 'individual')],
            fmt='mass', transit='skip')
        self._start_heat(hid)
        race = self.race_row(pids[0])
        hs1, hs2 = self._stage_ids(hid)

        res = self.lap(1)
        self.assertTrue(res['ok'], res)
        self.assertFalse(res['is_finish'])
        row = self.conn.execute(
            'SELECT stage_id, lap_number FROM laps WHERE race_id = ? ORDER BY lap_number',
            (race['id'],)).fetchone()
        self.assertEqual(row['stage_id'], hs1)
        self.assertEqual(row['lap_number'], 1)

        res = self.lap(1)
        self.assertTrue(res['ok'], res)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM laps WHERE race_id = ? AND stage_id = ?',
            (race['id'], hs1)).fetchone()[0], 2)
        # третий круг этапа не принимается: этап завершает судья кнопкой
        res = self.lap(1)
        self.assertFalse(res['ok'])
        self.assertIn('круги этапа', res['message'])

        comp, active = _get_manual_data(self.conn, self.comp['id'])
        prepared = next(r for r in active if r['id'] == race['id'])
        self.assertTrue(prepared['is_triathlon'])
        self.assertEqual(prepared['stage_count'], 2)
        self.assertEqual(prepared['current_stage']['ord'], 1)
        self.assertEqual(prepared['stage_laps_done'], 2)
        self.assertEqual(prepared['stage_laps_total'], 2)
        self.assertEqual(prepared['stages'][1]['laps_done'], 0)
        self.assertEqual(prepared['stages'][0]['laps_total'], 2)
        self.assertEqual(prepared['stages'][1]['laps_total'], 1)

    # ---------- транзит record ----------
    def test_finish_stage_and_record_transit(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 1, 'individual'), (2, 'bike', 1, 0, 'individual')],
            fmt='mass', transit='record', auto=0)
        self._start_heat(hid)
        race = self.race_row(pids[0])
        rid = race['id']

        # выйти из транзита без входа нельзя
        res = self._transit_out(rid)
        self.assertFalse(res['ok'])
        self.assertIn('вход', res['message'].lower())

        res = self._finish(rid)
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['transit_in'])
        self.assertFalse(res['race_finished'])
        rows = self._race_stages(rid)
        self.assertEqual(rows[0]['status'], 'finished')
        self.assertIsNotNone(rows[0]['finish_time'])
        self.assertEqual(rows[0]['transit_in_time'], rows[0]['finish_time'])
        self.assertIsNone(rows[0]['transit_out_time'])
        self.assertEqual(rows[1]['status'], 'pending')
        self.assertEqual(self.conn.execute(
            'SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'],
            'running')

        # «Завершить этап» повторно, пока этап не запущен, нельзя
        res = self._finish(rid)
        self.assertFalse(res['ok'])
        self.assertIn('Нет запущенного этапа', res['message'])

        # данные для Ф3: этапы с временами/транзитами
        row = self.conn.execute(
            'SELECT r.*, p.category_id, h.kind, h.transit_mode, h.auto_next_start, '
            '       h.min_lap_time FROM races r '
            'JOIN participants p ON p.id = r.participant_id '
            'JOIN heats h ON h.id = r.heat_id WHERE r.id = ?', (rid,)).fetchone()
        prepared = prepare_race(row, self.conn)
        self.assertTrue(prepared['is_triathlon'])
        self.assertTrue(prepared['in_transit'])
        self.assertEqual(prepared['current_stage']['ord'], 2)
        self.assertEqual(prepared['stages'][0]['status'], 'finished')
        self.assertIsNotNone(prepared['stages'][0]['elapsed_seconds'])
        self.assertEqual(prepared['stages'][0]['finish_time'],
                         prepared['stages'][0]['transit_in_time'])

        res = self._transit_out(rid)
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['started_next'])
        rows = self._race_stages(rid)
        self.assertIsNotNone(rows[0]['transit_out_time'])
        self.assertEqual(rows[1]['status'], 'running')
        self.assertEqual(rows[1]['start_time'], rows[0]['transit_out_time'])
        self.assertFalse(self._race_stages(rid)[1]['transit_out_time'])

        # повторный выход из транзита невозможен
        res = self._transit_out(rid)
        self.assertFalse(res['ok'])

        # финиш последнего этапа → заезд ok
        res = self._finish(rid)
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['race_finished'])
        race2 = self.conn.execute(
            'SELECT status, finish_time FROM races WHERE id = ?', (rid,)).fetchone()
        self.assertEqual(race2['status'], 'ok')
        self.assertIsNotNone(race2['finish_time'])
        rows = self._race_stages(rid)
        self.assertEqual([r['status'] for r in rows], ['finished', 'finished'])

    # ---------- транзит skip ----------
    def test_skip_auto_next_start_off_waits_for_stage_start(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 1, 'individual'), (2, 'bike', 1, 0, 'individual')],
            fmt='mass', transit='skip', auto=0)
        self._start_heat(hid)
        race = self.race_row(pids[0])
        rid = race['id']
        res = self._finish(rid)
        self.assertTrue(res['ok'], res)
        rows = self._race_stages(rid)
        self.assertEqual(rows[0]['status'], 'finished')
        self.assertIsNone(rows[0]['transit_in_time'])
        self.assertEqual(rows[1]['status'], 'pending')
        self.assertFalse(res['started_next'])

        res = self._stage_start(rid)
        self.assertTrue(res['ok'], res)
        rows = self._race_stages(rid)
        self.assertEqual(rows[1]['status'], 'running')
        self.assertIsNotNone(rows[1]['start_time'])
        # повторный старт уже идущего этапа запрещён
        res = self._stage_start(rid)
        self.assertFalse(res['ok'])

    def test_skip_auto_next_start_on_starts_next_immediately(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 1, 'individual'), (2, 'bike', 1, 0, 'individual')],
            fmt='mass', transit='skip', auto=1)
        self._start_heat(hid)
        race = self.race_row(pids[0])
        rid = race['id']
        res = self._finish(rid)
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['started_next'])
        rows = self._race_stages(rid)
        self.assertEqual(rows[1]['status'], 'running')
        self.assertEqual(rows[1]['start_time'], rows[0]['finish_time'])

    # ---------- массовый старт этапа 2+ запрещён ----------
    def test_mass_stage_start_forbidden_for_stage_two_and_later(self):
        # Даже legacy-этап 2 с start_mode='mass' не запускается общим стартом:
        # этапы 2+ всегда индивидуальные.
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 1, 'individual'), (2, 'bike', 1, 0, 'mass')],
            fmt='mass', transit='skip', auto=0)
        self._start_heat(hid)
        races = self.conn.execute(
            'SELECT * FROM races WHERE heat_id = ? ORDER BY id', (hid,)).fetchall()
        for race in races:
            res = self._finish(race['id'])
            self.assertTrue(res['ok'], res)
        hs1, hs2 = self._stage_ids(hid)
        self.assertTrue(all(r['status'] == 'pending' for race in races
                            for r in self._race_stages(race['id']) if r['ord'] == 2))

        # не массовый этап общим стартом не запускается
        res = self.client.post('/manual/stage/mass_start', data={
            'competition_id': str(self.comp['id']), 'heat_id': str(hid),
            'stage_id': str(hs1)}).get_json()
        self.assertFalse(res['ok'])

        # mass для этапа 2+ запрещён
        res = self.client.post('/manual/stage/mass_start', data={
            'competition_id': str(self.comp['id']), 'heat_id': str(hid),
            'stage_id': str(hs2)}).get_json()
        self.assertFalse(res['ok'])
        self.assertIn('запрещён', res['message'].lower())

        # legacy-этап 2 с mass ведёт себя как индивидуальный: при auto=1
        # стартует по финишу предыдущего этапа
        hid2, cat2, pids2 = self._make_heat(
            stages=[(1, 'run', 1, 0, 'individual'), (2, 'bike', 1, 0, 'mass')],
            fmt='mass', transit='skip', auto=1, heat_number=2,
            cat_name='Общая 2',
            participants=((3, 'Третий Участник'), (4, 'Четвёртый Участник')))
        self._start_heat(hid2)
        race = self.race_row(pids2[0])
        res = self._finish(race['id'])
        self.assertTrue(res['ok'], res)
        self.assertTrue(res['started_next'])
        rows = self._race_stages(race['id'])
        self.assertEqual(rows[1]['status'], 'running')

    # ---------- DNF ----------
    def test_stage_dnf_marks_overall_dnf_and_keeps_finished(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 1, 0, 'individual'), (2, 'bike', 1, 0, 'individual'),
                    (3, 'run', 1, 0, 'individual')],
            fmt='mass', transit='skip', auto=1)
        self._start_heat(hid)
        race = self.race_row(pids[0])
        rid = race['id']
        res = self._finish(rid)
        self.assertTrue(res['ok'], res)
        rows = self._race_stages(rid)
        self.assertEqual(rows[1]['status'], 'running')

        res = self.client.post('/manual/race/%s/dnf' % rid).get_json()
        self.assertTrue(res['ok'], res)
        self.assertEqual(self.conn.execute(
            'SELECT status FROM races WHERE id = ?', (rid,)).fetchone()['status'], 'dnf')
        rows = self._race_stages(rid)
        self.assertEqual([r['status'] for r in rows], ['finished', 'dnf', 'pending'])

    # ---------- UI ----------
    def test_manual_ui_shows_stage_and_transit_panel(self):
        hid, cat, pids = self._make_heat(
            stages=[(1, 'run', 2, 1, 'individual'), (2, 'bike', 1, 0, 'individual')],
            fmt='mass', transit='record', auto=0)
        self._start_heat(hid)
        race = self.race_row(pids[0])
        html = self.client.get('/manual/active?cid=%s' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Этап 1/2', html)
        self.assertIn('Круги: 0 / 2', html)
        self.assertIn('Завершить этап 1', html)
        self.assertIn('data-stage-id="%s"' % self._stage_ids(hid)[0], html)

        self._finish(race['id'])
        html = self.client.get('/manual/active?cid=%s' % self.comp['id']).get_data(as_text=True)
        self.assertIn('Вышел из транзита', html)
        self.assertIn('Вход ', html)

    # ---------- single без изменений ----------
    def test_single_heat_unchanged(self):
        cat = self.add_category('Обычная', 2, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1])
        self._start_heat(hid)
        race = self.race_row(p1)
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_stages rs JOIN races r ON r.id = rs.race_id '
            'WHERE r.heat_id = ?', (hid,)).fetchone()[0], 0)

        self.assertTrue(self.lap(1)['ok'])
        lap = self.conn.execute(
            'SELECT stage_id FROM laps WHERE race_id = ?', (race['id'],)).fetchone()
        self.assertIsNone(lap['stage_id'])
        res = self.lap(1)
        self.assertTrue(res['ok'])
        self.assertTrue(res['is_finish'])
        self.assertEqual(self.conn.execute(
            'SELECT status FROM races WHERE id = ?', (race['id'],)).fetchone()['status'], 'ok')
        self.assertEqual(self.conn.execute(
            'SELECT COUNT(*) FROM race_stages WHERE race_id = ?',
            (race['id'],)).fetchone()[0], 0)

        row = self.conn.execute(
            'SELECT r.*, p.category_id, h.kind, h.transit_mode, h.auto_next_start, '
            '       h.min_lap_time FROM races r '
            'JOIN participants p ON p.id = r.participant_id '
            'JOIN heats h ON h.id = r.heat_id WHERE r.id = ?', (race['id'],)).fetchone()
        prepared = prepare_race(row, self.conn)
        self.assertFalse(prepared.get('is_triathlon'))
        self.assertNotIn('stages', prepared)

        res = self.client.post('/manual/race/%s/stage/finish' % race['id']).get_json()
        self.assertFalse(res['ok'])
