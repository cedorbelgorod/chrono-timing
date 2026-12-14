# -*- coding: utf-8 -*-
"""Журналы хронометража не должны перетекать между соревнованиями."""
from tests.support import ChronoTestCase

LOG_ITEM = {'ok': True, 'number': 7, 'time': '10:35:03', 'action': 'Круг 1/2'}


class ManualJournalScopeTest(ChronoTestCase):
    def test_log_cleared_for_other_competition(self):
        self.login_admin()
        with self.client.session_transaction() as sess:
            sess['manual_key'] = 'другое-соревнование'
            sess['manual_log'] = [dict(LOG_ITEM)]
            sess['manual_last'] = {'number': 7, 'ok': True}
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertNotIn('Круг 1/2', html)

    def test_log_kept_for_current_competition(self):
        self.login_admin()
        with self.client.session_transaction() as sess:
            sess['manual_key'] = sess.get('comp')
            sess['manual_log'] = [dict(LOG_ITEM)]
        html = self.client.get('/manual').get_data(as_text=True)
        self.assertIn('Круг 1/2', html)
