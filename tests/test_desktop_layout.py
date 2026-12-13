# -*- coding: utf-8 -*-
"""E3: десктопные раскладки «Хронометража» и табло старта.

Судья/секретарь за ноутбуком (1280–1920px) должен видеть две панели:
слева ввод и активные, справа последние отметки, счётчики и ссылки.
Мобильный вид (<600px) при этом обязан остаться прежним.

Тесты статические: проверяют разметку и CSS-правила, а не пиксели
(браузерного раннера в этом окружении нет).
"""
from datetime import datetime, timedelta

from tests.support import ChronoTestCase


def _iso(dt):
    return dt.isoformat(timespec='seconds')


class DesktopManualLayoutTest(ChronoTestCase):
    """manual.html: две панели ≥1100px, колонка 760px на 600–1100px."""

    def _setup(self, laps_total=2, laps_done=1):
        self.login_admin()
        self.set_format('itt')
        cid = self.comp['id']
        cat = self.add_category('Категория', laps_total, 1)
        pid = self.add_participant(7, 'Тестовый Спортсмен', cat)
        hid = self.add_heat(number=1, fmt='itt')
        self.add_to_heat(hid, [pid])
        start = datetime.now() - timedelta(minutes=10)
        with self.conn:
            self.conn.execute("UPDATE heats SET status = 'running' WHERE id = ?", (hid,))
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, '
                "start_time, status) VALUES (?, ?, ?, ?, ?, ?, 'running')",
                (pid, cid, hid, laps_total, laps_total, _iso(start)))
        rid = self.conn.execute('SELECT MAX(id) FROM races').fetchone()[0]
        with self.conn:
            for n in range(1, laps_done + 1):
                self.conn.execute(
                    'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                    (rid, n, _iso(start + timedelta(minutes=n))))
        return rid, hid

    def _page_with_log(self):
        """Страница /manual с правой панелью, где есть «Последние отметки»."""
        self._setup()
        self.client.get('/manual')  # инициализирует manual_key в сессии
        with self.client.session_transaction() as sess:
            sess['manual_log'] = [
                {'ok': True, 'number': 7, 'time': '10:01:02', 'action': 'Круг 1'},
                {'ok': False, 'number': 9, 'time': '10:00:40', 'action': 'нет в старте'},
            ]
        return self.client.get('/manual').get_data(as_text=True)

    def test_desktop_media_rule_and_two_panels(self):
        html = self._page_with_log()
        # правило десктопа
        self.assertIn('@media (min-width: 1100px)', html)
        self.assertIn('grid-template-columns: minmax(0, 1fr) 330px', html)
        # две панели с содержимым
        self.assertIn('class="m-layout"', html)
        self.assertIn('class="m-main-col"', html)
        self.assertIn('class="m-side-col"', html)
        self.assertIn('id="m-side-col"', html)
        self.assertIn('position: sticky', html)

    def test_input_and_list_are_in_left_panel(self):
        html = self._page_with_log()
        main_col = html.index('class="m-main-col"')
        input_bar = html.index('class="m-input-bar"')
        content = html.index('id="manual-content"')
        aside = html.index('id="m-side-col"')
        self.assertLess(main_col, input_bar)      # поле ввода — в левой панели
        self.assertLess(input_bar, content)
        self.assertLess(content, aside)            # список не попадает в правую панель
        # поле ввода остаётся sticky и на десктопе
        self.assertIn('.m-input-bar { margin: 0; padding: 3px 0 5px; }', html)

    def test_right_panel_has_log_counters_and_board_link(self):
        html = self._page_with_log()
        self.assertIn('m-side-stats', html)
        self.assertIn('Последние отметки', html)
        self.assertIn('На дистанции', html)
        self.assertIn('Финишировали', html)
        self.assertIn('m-side-log-card', html)
        # данные правой панели пришли из того же контекста, а не вторым запросом
        self.assertIn('⏱ Табло старта', html)
        self.assertIn('mode=start', html)

    def test_right_panel_updates_from_same_response(self):
        html = self._page_with_log()
        # сервер кладёт разметку правой панели в template внутри /manual/active
        self.assertIn('id="m-side-template"', html)
        self.assertIn('function syncSidePanel()', html)
        self.assertIn("container.querySelector('#m-side-template')", html)
        self.assertIn('syncSidePanel();', html)
        # второго запроса за правой панелью нет
        self.assertEqual(html.count('/manual/active?cid='), 1)

    def test_dense_rows_css_for_12_visible(self):
        html = self._page_with_log()
        # строки на ноутбуке плотнее: имя и мета в одну строку, кнопка компактная
        self.assertIn('.m-active-list { gap: 2px; }', html)
        self.assertIn('.m-active-name {', html)
        self.assertIn('white-space: nowrap; overflow: hidden; text-overflow: ellipsis;', html)
        # мета однострочная, ETA/в пути не обрезаются (уходят в начало строки)
        self.assertIn('.m-active-info { gap: 0 8px; align-items: baseline; flex-wrap: nowrap; }', html)
        self.assertIn('.m-active-meta > .m-eta-next', html)
        self.assertIn('.m-tap { min-height: 28px; min-width: 80px; padding: 0 9px; font-size: 12px; }', html)

    def test_hotkeys_hint_only_desktop(self):
        html = self._page_with_log()
        self.assertIn('class="m-hotkeys"', html)
        self.assertIn('цифры — ввод · Enter — отметка · Esc — очистить', html)
        # по умолчанию (телефон) подсказка скрыта, масса — остаётся прежней
        self.assertIn('.m-hotkeys { display: none; }', html)
        self.assertIn('.m-mass-hint { display: none; }', html)

    def test_tablet_column_600_1100(self):
        html = self._page_with_log()
        self.assertIn('@media (min-width: 600px)', html)
        self.assertIn('max-width: 760px', html)

    def test_mobile_rules_unchanged(self):
        html = self._page_with_log()
        # прежняя телефонная колонка на месте и идёт до широких правил
        self.assertIn('.m {\n    max-width: 520px;', html)
        self.assertIn('@media (max-width: 600px)', html)
        self.assertLess(html.index('@media (max-width: 600px)'), html.index('@media (min-width: 600px)'))
        # мобильная шапка/поля, выверенные до задачи, не тронуты
        self.assertIn('main { margin: 0 !important; padding: 0 !important; max-width: none !important; }', html)
        self.assertIn('@media (display-mode: standalone)', html)
        # правая панель на телефоне не показывается вообще
        self.assertIn('.m-side-col { display: none; }', html)

    def test_manual_offline_timers_vibro_intact(self):
        html = self._page_with_log()
        for needle in ('ChronoOfflineNative', 'queueEvent', 'updateOfflineBanner', 'saveSnapshot',
                       'ChronoTimers.fmtElapsedSecs', "localStorage.getItem('chrono_vibrate')",
                       'navigator.vibrate', 'ChronoWakeLock.acquire()', 'CLIENT_DEDUP_MS'):
            self.assertIn(needle, html)

    def test_active_partial_has_no_layout_wrapper(self):
        self._setup()
        self.client.get('/manual')
        with self.client.session_transaction() as sess:
            sess['manual_log'] = [
                {'ok': True, 'number': 7, 'time': '10:01:02', 'action': 'Круг 1'},
            ]
        html = self.client.get('/manual/active?cid=%s' % self.comp['id']).get_data(as_text=True)
        # список рендерится внутрь левой панели страницы — без своего .m-layout
        self.assertNotIn('class="m-layout"', html)
        self.assertIn('class="m-active-row', html)
        self.assertIn('id="m-side-template"', html)
        self.assertIn('Последние отметки', html)


class DesktopStartBoardLayoutTest(ChronoTestCase):
    """manual_start.html: табло старта в две панели ≥1100px."""

    def _board_html(self):
        self.itt_heat(laps=(2, 3))
        self.board('begin')
        return self.client.get('/manual?mode=start').get_data(as_text=True)

    def test_desktop_media_rule_and_two_panels(self):
        html = self._board_html()
        self.assertIn('@media (min-width: 1100px)', html)
        self.assertIn('grid-template-columns: minmax(0, 1fr) 360px', html)
        self.assertIn('class="board-layout"', html)
        self.assertIn('class="board-main"', html)
        self.assertIn('class="board-side"', html)
        self.assertIn('position: sticky', html)

    def test_left_panel_start_and_queue_right_panel_last_stats_protocol(self):
        html = self._board_html()
        main_col = html.index('class="board-main"')
        side_col = html.index('class="board-side"')
        self.assertLess(main_col, side_col)
        self.assertIn('id="now-card"', html)
        self.assertIn('id="queue"', html)
        self.assertIn('id="last"', html)
        self.assertIn('id="stats"', html)
        self.assertIn('class="panel board-protocol-panel"', html)
        self.assertIn('id="protocol-link"', html)
        # порядок блоков в разметке не сломан: стартует → очередь → старты → счётчики
        order = [html.index('id="now-card"'), html.index('id="queue"'),
                 html.index('id="last"'), html.index('id="stats"'),
                 html.index('id="protocol-link"')]
        self.assertEqual(order, sorted(order))

    def test_protocol_link_points_to_current_heat(self):
        html = self._board_html()
        self.assertIn("el.protocolLink.href = '/heats/' + state.heat.id + '/startlist'", html)

    def test_mobile_view_unchanged(self):
        html = self._board_html()
        # телефонная ширина табло и прежний порядок блоков не тронуты
        self.assertIn('.board { max-width: 720px; margin: 0 auto; padding: 12px 12px 20px; }', html)
        # панель протокола на телефоне скрыта
        self.assertIn('.board-protocol-panel { display: none; }', html)

    def test_board_features_intact(self):
        html = self._board_html()
        for needle in ('id="start-btn"', 'id="countdown"', 'id="stale-note"',
                       'el.start.disabled = !running || !state.next || blocked;',
                       'function buzz(pattern)', 'ChronoWakeLock.acquire()',
                       'data-move="up"', 'act(\'start\')', 'Дальше в очереди'):
            self.assertIn(needle, html)
