# -*- coding: utf-8 -*-
"""Публичный хаб: страницы, изоляция соревнований, 404 для скрытых и архивных."""
import os

from tests.support import BASE, ChronoTestCase, chrono


class CompetitionsApiTest(ChronoTestCase):
    def test_public_competitions_list(self):
        resp = self.public_client().get('/api/competitions')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['ok'])
        self.assertTrue(any(c['slug'] == self.comp['slug'] for c in data['competitions']))


class PublicHubTest(ChronoTestCase):
    def _add_competition(self, name, slug, hidden=False, archived=False):
        path = os.path.join(chrono.COMPS_DIR, slug + '.db')
        chrono._create_competition_db(path, name, 'admin', 'admin')
        reg = chrono._registry_load()
        reg['competitions'] = [c for c in reg['competitions'] if c.get('slug') != slug]
        reg['competitions'].append({
            'slug': slug, 'name': name, 'db': chrono._rel_db_path(path),
            'created': '2026-01-01T00:00:00', 'read_only': False,
            'archived': archived, 'hidden': hidden})
        chrono._registry_save(reg)
        return path

    def test_hub_lists_all_heats(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        html = self.public_client().get(f"/p/{self.comp['slug']}").get_data(as_text=True)
        self.assertIn('Стартовые протоколы', html)
        self.assertIn(f"/p/{self.comp['slug']}/sl/{hid}", html)
        self.assertIn('Результаты', html)

    def test_registration_button_toggles(self):
        slug = self.comp['slug']
        anon = self.public_client()
        self.assertNotIn('Зарегистрироваться', anon.get(f'/p/{slug}').get_data(as_text=True))
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('reg_enabled', '1')")
        with chrono._settings_lock:
            chrono._settings_cache.clear()
        self.assertIn('Зарегистрироваться', anon.get(f'/p/{slug}').get_data(as_text=True))

    def test_hub_links_to_registered_list(self):
        self.itt_heat(laps=(2, 3))
        slug = self.comp['slug']
        anon = self.public_client()
        html = anon.get(f'/p/{slug}').get_data(as_text=True)
        self.assertIn(f'/reg/{slug}/list', html)
        self.assertIn('Зарегистрированные (2)', html)
        self.assertEqual(anon.get(f'/reg/{slug}/list').status_code, 200)

    def test_hub_shows_heat_name_without_number(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        with self.conn:
            self.conn.execute("UPDATE heats SET name = 'Заезд А' WHERE id = ?", (hid,))
        html = self.public_client().get(f"/p/{self.comp['slug']}").get_data(as_text=True)
        self.assertIn('Заезд А', html)
        self.assertNotIn('Старт №1 · Заезд А', html)

    def test_hub_results_counter_and_live_indicator(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        slug = self.comp['slug']
        anon = self.public_client()
        html = anon.get(f'/p/{slug}').get_data(as_text=True)
        self.assertIn('live-dot off', html)
        self.assertIn('Результаты', html)

        self.board('begin')
        self.board('start')
        html = anon.get(f'/p/{slug}').get_data(as_text=True)
        self.assertIn('live-dot on', html)

        self.client.post(f'/heats/{hid}/force_finish')
        html = anon.get(f'/p/{slug}').get_data(as_text=True)
        self.assertIn('Результаты (1)', html)
        self.assertIn('live-dot off', html)

    def test_public_pages_have_autorefresh(self):
        self.itt_heat(laps=(2, 3))
        slug = self.comp['slug']
        anon = self.public_client()
        hub = anon.get(f'/p/{slug}').get_data(as_text=True)
        self.assertIn('id="hub-live"', hub)
        self.assertIn('setInterval(refresh, 10000)', hub)
        reg = anon.get(f'/reg/{slug}/list').get_data(as_text=True)
        self.assertIn('id="reg-live"', reg)

    def test_results_details_reports_heat_status(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        cid = self.comp['id']
        url = f'/results/details?cid={cid}&target=heat:{hid}'
        self.board('begin')
        self.board('start')
        self.assertEqual(self.client.get(url).headers.get('X-Heat-Status'), 'running')
        self.client.post(f'/heats/{hid}/force_finish')
        self.assertEqual(self.client.get(url).headers.get('X-Heat-Status'), 'finished')

    def test_public_results_details_uses_slug_db(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 2))
        self.board('begin')
        self.board('start')
        self.lap(1)
        anon = self.public_client()
        url = f"/p/{self.comp['slug']}/results/details?target=heat:{hid}"
        resp = anon.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Первый Участник', resp.get_data(as_text=True))
        self.assertEqual(resp.headers.get('X-Heat-Status'), 'running')

    def test_race_chart_on_private_and_public_results(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 2))
        self.board('begin')
        self.board('start')
        self.lap(1)
        slug = self.comp['slug']
        cid = self.comp['id']
        private = self.client.get(f'/results?target=heat:{hid}').get_data(as_text=True)
        self.assertIn('График гонки', private)
        self.assertIn('RACE_CHART_DATA', private)
        self.assertIn('race-chart.js', private)
        anon = self.public_client()
        public = anon.get(f'/p/{slug}/results?target=heat:{hid}').get_data(as_text=True)
        self.assertIn('График гонки', public)
        self.assertIn('RACE_CHART_DATA', public)
        self.assertNotIn('Результаты на телефоне', public)
        chart = anon.get(f'/p/{slug}/results/chart?target=heat:{hid}').get_json()
        self.assertTrue(chart['categories'])
        self.assertTrue(chart['categories'][0]['rows'])
        self.assertIn('split', chart['categories'][0]['rows'][0])
        self.assertEqual(self.client.get(f'/results/chart?cid={cid}&target=heat:{hid}').status_code, 200)

    def test_public_results_page_uses_public_refresh_and_export(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 2))
        self.board('begin')
        self.board('start')
        slug = self.comp['slug']
        anon = self.public_client()
        html = anon.get(f'/p/{slug}/results').get_data(as_text=True)
        self.assertIn(f'/p/{slug}/results/details', html)
        self.assertIn(f'/p/{slug}/results/export', html)
        self.assertNotIn('"DETAILS_URL = "/results/details"', html)
        xlsx = anon.get(f'/p/{slug}/results/export?target=heat:{hid}')
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn('spreadsheetml', xlsx.headers.get('Content-Type', ''))

    def test_hidden_and_archived_are_404(self):
        self._add_competition('Скрытое', 'hidden-one', hidden=True)
        self._add_competition('Архивное', 'archive-one', archived=True)
        anon = self.public_client()
        self.assertEqual(anon.get('/p/hidden-one').status_code, 404)
        self.assertEqual(anon.get('/p/archive-one').status_code, 404)

    def test_results_are_isolated_between_competitions(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        self.board('begin')
        self.board('start')
        self.lap(1)
        self.lap(1)

        path = self._add_competition('Другое', 'other-one')
        conn = chrono._connect(path)
        try:
            with conn:
                cid = conn.execute('SELECT id FROM competitions LIMIT 1').fetchone()['id']
                cur = conn.execute(
                    "INSERT INTO participants (competition_id, number, full_name, gender) "
                    "VALUES (?, 99, 'Чужой Участник', 'M')", (cid,))
                oh = conn.execute(
                    "INSERT INTO heats (competition_id, heat_number, status, format, started_at, finished_at) "
                    "VALUES (?, 1, 'finished', 'itt', '2026-01-01T10:00:00', '2026-01-01T10:05:00')",
                    (cid,)).lastrowid
                conn.execute(
                    "INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, 'active')",
                    (oh, cur.lastrowid))
                conn.execute(
                    "INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, "
                    "start_time, finish_time, status) VALUES (?, ?, ?, 1, 1, ?, ?, 'ok')",
                    (cur.lastrowid, cid, oh, '2026-01-01T10:00:00', '2026-01-01T10:05:00'))
        finally:
            conn.close()

        anon = self.public_client()
        own = anon.get(f"/p/{self.comp['slug']}/results").get_data(as_text=True)
        other = anon.get('/p/other-one/results').get_data(as_text=True)
        self.assertNotIn('Чужой Участник', own)
        self.assertIn('Чужой Участник', other)
        self.assertNotIn('Первый Участник', other)

    def test_startlist_by_hid_and_foreign_hid(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        anon = self.public_client()
        self.assertEqual(anon.get(f"/p/{self.comp['slug']}/sl/{hid}").status_code, 200)
        self.assertEqual(anon.get(f"/p/{self.comp['slug']}/sl/9999").status_code, 404)

        path = self._add_competition('Другое', 'other-one')
        conn = chrono._connect(path)
        try:
            with conn:
                cid = conn.execute('SELECT id FROM competitions LIMIT 1').fetchone()['id']
                conn.execute(
                    "INSERT INTO heats (id, competition_id, heat_number, status, format) "
                    "VALUES (500, ?, 1, 'pending', 'itt')", (cid,))
        finally:
            conn.close()
        self.assertEqual(anon.get(f"/p/{self.comp['slug']}/sl/500").status_code, 404)

    def test_live_page_uses_own_data_url(self):
        self.itt_heat(laps=(2, 3))
        html = self.public_client().get(f"/p/{self.comp['slug']}/live").get_data(as_text=True)
        self.assertIn(f"/p/{self.comp['slug']}/live/data", html)


class PublicShellTest(ChronoTestCase):
    """Спринт C: единый каркас, тема, safe-area, шапка и статус свежести."""

    def _enable_reg(self):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('reg_enabled', '1')")
        with chrono._settings_lock:
            chrono._settings_cache.clear()

    def _read(self, *parts):
        with open(os.path.join(BASE, *parts), encoding='utf-8') as fh:
            return fh.read()

    def _get(self, url):
        resp = self.public_client().get(url)
        self.assertEqual(resp.status_code, 200, url)
        return resp.get_data(as_text=True)

    def test_public_pages_share_shell_theme_and_safe_area(self):
        hid, _p1, _p2 = self.itt_heat(laps=(2, 2))
        slug = self.comp['slug']
        self._enable_reg()
        urls = [
            f'/p/{slug}', f'/p/{slug}/results', f'/p/{slug}/sl/{hid}',
            f'/reg/{slug}', f'/reg/{slug}/list', f'/reg/{slug}/step/1',
        ]
        for url in urls:
            html = self._get(url)
            self.assertIn('public.css', html, url)
            self.assertIn('chrono-ui.css', html, url)
            self.assertIn('viewport-fit=cover', html, url)
            self.assertIn("localStorage.getItem('chrono_theme')", html, url)

    def test_public_results_has_hub_header_cards_and_collapsible_chart(self):
        hid, _p1, _p2 = self.itt_heat(laps=(2, 2))
        self.board('begin')
        self.board('start')
        self.lap(1)
        slug = self.comp['slug']
        html = self._get(f'/p/{slug}/results?target=heat:{hid}')
        # C2: не тупик — возврат к хабу и название соревнования
        self.assertIn('← Соревнование', html)
        self.assertIn(f'href="/p/{slug}"', html)
        self.assertIn(self.comp['entry']['name'], html)
        # C3: карточки на мобиле, таблица для десктопа и печати
        self.assertIn('res-cards', html)
        self.assertIn('res-card', html)
        self.assertIn('results-table-wrap', html)
        self.assertIn('results-table', html)
        # C3: график в сворачиваемом details
        self.assertIn('id="race-chart-fold"', html)
        self.assertIn('<summary>График гонки</summary>', html)
        self.assertIn('window.RACE_CHART_DATA = null', html)

    def test_public_results_mass_renders_lap_cards(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 2, 1)
        p1 = self.add_participant(1, 'Гонщик Один', cat)
        p2 = self.add_participant(2, 'Гонщик Два', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1, p2])
        self.assertIsNotNone(chrono._start_heat(self.conn, self.heat(hid)))
        self.lap(1)
        slug = self.comp['slug']
        html = self._get(f'/p/{slug}/results?target=heat:{hid}')
        self.assertIn('res-cards', html)
        self.assertIn('Гонщик Один', html)
        self.assertIn('Круг 1', html)
        self.assertIn('id="race-chart-fold"', html)

    def test_public_hub_results_and_live_show_freshness_status(self):
        hid, _p1, _p2 = self.itt_heat(laps=(2, 2))
        slug = self.comp['slug']
        hub = self._get(f'/p/{slug}')
        self.assertIn('id="hub-updated"', hub)
        self.assertIn('pub-upd', hub)
        self.assertIn('setInterval(refresh, 10000)', hub)
        live = self._get(f'/p/{slug}/live')
        self.assertIn('id="fs-live"', live)
        self.assertIn('← Соревнование', live)
        self.assertIn(f'href="/p/{slug}"', live)
        self.assertIn("setStatus('обновлено ' + clock(lastOk), false)", live)
        self.assertIn("нет связи", live)
        self.assertIn('setInterval(refresh, 2000)', live)

    def test_finish_screen_is_dark_token_board_with_mobile_header(self):
        self.itt_heat(laps=(2, 2))
        slug = self.comp['slug']
        html = self._get(f'/p/{slug}/live')
        self.assertIn('data-theme="dark"', html)
        self.assertIn('var(--bg)', html)
        self.assertIn('var(--surface)', html)
        self.assertIn('var(--ok)', html)
        self.assertIn('var(--danger)', html)
        self.assertIn('.fs-comp { display: none; }', html)
        self.assertIn('content: "Кр."', html)
        self.assertNotIn('min-width: 170px', html)
        self.assertNotIn('#111827', html)

    def test_registration_uses_visual_viewport_and_44px_back(self):
        self._enable_reg()
        slug = self.comp['slug']
        intro = self._get(f'/reg/{slug}')
        self.assertIn('← Соревнование', intro)
        self.assertIn(f'href="/p/{slug}"', intro)
        step = self._get(f'/reg/{slug}/step/1')
        self.assertIn('visualViewport', step)
        self.assertIn('--kb-inset', step)
        self.assertIn('class="pub-bar"', step)
        self.assertIn('class="back"', step)
        css = self._read('static', 'public.css')
        self.assertIn('.pub-bar .back {', css)
        self.assertIn('width: 44px;', css)
        self.assertIn('height: 44px;', css)
        self.assertIn('bottom: var(--kb-inset, 0px);', css)
