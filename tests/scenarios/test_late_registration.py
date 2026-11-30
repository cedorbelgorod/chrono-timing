# -*- coding: utf-8 -*-
"""T7: поздняя регистрация после создания старта."""
from tests.scenarios.base import ScenarioTest


class LateRegistrationTest(ScenarioTest):
    def test_late_participant_goes_to_next_heat_not_old(self):
        self.login_admin()
        self.set_format('mass')
        cat1 = self.add_category('Ранние', 1, 1)
        cat2 = self.add_category('Поздние', 1, 2)
        p1 = self.add_participant(1, 'Ранний', cat1)
        hid1 = self.add_heat(1, 'mass')
        self.add_to_heat(hid1, [p1])

        late = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'number': '2', 'full_name': 'Поздний', 'gender': 'M',
                  'category_id': str(cat2)})
        self.assertEqual(late.status_code, 302)
        p2 = self.conn.execute(
            'SELECT id FROM participants WHERE competition_id = ? AND number = 2',
            (self.comp['id'],)).fetchone()['id']

        old = self.conn.execute(
            'SELECT COUNT(*) FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid1, p2)).fetchone()[0]
        self.assertEqual(old, 0)

        resp = self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(p2)],
            'name': 'Поздний старт',
            'start_order': 'number',
            'min_lap_time': '0',
        })
        self.assertEqual(resp.status_code, 302)
        hid2 = self.conn.execute(
            'SELECT id FROM heats WHERE competition_id = ? ORDER BY id DESC LIMIT 1',
            (self.comp['id'],)).fetchone()['id']
        got = self.conn.execute(
            'SELECT COUNT(*) FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid2, p2)).fetchone()[0]
        self.assertEqual(got, 1)

        self.client.post(f'/heats/{hid2}/start')
        self.assertTrue(self.action(2)['ok'])
        self.assertEqual(self.race_by_number(2)['status'], 'ok')
        self.assert_consistent(self.comp['id'])

    def test_issue_late_number_then_add_to_new_heat(self):
        self.login_admin()
        self.set_format('itt')
        cat1 = self.add_category('Первые', 2, 1)
        cat2 = self.add_category('Поздние', 2, 2)
        p1 = self.add_participant(1, 'Первый', cat1)
        hid1 = self.add_heat(1, 'itt')
        self.add_to_heat(hid1, [p1])
        late = self.client.post(
            f"/competitions/{self.comp['id']}/participants/add",
            data={'full_name': 'Без Номера', 'gender': 'F',
                  'category_id': str(cat2)})
        self.assertEqual(late.status_code, 302)
        p2 = self.conn.execute(
            'SELECT id FROM participants WHERE competition_id = ? AND full_name = ?',
            (self.comp['id'], 'Без Номера')).fetchone()['id']

        issue = self.client.post(
            f"/competitions/{self.comp['id']}/numbers",
            data={'pid': str(p2), 'number': '9'})
        self.assertEqual(issue.status_code, 302)
        row = self.conn.execute(
            'SELECT number FROM participants WHERE id = ?', (p2,)).fetchone()
        self.assertEqual(row['number'], 9)

        self.client.post('/races/create_heat', data={
            'competition_id': str(self.comp['id']),
            'participant_ids': [str(p2)],
            'start_order': 'number',
            'min_lap_time': '0',
        })
        hid2 = self.conn.execute(
            'SELECT id FROM heats WHERE competition_id = ? ORDER BY id DESC LIMIT 1',
            (self.comp['id'],)).fetchone()['id']
        self.client.post(f'/heats/{hid2}/start')
        self.board('start')  # разделка: заезд создаётся в момент старта участника
        self.assertTrue(self.action(9)['ok'])
        self.assertTrue(self.action(9)['ok'])
        self.assert_consistent(self.comp['id'])
