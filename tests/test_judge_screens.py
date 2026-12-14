# -*- coding: utf-8 -*-
"""B3 + B9: экраны судьи на старте — wake lock, вибро и индикатор связи.

Сценарий: судья с телефоном (Android WebView APK и мобильный браузер),
шумная трасса, экран гаснет, сеть проседает. Проверяем:
- manual_start.html и dashboard.html сами вызывают ChronoWakeLock.acquire()
  и разблокируют его на первый pointerdown (паттерн manual.html);
- на табло старта есть buzz() с тумблером localStorage chrono_vibrate и
  разные тактильные паттерны для СТАРТ / отказа / DNS / отмены / отсчёта;
- на обоих экранах есть локальный индикатор свежести данных и отметка
  устаревания, а на табло старта устаревшие данные блокируют СТАРТ и DNS;
- опрос на табло старта адаптивный (2→5→15→30 с) и приостанавливается
  при document.hidden.

Поведение в браузере/APK — в e2e; здесь статическая проверка разметки и JS.
"""
from tests.support import ChronoTestCase


def _start_board(case):
    """Табло старта ITT после запуска старта (как у судьи на трассе)."""
    case.itt_heat(laps=(2, 3))
    case.board('begin')
    resp = case.client.get('/manual?mode=start')
    case.assertEqual(resp.status_code, 200)
    return resp.get_data(as_text=True)


def _dashboard(case):
    case.login_admin()
    resp = case.client.get('/dashboard')
    case.assertEqual(resp.status_code, 200)
    return resp.get_data(as_text=True)


class WakeLockTest(ChronoTestCase):
    def _assert_wake_lock(self, html):
        self.assertIn('window.ChronoWakeLock', html)
        self.assertIn('window.ChronoWakeLock.acquire()', html)
        self.assertIn("document.addEventListener('pointerdown'", html)
        self.assertIn('{ once: true }', html)

    def test_start_board_acquires_wake_lock(self):
        self._assert_wake_lock(_start_board(self))

    def test_dashboard_acquires_wake_lock(self):
        self._assert_wake_lock(_dashboard(self))


class StartBoardVibrationTest(ChronoTestCase):
    def test_buzz_helper_and_toggle(self):
        html = _start_board(self)
        self.assertIn('function buzz(pattern)', html)
        self.assertIn("localStorage.getItem('chrono_vibrate') === '0'", html)
        self.assertIn('navigator.vibrate', html)
        # iOS без navigator.vibrate не должен падать
        self.assertIn('try { navigator.vibrate(pattern); } catch (e) {}', html)

    def test_vibration_patterns_per_action(self):
        html = _start_board(self)
        self.assertIn('buzz(30)', html)                       # успешный СТАРТ
        self.assertIn('buzz([60, 40, 60])', html)             # отказ/ошибка
        self.assertIn('buzz(25)', html)                       # тык последних 5 с
        self.assertIn('buzz([120, 60, 120])', html)           # Пропустить (DNS)
        self.assertIn('buzz([40, 40, 40, 40, 40])', html)     # Отменить старт
        # информационные тосты не вибрируют: buzz вызывается только из act/tick
        act_block = html[html.index('function act(action)'):html.index('el.start.addEventListener')]
        self.assertIn('buzz(', act_block)


class ConnectionIndicatorTest(ChronoTestCase):
    def test_start_board_has_connection_and_stale_indicator(self):
        html = _start_board(self)
        self.assertIn('id="conn-status"', html)
        self.assertIn('● обновлено ', html)
        self.assertIn('⚠ нет связи, данные устарели ', html)
        self.assertIn('id="stale-note"', html)
        self.assertIn("classList.toggle('stale', !!stale)", html)
        self.assertIn('СТАРТ и DNS заблокированы', html)

    def test_start_board_stale_blocks_start_and_dns(self):
        html = _start_board(self)
        self.assertIn('function applyActionState()', html)
        self.assertIn('el.start.disabled = !running || !state.next || blocked;', html)
        self.assertIn('el.skip.disabled = !running || !state.next || blocked;', html)
        # блокировка завязана на stale, а не на режим старта
        self.assertIn('var blocked = !!stale;', html)

    def test_dashboard_has_staleness_indicator(self):
        html = _dashboard(self)
        self.assertIn('id="live-indicator"', html)
        self.assertIn('id="stale-note"', html)
        self.assertIn('⚠ нет связи, данные устарели ', html)
        self.assertIn("indicator.className = 'live warn'", html)


class StartBoardConfirmTest(ChronoTestCase):
    def test_start_board_uses_ui_confirm(self):
        html = _start_board(self)
        self.assertIn('window.uiConfirm', html)
        self.assertNotIn('confirm(', html)
        self.assertIn("okText: 'DNS', danger: true", html)
        self.assertIn("okText: 'Отменить', danger: true", html)

    def test_start_board_touch_targets(self):
        html = _start_board(self)
        # стрелки очереди, звук и «Финиш →» — не меньше 44px
        self.assertIn('width: 44px; height: 44px; padding: 0; font-size: 18px;', html)
        self.assertIn('min-width: 44px; min-height: 44px;', html)
        self.assertIn('display: inline-flex; align-items: center; min-height: 44px; padding: 0 4px;', html)
        self.assertIn('flex: 1; min-height: 44px; padding: 12px;', html)


class PollingTest(ChronoTestCase):
    def test_start_board_backoff_and_background_pause(self):
        html = _start_board(self)
        self.assertIn('REFRESH_DELAYS = [2000, 5000, 15000, 30000]', html)
        self.assertIn('if (document.hidden) return;', html)
        self.assertIn("addEventListener('visibilitychange'", html)
        self.assertIn("addEventListener('online'", html)
        self.assertIn("addEventListener('offline'", html)
        self.assertIn('if (ok === true) refreshIndex = 0;', html)
        # опрос больше не безусловный setInterval каждые 2 с
        self.assertNotIn('setInterval(load, 2000)', html)

    def test_dashboard_online_offline_and_pause(self):
        html = _dashboard(self)
        self.assertIn('if (document.hidden) return;', html)
        self.assertIn("addEventListener('visibilitychange'", html)
        self.assertIn("addEventListener('online'", html)
        self.assertIn("addEventListener('offline'", html)
