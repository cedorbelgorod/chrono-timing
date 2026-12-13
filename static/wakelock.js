/* Экранный lock для судей: телефон/планшет/табло не должны засыпать. */
(function () {
    'use strict';
    let lock = null;
    let requesting = false;

    async function acquire() {
        if (!('wakeLock' in navigator) || requesting) return false;
        requesting = true;
        try {
            lock = await navigator.wakeLock.request('screen');
            lock.addEventListener('release', function () { lock = null; });
            return true;
        } catch (e) {
            lock = null;
            return false;
        } finally {
            requesting = false;
        }
    }

    // Браузер отпускает lock при скрытии вкладки — возвращаем при показе.
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') acquire();
    });

    window.ChronoWakeLock = { acquire: acquire };
})();
