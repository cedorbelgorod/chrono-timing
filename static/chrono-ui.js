/* chrono-ui.js — поведение каркаса «Хронометража».
   Вынесено из templates/base.html (E4). Подключается в конце <body>,
   поэтому DOM уже доступен; порядок IIFE сохранён как был. */

/* Своё окно подтверждения вместо браузерного confirm().
   Возвращает Promise<boolean>.
   Использование: await window.uiConfirm('Текст', {okText:'Удалить', danger:true})
   Декларативно: <form data-confirm-submit="Текст" data-confirm-ok="Удалить" data-confirm-danger> */
(function () {
    const overlay = document.getElementById('ui-confirm-overlay');
    if (!overlay) return;

    const titleEl = document.getElementById('ui-confirm-title');
    const textEl = document.getElementById('ui-confirm-text');
    const okBtn = overlay.querySelector('[data-act="ok"]');
    const cancelBtn = overlay.querySelector('[data-act="cancel"]');

    let resolver = null;
    let lastFocus = null;

    function close(result) {
        if (!resolver) return;
        const resolve = resolver;
        resolver = null;
        overlay.hidden = true;
        window.__uiConfirmOpen = false;
        document.removeEventListener('keydown', onKey, true);
        if (lastFocus && typeof lastFocus.focus === 'function') lastFocus.focus();
        resolve(result);
    }

    function onKey(e) {
        if (e.key === 'Escape') {
            e.preventDefault();
            close(false);
            return;
        }
        if (e.key === 'Tab') {
            const items = [cancelBtn, okBtn];
            const idx = items.indexOf(document.activeElement);
            e.preventDefault();
            if (e.shiftKey) items[idx <= 0 ? items.length - 1 : idx - 1].focus();
            else items[idx === items.length - 1 ? 0 : idx + 1].focus();
        }
    }

    function uiConfirm(message, opts) {
        opts = opts || {};
        if (resolver) close(false);

        lastFocus = document.activeElement;
        titleEl.textContent = opts.title || 'Подтверждение';
        textEl.textContent = message || '';
        okBtn.textContent = opts.okText || 'ОК';
        cancelBtn.textContent = opts.cancelText || 'Отмена';
        okBtn.classList.toggle('is-danger', !!opts.danger);

        overlay.hidden = false;
        window.__uiConfirmOpen = true;
        document.addEventListener('keydown', onKey, true);
        setTimeout(() => cancelBtn.focus(), 0);  // безопасный вариант по умолчанию

        return new Promise((resolve) => { resolver = resolve; });
    }

    okBtn.addEventListener('click', () => close(true));
    cancelBtn.addEventListener('click', () => close(false));
    overlay.addEventListener('mousedown', (e) => {
        if (e.target === overlay) close(false);
    });

    window.uiConfirm = uiConfirm;

    // Декларативные подтверждения для форм
    document.addEventListener('submit', (e) => {
        const form = e.target;
        if (!form || form.tagName !== 'FORM') return;
        const msg = form.getAttribute('data-confirm-submit');
        if (msg === null) return;
        if (form.dataset.confirmOk === '1') { delete form.dataset.confirmOk; return; }

        e.preventDefault();
        e.stopPropagation();
        const submitter = e.submitter || null;

        uiConfirm(msg, {
            okText: form.getAttribute('data-confirm-ok') || undefined,
            danger: form.hasAttribute('data-confirm-danger'),
            title: form.getAttribute('data-confirm-title') || undefined
        }).then((ok) => {
            if (!ok) return;
            // подтверждение получено — отправляем форму напрямую, без повторного
            // события submit (иначе в WebView диалог мог запроситься второй раз)
            if (typeof form.reportValidity === 'function' && !form.reportValidity()) {
                delete form.dataset.confirmOk;
                return;
            }
            form.submit();
        });
    }, true);
})();

/* ======================= ЗАВЕРШЕНИЕ СТАРТА С ПРОВЕРКОЙ =======================
   Форма с data-finish-check="[{id,number,name,laps,total}, ...]" показывает
   список тех, кто ещё на дистанции; отмеченные получают DNF. */
(function () {
    const overlay = document.getElementById('ui-finish-overlay');
    if (!overlay) return;

    const textEl = document.getElementById('ui-finish-text');
    const listEl = document.getElementById('ui-finish-list');
    const okBtn = document.getElementById('ui-finish-ok');
    const cancelBtn = document.getElementById('ui-finish-cancel');

    let resolver = null;
    let lastFocus = null;

    function close(value) {
        if (!resolver) return;
        const resolve = resolver;
        resolver = null;
        overlay.hidden = true;
        window.__uiFinishOpen = false;
        document.removeEventListener('keydown', onKey, true);
        if (lastFocus && typeof lastFocus.focus === 'function') lastFocus.focus();
        resolve(value);
    }

    function onKey(e) {
        if (e.key === 'Escape') { e.preventDefault(); close(null); }
    }

    function open(items) {
        lastFocus = document.activeElement;
        listEl.innerHTML = '';

        if (!items.length) {
            textEl.textContent = 'Все участники уже финишировали. Завершить старт?';
        } else {
            textEl.textContent = 'На дистанции ещё ' + items.length +
                ': выберите статус — «DNF (сошёл)» или «DNS (не стартовал)». ' +
                'Остальным засчитывается результат по пройденным кругам.';
            items.forEach((it) => {
                const row = document.createElement('div');
                row.className = 'ui-finish-row';

                const num = document.createElement('span');
                num.className = 'num';
                num.textContent = '№ ' + it.number;

                const name = document.createElement('span');
                name.className = 'name';
                name.textContent = it.name;

                const laps = document.createElement('span');
                laps.className = 'laps';
                laps.textContent = it.laps + ' / ' + it.total;

                // DNS без отметок: у того, кто уже проехал круг, это DNF.
                const sel = document.createElement('select');
                sel.className = 'finish-status';
                sel.setAttribute('data-status-for', it.id);
                sel.setAttribute('aria-label', 'Статус: № ' + it.number + ' ' + it.name);
                [['', 'по кругам'], ['dnf', 'DNF (сошёл)']].forEach((opt) => {
                    const o = document.createElement('option');
                    o.value = opt[0];
                    o.textContent = opt[1];
                    sel.appendChild(o);
                });
                if (!it.laps) {
                    const o = document.createElement('option');
                    o.value = 'dns';
                    o.textContent = 'DNS (не стартовал)';
                    sel.appendChild(o);
                }

                row.append(num, name, laps, sel);
                listEl.appendChild(row);
            });
        }

        overlay.hidden = false;
        window.__uiFinishOpen = true;
        document.addEventListener('keydown', onKey, true);
        setTimeout(() => cancelBtn.focus(), 0);
        return new Promise((resolve) => { resolver = resolve; });
    }

    okBtn.addEventListener('click', () => {
        const picked = { dnf: [], dns: [] };
        listEl.querySelectorAll('select[data-status-for]').forEach((sel) => {
            if (sel.value === 'dnf') picked.dnf.push(sel.getAttribute('data-status-for'));
            else if (sel.value === 'dns') picked.dns.push(sel.getAttribute('data-status-for'));
        });
        close(picked);
    });
    cancelBtn.addEventListener('click', () => close(null));
    overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(null); });

    window.uiHeatFinish = open;

    document.addEventListener('submit', (e) => {
        const form = e.target;
        if (!form || form.tagName !== 'FORM') return;
        const raw = form.getAttribute('data-finish-check');
        if (raw === null) return;
        if (form.dataset.finishOk === '1') { delete form.dataset.finishOk; return; }

        e.preventDefault();
        e.stopPropagation();
        const submitter = e.submitter || null;
        let items = [];
        try { items = JSON.parse(raw) || []; } catch (err) { items = []; }

        open(items).then((picked) => {
            if (picked === null) return;
            form.querySelectorAll('input[name="dnf_race_ids"], input[name="dns_race_ids"]')
                .forEach((n) => n.remove());
            [['dnf_race_ids', picked.dnf], ['dns_race_ids', picked.dns]].forEach(([field, ids]) => {
                ids.forEach((id) => {
                    const input = document.createElement('input');
                    input.type = 'hidden';
                    input.name = field;
                    input.value = id;
                    form.appendChild(input);
                });
            });
            form.dataset.finishOk = '1';
            setTimeout(() => { if (form.dataset.finishOk === '1') delete form.dataset.finishOk; }, 0);
            if (typeof form.requestSubmit === 'function') form.requestSubmit(submitter || undefined);
            else form.submit();
        });
    }, true);
})();

/* ======================= ПЕРЕКЛЮЧАТЕЛЬ ТЕМЫ ======================= */
(function () {
    var btn = document.getElementById('theme-toggle');
    var icon = document.getElementById('theme-icon');
    var label = document.getElementById('theme-label');
    function current() {
        return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    }
    function paint() {
        var dark = current() === 'dark';
        if (icon) icon.textContent = dark ? '☀️' : '🌙';
        if (label) label.textContent = dark ? 'Светлая тема' : 'Тёмная тема';
    }
    paint();
    if (!btn) return;
    btn.addEventListener('click', function (e) {
        e.stopPropagation();
        var next = current() === 'dark' ? 'light' : 'dark';
        document.documentElement.setAttribute('data-theme', next);
        try { localStorage.setItem('chrono_theme', next); } catch (err) {}
        paint();
    });
})();

/* ======================= ВЫПАДАЮЩИЕ МЕНЮ В ШАПКЕ ======================= */
(function () {
    const groups = [...document.querySelectorAll('.nav-group')];
    if (!groups.length) return;

    function closeAll(except) {
        groups.forEach((g) => {
            if (g === except) return;
            if (g.classList.contains('open')) {
                g.classList.remove('open');
                const t = g.querySelector('.nav-toggle');
                if (t) t.setAttribute('aria-expanded', 'false');
            }
        });
    }

    // меню не должно уходить за правый край окна
    function align(group) {
        const menu = group.querySelector('.nav-menu');
        if (!menu) return;
        menu.classList.remove('right');
        const rect = menu.getBoundingClientRect();
        if (rect.right > window.innerWidth - 8) menu.classList.add('right');
    }

    groups.forEach((group) => {
        const toggle = group.querySelector('.nav-toggle');
        if (!toggle) return;
        toggle.addEventListener('click', (e) => {
            e.stopPropagation();
            const willOpen = !group.classList.contains('open');
            closeAll(group);
            group.classList.toggle('open', willOpen);
            toggle.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            if (willOpen) align(group);
        });
        // наведение открывает меню (CSS :hover), но только одно за раз
        group.addEventListener('mouseenter', () => closeAll(group));
    });

    document.addEventListener('click', () => closeAll(null));
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeAll(null); });
    window.addEventListener('resize', () => {
        groups.forEach((g) => { if (g.classList.contains('open')) align(g); });
    });
})();

/* ======================= МОБИЛЬНАЯ ШАПКА (B1) ======================= */
/* На узком экране разделы прячутся в панель; ☰ (#nav-toggle) открывает её.
   На десктопе кнопка скрыта, а панель всегда видна — этот блок ничего не меняет. */
(function () {
    var toggle = document.getElementById('nav-toggle');
    if (!toggle) return;
    var header = toggle.closest('header');
    if (!header) return;
    var MQ = '(max-width: 600px)';

    function setOpen(open) {
        header.classList.toggle('nav-open', open);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    toggle.addEventListener('click', function (e) {
        e.stopPropagation();
        setOpen(!header.classList.contains('nav-open'));
    });

    // клик вне шапки и Escape закрывают панель
    document.addEventListener('click', function (e) {
        if (!header.classList.contains('nav-open')) return;
        if (header.contains(e.target)) return;
        setOpen(false);
    });
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && header.classList.contains('nav-open')) setOpen(false);
    });

    // при возврате на десктоп сбрасываем открытое состояние
    var mq = window.matchMedia ? window.matchMedia(MQ) : null;
    if (mq) {
        var sync = function () { if (!mq.matches) setOpen(false); };
        if (mq.addEventListener) mq.addEventListener('change', sync);
        else if (mq.addListener) mq.addListener(sync);
    }
})();

/* ======================= АВТОСОХРАНЕНИЕ ПОЛЕЙ ======================= */
/* Декларативно: data-autosave-url, data-autosave-field (по умолчанию name),
   data-autosave-status (селектор элемента-статуса). Сохраняет по change и
   с задержкой 700 мс после ввода. */
(function () {
    const fields = [...document.querySelectorAll('[data-autosave-url]')];
    if (!fields.length) return;

    fields.forEach((el) => {
        const url = el.dataset.autosaveUrl;
        const field = el.dataset.autosaveField || el.name;
        if (!url || !field) return;
        let statusEl = null;
        if (el.dataset.autosaveStatus) {
            statusEl = document.querySelector(el.dataset.autosaveStatus);
        } else {
            const scope = el.closest('.set-row, .card, form');
            statusEl = scope ? scope.querySelector('.save-status') : null;
        }
        let timer = null;

        function setStatus(text, kind) {
            if (!statusEl) return;
            statusEl.textContent = text;
            statusEl.className = 'save-status ' + (kind || '');
        }

        async function save() {
            clearTimeout(timer);
            timer = null;
            const body = new FormData();
            body.append(field, el.value);
            setStatus('Сохраняем…', '');
            try {
                const resp = await fetch(url, {
                    method: 'POST', body, cache: 'no-store',
                    headers: { 'X-Requested-With': 'fetch' }
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.ok) {
                    setStatus('⚠ ' + (data.error || 'Не сохранено'), 'err');
                    return;
                }
                setStatus('Сохранено', 'ok');
            } catch (e) {
                setStatus('⚠ Нет связи с сервером', 'err');
            }
        }

        el.addEventListener('change', save);
        el.addEventListener('input', () => {
            clearTimeout(timer);
            timer = setTimeout(save, 700);
        });
        el.addEventListener('blur', () => { if (timer) save(); });
    });
})();

/* ======================= ТАБЛИЦЫ НА ПЛАНШЕТЕ ======================= */
(function () {
    function wrapTables(root) {
        const scope = root === document ? document.querySelector('main') : root;
        if (!scope) return;
        scope.querySelectorAll('table').forEach((table) => {
            const p = table.parentElement;
            // не создаём второй скролл-контейнер, если таблица уже внутри .tw
            // или локальной обёртки с горизонтальным скроллом (.cats-scroll и т.п.)
            if (p && (p.classList.contains('tw') || /(auto|scroll)/.test(getComputedStyle(p).overflowX))) return;
            const wrap = document.createElement('div');
            wrap.className = 'tw';
            table.parentNode.insertBefore(wrap, table);
            wrap.appendChild(table);
        });
    }
    window.wrapTables = wrapTables;
    wrapTables(document);
})();
/* ======================= ИНДИКАТОР ПОТЕРИ СВЯЗИ (B9) ======================= */
/* SELF-CONTAINED: работает на всех страницах, наследующих base.html.
   Показывает тонкую полоску, только когда браузер сообщает offline;
   в онлайне полоска hidden и не занимает места. Логику автосохранения
   (data-autosave-url) не трогает — это только индикация. */
(function () {
    const strip = document.getElementById('net-strip');
    if (!strip) return;
    const text = document.getElementById('net-strip-text');
    if (!text) return;
    /* текст задаёт Jinja (админка/публичная страница), JS его не хардкодит */
    const offlineText = strip.getAttribute('data-offline-text') || text.textContent;

    let hideTimer = null;

    function clearTimer() {
        if (hideTimer) {
            clearTimeout(hideTimer);
            hideTimer = null;
        }
    }

    function showOffline() {
        clearTimer();
        /* сначала показываем живой регион, потом меняем текст:
           так скринридер получает изменение внутри видимого aria-live */
        strip.hidden = false;
        strip.classList.remove('is-ok');
        text.textContent = offlineText;
    }

    function showRestored() {
        clearTimer();
        strip.hidden = false;
        strip.classList.add('is-ok');
        text.textContent = 'Связь восстановлена';
        hideTimer = setTimeout(function () {
            strip.hidden = true;
            hideTimer = null;
        }, 3500);
    }

    window.addEventListener('offline', showOffline);
    window.addEventListener('online', function () {
        if (navigator.onLine === false) {
            showOffline();
            return;
        }
        /* «Связь восстановлена» — только если до этого полоска висела
           с сообщением об обрыве; иначе просто прячем (без спама). */
        if (!strip.hidden && !strip.classList.contains('is-ok')) {
            showRestored();
        } else {
            clearTimer();
            strip.hidden = true;
        }
    });

    if (navigator.onLine === false) showOffline();
})();
/* На телефоне верхнее меню раздела — одна строка с горизонтальной прокруткой.
   B2: активная вкладка центрируется, а у краёв, где есть скрытые вкладки,
   включается градиентная маска (классы has-fade-left / has-fade-right). */
(function () {
    var MQ = '(max-width: 900px)';

    function updateFade(nav) {
        var max = nav.scrollWidth - nav.clientWidth;
        nav.classList.toggle('has-fade-left', max > 1 && nav.scrollLeft > 1);
        nav.classList.toggle('has-fade-right', max > 1 && nav.scrollLeft < max - 1);
    }

    function centerActiveNav() {
        var narrow = window.matchMedia(MQ).matches;
        document.querySelectorAll('.comp-nav').forEach(function (nav) {
            if (!narrow) {
                nav.classList.remove('has-fade-left', 'has-fade-right');
                return;
            }
            var active = nav.querySelector('a.on');
            if (active) {
                var navRect = nav.getBoundingClientRect();
                var activeRect = active.getBoundingClientRect();
                var target = nav.scrollLeft + (activeRect.left - navRect.left)
                    - (nav.clientWidth - activeRect.width) / 2;
                nav.scrollLeft = Math.max(0, target);
            }
            updateFade(nav);
        });
    }

    // прокрутку делает пользователь — пересчитываем, какие края ещё скрывают вкладки
    document.addEventListener('scroll', function (e) {
        var target = e.target;
        if (target && target.classList && target.classList.contains('comp-nav')) {
            updateFade(target);
        }
    }, true);

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', centerActiveNav);
    } else {
        centerActiveNav();
    }
    window.addEventListener('load', centerActiveNav);
    window.addEventListener('resize', centerActiveNav);
})();
/* Нижние шторки не должны уходить под экранную клавиатуру. */
(function () {
    const selector = '.m-sheet, .cat-sheet, .lap-sheet, .cp-sheet, .num-sheet, .create-heat.mobile-open';
    const vv = window.visualViewport;
    if (!vv) return;
    let sheet = null;
    let frame = 0;

    function apply() {
        if (!sheet) return;
        const keyboard = Math.max(0, window.innerHeight - (vv.height + vv.offsetTop));
        sheet.style.bottom = keyboard + 'px';
        sheet.style.maxHeight = Math.max(280, vv.height - 12) + 'px';
    }
    function schedule() {
        if (!sheet || frame) return;
        frame = requestAnimationFrame(function () {
            frame = 0;
            apply();
        });
    }
    function reset() {
        if (!sheet) return;
        sheet.style.bottom = '';
        sheet.style.maxHeight = '';
        sheet = null;
    }

    document.addEventListener('focusin', function (e) {
        const target = e.target;
        if (!target || !target.closest) return;
        const found = target.closest(selector);
        if (!found) return;
        sheet = found;
        apply();
        schedule();
    });
    document.addEventListener('focusout', function () {
        setTimeout(function () {
            if (!sheet) return;
            if (!document.activeElement || !sheet.contains(document.activeElement)) reset();
        }, 80);
    });
    vv.addEventListener('resize', schedule, { passive: true });
    vv.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule, { passive: true });
    document.addEventListener('visibilitychange', function () {
        if (document.hidden) reset();
    });
})();
/* PWA (D2): service worker регистрируется на всех экранах, а не только на /manual.
   Повторный register('/sw.js') с тем же scope идемпотентен: браузер вернёт уже
   существующую регистрацию и не создаст второй service worker. */
(function () {
    if (!('serviceWorker' in navigator)) return;
    if (window.__chronoSwRegistration) return;
    window.__chronoSwRegistration = true;

    function register() {
        navigator.serviceWorker.register('/sw.js').catch(function (err) {
            console.log('SW error:', err);
        });
    }

    if (document.readyState === 'complete') {
        register();
    } else {
        window.addEventListener('load', register);
    }
})();
/* E4: динамические статусы — live-регионы для скринридеров.
   .save-status задаётся в разных шаблонах (настройки, категории, круги),
   #offline-msg — в manual.html; поэтому атрибут ставим здесь, один раз. */
(function () {
    const nodes = document.querySelectorAll('.save-status, #offline-msg');
    for (let i = 0; i < nodes.length; i++) {
        if (!nodes[i].hasAttribute('aria-live')) {
            nodes[i].setAttribute('aria-live', 'polite');
        }
    }
})();

