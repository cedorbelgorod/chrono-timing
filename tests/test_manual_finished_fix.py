# -*- coding: utf-8 -*-
"""Хронометраж: ввод номера уже финишировавшего показывает отмену финиша."""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class ManualFinishedFixTest(ChronoTestCase):
    def _setup(self):
        self.login_admin()
        cid = self.comp['id']
        cat = self.add_category('Категория', 1, 1)
        pid = self.add_participant(7, 'Финишировавший', cat)
        pid2 = self.add_participant(8, 'Ещё Едет', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid, pid2])
        start = datetime.now() - timedelta(minutes=5)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running', format = 'itt', min_lap_time = 0 WHERE id = ?",
                              (hid,))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status) VALUES (?, ?, ?, 1, 1, ?, 'running')",
                (pid, cid, hid, _iso(start)))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        return cid, rid

    def _finish(self, cid, rid):
        self.client.post('/manual/action', data={'competition_id': cid, 'number': 7, 'json': '1'})
        return rid

    def test_finished_participant_shown_on_manual_page(self):
        cid, rid = self._setup()
        self._finish(cid, rid)
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('class="m-finished-row', html)
        self.assertIn('Отменить финиш', html)
        self.assertIn('data-number="7"', html)
        self.assertIn('id="m-finished-wrap"', html)
        self.assertIn('<button type="button" class="m-finish-undo"', html)

    def test_active_fragment_includes_finished(self):
        cid, rid = self._setup()
        self._finish(cid, rid)
        html = self.client.get('/manual/active?cid=1').get_data(as_text=True)
        self.assertIn('class="m-finished-row', html)
        self.assertIn('data-number="7"', html)
        self.assertIn('Отменить финиш', html)

    def test_finished_heat_not_shown(self):
        cid, rid = self._setup()
        self._finish(cid, rid)
        # старт завершён — карточка отмены не должна показываться
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'finished' WHERE id = (SELECT heat_id FROM races WHERE id = ?)",
                              (rid,))
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertNotIn('class="m-finished-row', html)
        self.assertNotIn('id="m-finished-wrap"', html)

    def test_undo_from_finished_card_returns_to_active(self):
        cid, rid = self._setup()
        self._finish(cid, rid)
        resp = self.client.post(f'/manual/race/{rid}/undo')
        self.assertTrue(resp.get_json()['ok'])
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('data-number="7"', html)          # снова в активных
        self.assertNotIn('class="m-finished-row', html)  # финишных карточек больше нет
        self.assertNotIn('<button type="button" class="m-finish-undo"', html)
