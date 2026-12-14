# -*- coding: utf-8 -*-
"""E4: полная переинициализация графика гонки при live-смене цели.

Страница /results меняет старт/категорию fetch-подменой таблицы, без
перезагрузки. График обязан перестраиваться под новую цель: серии, подписи,
режим, вкладка и кэш сбрасываются, данные грузятся заново. Ленивость
(PERF-10, IntersectionObserver) и лимит серий (PERF-11, 30 на категорию)
сохраняются.

Тесты статические (браузерного раннера в окружении нет) плюс проверка
серверной разметки и неизменной формы JSON /results/chart.
"""
import os

from tests.support import BASE, ChronoTestCase


def _read(*parts):
    with open(os.path.join(BASE, *parts), encoding='utf-8') as fh:
        return fh.read()


class ChartReinitStaticTest(ChronoTestCase):
    """Контракт static/race-chart.js и templates/results.html."""

    def test_race_chart_js_exposes_reinit_api(self):
        js = _read('static', 'race-chart.js')
        # публичный API переинициализации
        self.assertIn('window.RaceChart', js)
        self.assertIn('init: init', js)
        self.assertIn('reset:', js)
        self.assertIn('destroy:', js)
        self.assertIn('function reset(nextTarget)', js)
        self.assertIn('function destroy()', js)
        # reset вызывается и как destroy()+init(): контроллер создаётся заново
        self.assertIn('function createChart(root, initialTarget)', js)
        self.assertIn('if (!instance) return init(target);', js)

    def test_reset_clears_series_labels_mode_and_cache(self):
        js = _read('static', 'race-chart.js')
        self.assertIn('resetViewState', js)      # режим/вкладка/выбросы
        self.assertIn('clearView', js)           # серии, легенда, подписи
        self.assertIn('data = null', js)         # кэш данных контроллера
        self.assertIn('generation++', js)        # отсечка устаревших ответов
        self.assertIn('AbortController', js)     # отмена старого запроса
        self.assertIn('inflightController.abort()', js)

    def test_lazy_loading_and_series_limit_preserved(self):
        js = _read('static', 'race-chart.js')
        # PERF-10: до появления карточки во вьюпорте данные не грузятся
        self.assertIn('IntersectionObserver', js)
        self.assertIn("rootMargin: '200px 0px'", js)
        self.assertIn('if (!started)', js)
        # PERF-11: клиентский предохранитель к серверному лимиту
        self.assertIn('MAX_SERIES = 30', js)
        self.assertIn('rows.slice(0, MAX_SERIES)', js)
        # автообновление графика сохранено
        self.assertIn('POLL_MS', js)
        self.assertIn('document.hidden', js)

    def test_chart_error_does_not_block_table(self):
        js = _read('static', 'race-chart.js')
        self.assertIn('Не удалось загрузить график. Таблица результатов доступна ниже.', js)
        self.assertIn("err.name === 'AbortError'", js)
        self.assertIn('catch (err)', js)

    def test_print_dark_theme_and_mobile_intact(self):
        js = _read('static', 'race-chart.js')
        # печать: ленивый график подгружается перед печатью
        self.assertIn("'beforeprint'", js)
        css = _read('static', 'race-chart.css')
        # тёмная тема и мобильный вид остаются на токенах/медиа-правиле
        self.assertIn('var(--text-2)', css)
        self.assertIn('@media (max-width: 720px)', css)

    def test_results_template_triggers_reset_on_live_change(self):
        html = _read('templates', 'results.html')
        # после успешной fetch-подмены таблицы — переинициализация графика
        self.assertIn('nextChart', html)
        self.assertIn('window.RaceChart.reset(sel.value)', html)
        self.assertIn('window.RaceChart.destroy()', html)
        # ленивая загрузка: шаблон не встраивает данные и не делает fetch графика
        self.assertIn('window.RACE_CHART_DATA = null', html)
        self.assertIn('race-chart.js', html)
        self.assertIn('defer', html)
        self.assertNotIn('RACE_CHART_DATA = data', html)


class ChartReinitPageTest(ChronoTestCase):
    """Серверная разметка графика и стабильная форма JSON."""

    def _running_heat(self):
        hid, _p1, _p2 = self.itt_heat(laps=(2, 3))
        self.board('begin')
        self.board('start')
        self.lap(1)
        return hid

    def test_chart_markup_present_with_lazy_loader(self):
        hid = self._running_heat()
        html = self.client.get('/results?target=heat:%d' % hid).get_data(as_text=True)
        self.assertIn('id="race-chart"', html)
        self.assertIn('id="race-chart-svg"', html)
        self.assertIn('id="race-chart-meta"', html)
        self.assertIn('id="race-chart-legend"', html)
        self.assertIn('race-chart.js', html)
        self.assertIn('window.RACE_CHART_QUERY', html)
        self.assertIn('"target": "heat:%d"' % hid, html)
        self.assertIn('window.RACE_CHART_DATA = null', html)

    def test_chart_json_shape_unchanged(self):
        hid = self._running_heat()
        resp = self.client.get('/results/chart?cid=%s&target=heat:%s' % (self.comp['id'], hid))
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        # форма стабильна: её отдаёт сервер, клиент не должен требовать нового
        self.assertEqual(set(data), {'title', 'mode', 'checkpoints', 'categories', 'hidden_rows'})
        self.assertTrue(data['categories'])
        first = data['categories'][0]
        self.assertEqual(set(first), {'name', 'laps', 'rows'})
        self.assertTrue(first['rows'])
        row = first['rows'][0]
        for key in ('number', 'name', 'status', 'split', 'finish', 'splits'):
            self.assertIn(key, row)
