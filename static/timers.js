/* Единый шаблон округления таймеров «Хронометража» (задача C, 1.8.1).
 * Округление — Math.round, как на сервере (chrono/utils.py format_secs) и табло.
 * Одна реализация на весь проект: races, dashboard, finish_screen, manual.
 */
(function () {
    'use strict';

    function fmtElapsedMs(ms) {
        ms = Number(ms);
        if (!isFinite(ms) || ms < 0) ms = 0;
        var total = Math.round(ms / 1000);
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        var s = total % 60;
        function p(n) { return String(n).padStart(2, '0'); }
        return p(h) + ':' + p(m) + ':' + p(s);
    }

    window.ChronoTimers = {
        fmtElapsedMs: fmtElapsedMs,
        fmtElapsedSecs: function (secs) {
            secs = Number(secs);
            if (!isFinite(secs)) secs = 0;
            return fmtElapsedMs(secs * 1000);
        },
        /* Обновляет все живые таймеры [data-start-ms] внутри root (по умолчанию document).
           Вызывать каждые 200 мс. */
        tickAll: function (root) {
            var scope = root || document;
            var now = Date.now();
            scope.querySelectorAll('[data-start-ms]').forEach(function (el) {
                var start = parseInt(el.dataset.startMs, 10);
                if (isNaN(start)) return;
                el.textContent = fmtElapsedMs(now - start);
            });
        }
    };
})();
