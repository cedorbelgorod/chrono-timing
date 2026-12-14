# -*- coding: utf-8 -*-
"""Регресс: правка кругов категории ПОСЛЕ финиша пересчитывает завершённый старт.

Баг продакшена (3 этап, Юноши 17-18): категорию перевели на 1 круг после
принудительного финиша при planned=3 — финишировавшие с 1 кругом остались
«lapped/DNF», места и протокол сломались. Теперь завершённые старты
пересчитываются (_refinalize_finished_category_laps).
"""
from tests.support import ChronoTestCase
from chrono.timing import _force_finish_heat
from chrono.views.catalog import _apply_category_laps


class LapsRefinalizeTest(ChronoTestCase):
    def _setup_finished(self):
        self.login_admin()
        cat = self.add_category('Юноши', 3, 1)
        p1 = self.add_participant(1, 'Первый', cat)
        p2 = self.add_participant(2, 'Второй', cat)
        p3 = self.add_participant(3, 'Третий', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2, p3])
        with self.conn:
            self.conn.execute('INSERT INTO heat_categories (heat_id, category_id) VALUES (?,?)', (hid, cat))
            self.conn.execute("UPDATE heats SET status='running', started_at='2026-12-12T11:00:00' WHERE id=?", (hid,))
            for pid in (p1, p2, p3):
                self.conn.execute(
                    "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) "
                    "VALUES (?,?,?,3,3,'2026-12-12T11:00:00','running')", (pid, self.comp['id'], hid))
            for pid, t in ((p1, '2026-12-12T11:30:00'), (p2, '2026-12-12T11:29:00')):
                rid = self.conn.execute('SELECT id FROM races WHERE participant_id=?', (pid,)).fetchone()['id']
                self.conn.execute('INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?,1,?)', (rid, t))
        _force_finish_heat(self.conn, hid)
        # Воспроизводим продакшен-рассинхрон: категория=3, заезды завершённого
        # старта остались planned=3, финишировавшие с 1 кругом = lapped, без finish.
        with self.conn:
            for pid in (p1, p2):
                self.conn.execute(
                    "UPDATE races SET laps_total=3, planned_laps=3, laps_behind=2, status='lapped', finish_time=NULL "
                    'WHERE participant_id=? AND heat_id=?', (pid, hid))
            self.conn.execute(
                "UPDATE races SET laps_total=3, planned_laps=3, laps_behind=0, status='dnf', finish_time=NULL "
                'WHERE participant_id=? AND heat_id=?', (p3, hid))
        return cat, hid, p1, p2, p3

    def test_lapped_become_ok_when_laps_reduced(self):
        cat, hid, p1, p2, p3 = self._setup_finished()
        # после финиша при planned=3 трое: двое lapped (1 круг), один dnf (0)
        st = {r['participant_id']: r['status'] for r in self.conn.execute('SELECT participant_id,status FROM races WHERE heat_id=?', (hid,))}
        self.assertEqual(st[p1], 'lapped'); self.assertEqual(st[p2], 'lapped'); self.assertEqual(st[p3], 'dnf')
        with self.conn:
            _apply_category_laps(self.conn, self.comp['id'], cat, 1)
        rows = {r['participant_id']: r for r in self.conn.execute('SELECT * FROM races WHERE heat_id=?', (hid,))}
        self.assertEqual(rows[p1]['status'], 'ok')
        self.assertEqual(rows[p2]['status'], 'ok')
        self.assertEqual(rows[p1]['finish_time'], '2026-12-12T11:30:00')
        self.assertEqual(rows[p2]['finish_time'], '2026-12-12T11:29:00')
        self.assertEqual(rows[p1]['laps_total'], 1)
        self.assertEqual(rows[p1]['laps_behind'], 0)
        self.assertEqual(rows[p3]['status'], 'dnf')  # явный DNF сохранён

    def test_dnf_preserved_and_lapped_when_laps_increased(self):
        cat, hid, p1, p2, p3 = self._setup_finished()
        with self.conn:
            _apply_category_laps(self.conn, self.comp['id'], cat, 1)   # -> ok
            _apply_category_laps(self.conn, self.comp['id'], cat, 3)   # обратно -> lapped
        rows = {r['participant_id']: r for r in self.conn.execute('SELECT * FROM races WHERE heat_id=?', (hid,))}
        self.assertEqual(rows[p1]['status'], 'lapped')
        self.assertEqual(rows[p1]['laps_behind'], 2)
        self.assertEqual(rows[p3]['status'], 'dnf')
