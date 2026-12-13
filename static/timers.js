/* Единый шаблон округления таймеров «Хронометража» (задача C, 1.8.1).
 * Округление — Math.round, как на сервере (chrono/utils.py format_secs) и табло.
 * Одна реализация на весь проект: races, dashboard, finish_screen, manual.
 *
 * B12: здесь же обратный отсчёт до планового старта [data-countdown-ts].
 * Метка приходит с сервера в unix-секундах, а не строкой datetime-local:
 * браузер трактует такую строку в своей таймзоне, и отсчёт «поехал» бы.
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

    /* −M:SS / +M:SS как на табло разделки: ceil, чтобы «−0:00» не мелькало
       за секунду до старта; минуты не переводим в часы. */
    function fmtCountdown(secs) {
        var total = Math.ceil(Math.abs(Number(secs) || 0));
        var m = Math.floor(total / 60);
        var s = total % 60;
        return m + ':' + (s < 10 ? '0' + s : String(s));
    }

    /* ---------- серверное время ---------- */
    var serverOffset = 0;  // секунды: serverNow = Date.now()/1000 + serverOffset

    function setServerOffset(nowTs) {
        nowTs = Number(nowTs);
        if (!isFinite(nowTs) || nowTs <= 0) return;
        serverOffset = nowTs - Date.now() / 1000;
    }

    function serverNow() { return Date.now() / 1000 + serverOffset; }

    /* ---------- звук и вибрация последних 5 секунд ---------- */
    var audioCtx = null;

    function soundOn() {
        try { return localStorage.getItem('itt_sound') !== '0'; } catch (e) { return true; }
    }

    function beep(freq, dur) {
        if (!soundOn()) return;
        try {
            if (!audioCtx) {
                var Ctx = window.AudioContext || window.webkitAudioContext;
                if (!Ctx) return;
                audioCtx = new Ctx();
            }
            if (audioCtx.state === 'suspended' && audioCtx.resume) audioCtx.resume();
            var o = audioCtx.createOscillator(), g = audioCtx.createGain();
            o.frequency.value = freq || 880;
            o.type = 'sine';
            o.connect(g); g.connect(audioCtx.destination);
            g.gain.setValueAtTime(0.25, audioCtx.currentTime);
            o.start();
            o.stop(audioCtx.currentTime + (dur || 0.1));
        } catch (e) { /* iOS/политика автоплея — молча */ }
    }

    function vibrate(pattern) {
        // как в manual.html: тумблер chrono_vibrate; на iOS navigator.vibrate нет
        try {
            if (localStorage.getItem('chrono_vibrate') === '0') return;
        } catch (e) { /* приватный режим */ }
        if (navigator.vibrate) {
            try { navigator.vibrate(pattern); } catch (e) {}
        }
    }

    // Разблокировка AudioContext первым касанием: сигнал за 5 с до старта
    // может случиться без действия пользователя после загрузки страницы.
    document.addEventListener('pointerdown', function () {
        try {
            if (!soundOn() || !document.querySelector('[data-countdown-ts]')) return;
            if (!audioCtx) {
                var Ctx = window.AudioContext || window.webkitAudioContext;
                if (!Ctx) return;
                audioCtx = new Ctx();
            }
            if (audioCtx.state === 'suspended' && audioCtx.resume) audioCtx.resume();
        } catch (e) {}
    }, { passive: true });

    // Один сигнал на каждую из последних 5 секунд ближайшего отсчёта.
    var signalKey = null;

    window.ChronoTimers = {
        fmtElapsedMs: fmtElapsedMs,
        fmtElapsedSecs: function (secs) {
            secs = Number(secs);
            if (!isFinite(secs)) secs = 0;
            return fmtElapsedMs(secs * 1000);
        },
        fmtCountdown: fmtCountdown,
        setServerOffset: setServerOffset,
        serverNow: serverNow,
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
        },
        /* Обновляет обратные отсчёты [data-countdown-ts] внутри root и сигналит
           последние 5 секунд. Сканирует DOM каждый тик — поэтому элемент
           переживает перерисовку карточек (innerHTML) на странице «Старт». */
        tickCountdowns: function (root) {
            var scope = root || document;
            var nodes = scope.querySelectorAll('[data-countdown-ts]');
            if (!nodes.length) { signalKey = null; return; }
            var now = serverNow();
            var nearest = null, nearestLeft = Infinity;
            nodes.forEach(function (el) {
                var ts = parseFloat(el.dataset.countdownTs);
                if (!isFinite(ts)) return;
                var left = ts - now;
                var expired = left <= 0;
                el.textContent = (expired ? '+' : '−') + fmtCountdown(left);
                el.classList.toggle('is-soon', !expired && left <= 5);
                el.classList.toggle('is-go', expired);
                if (!expired && left < nearestLeft) { nearestLeft = left; nearest = el; }
            });
            if (!nearest) { signalKey = null; return; }
            if (nearestLeft <= 5.4) {
                var mark = Math.ceil(nearestLeft);
                var key = nearest.dataset.countdownTs + ':' + mark;
                if (mark >= 1 && mark <= 5 && key !== signalKey) {
                    signalKey = key;
                    beep(880, 0.1);
                    vibrate(60);
                }
            } else {
                signalKey = null;
            }
        }
    };
})();
