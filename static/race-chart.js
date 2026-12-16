/* График гонки на странице результатов.
 *
 * E4: live-смена цели (старт/категория) полностью переинициализирует график:
 * сбрасываются серии, подписи, режим, выбранная вкладка и кэш, затем данные
 * загружаются заново для новой цели. Публичный API:
 *     window.RaceChart.reset(target)   — сброс + загрузка новой цели;
 *     window.RaceChart.destroy()       — снять обработчики, очистить график;
 *     window.RaceChart.init(target)    — создать контроллер заново.
 *
 * PERF-10: данные и отрисовка запускаются только когда карточка графика
 * появилась в вьюпорте (IntersectionObserver), иначе первый экран не грузит
 * график. PERF-11: не более MAX_SERIES серий на категорию; сервер уже режет
 * выборку, клиент дополнительно страхует форму JSON.
 */
(function () {
    'use strict';

    const MAX_SERIES = 30;                 // PERF-11: лимит серий на категорию
    const POLL_MS = 10000;                 // автообновление графика
    const COLORS = ['#2563eb','#dc2626','#16a34a','#d97706','#7c3aed','#0891b2','#db2777','#65a30d','#ea580c','#4f46e5','#0d9488','#9333ea'];
    const SHADES = [0, 0.28, -0.22, 0.45, -0.35, 0.15, -0.12, 0.55, -0.45, 0.35, -0.3];

    function hexToRgb(h) { h = h.replace('#', ''); return [parseInt(h.slice(0,2),16),parseInt(h.slice(2,4),16),parseInt(h.slice(4,6),16)]; }
    function mix(hex, target, amount) {
        const a = hexToRgb(hex), b = hexToRgb(target);
        return '#' + a.map((v,i) => Math.round(v + (b[i]-v)*amount).toString(16).padStart(2,'0')).join('');
    }
    function shade(hex, amount) { return amount >= 0 ? mix(hex, '#ffffff', amount) : mix(hex, '#000000', -amount); }
    function textOn(hex) {
        const [r, g, b] = hexToRgb(hex);
        return (0.299*r + 0.587*g + 0.114*b) > 150 ? '#111827' : '#ffffff';
    }
    function fmt(s) {
        if (s == null) return '—';
        const m = Math.floor(s / 60), sec = Math.round(s % 60);
        return m + ':' + String(sec).padStart(2, '0');
    }
    function shortName(n) {
        const parts = (n || '').replace(/\(.*?\)/g, '').replace(/\s[МЖ]\s*$/,'').trim().split(/\s+/);
        return parts[0] + (parts[1] ? ' ' + parts[1][0] + '.' : '');
    }
    function svgEl(tag, attrs, text) {
        const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
        Object.entries(attrs || {}).forEach(([k,v]) => el.setAttribute(k, v));
        if (text !== undefined) el.textContent = text;
        return el;
    }
    function quantile(sorted, p) { return sorted[Math.floor((sorted.length - 1) * p)]; }
    function robustCut(values) {
        const s = values.filter(v => v != null).sort((a,b) => a - b);
        if (s.length < 5) return Infinity;
        const q1 = quantile(s, 0.25), q3 = quantile(s, 0.75);
        return q3 + 1.5 * (q3 - q1);
    }
    function drawEndLabels(svg, items, H, xMax) {
        if (!items.length || items.length > 3) return;
        items.sort((a,b) => a.y - b.y);
        let prev = -1e9;
        items.forEach(it => { it.y = Math.max(it.y, prev + 14); prev = it.y; });
        const overflow = items.length ? items[items.length - 1].y - (H - 18) : 0;
        if (overflow > 0) items.forEach(it => { it.y -= overflow; });
        items.forEach(it => svg.appendChild(svgEl('text', {x: it.x + 10, y: it.y + 4, 'font-size': 12, fill: it.color, 'font-weight': 700}, it.text)));
    }

    function createChart(root, initialTarget) {
        const svg = root.querySelector('#race-chart-svg');
        const meta = root.querySelector('#race-chart-meta');
        const legend = root.querySelector('#race-chart-legend');
        const note = root.querySelector('#race-chart-note');
        const outlierBox = root.querySelector('#race-chart-outliers');
        if (!svg) return null;

        const initialRobustChk = root.querySelector('#race-chart-robust');
        const initialRobust = initialRobustChk ? !!initialRobustChk.checked : false;

        let data = null;
        let target = initialTarget == null ? '' : String(initialTarget);
        let mode = 'all';
        let tab = 'gap';
        let triMode = 'total';       // триатлон: суммарный итог / по этапу
        let robust = initialRobust;
        let robustTouched = false;
        let started = false;          // карточка уже была в зоне видимости
        let destroyed = false;
        let generation = 0;
        let inflightController = null;
        let pollTimer = null;
        let io = null;

        function defaultRobust() { return initialRobust; }

        function cats() { return mode === 'all' ? data.categories : [data.categories[+mode]]; }
        function allRows() {
            const out = [];
            cats().forEach(c => c.rows.forEach(r => out.push({...r, cat: c.name, laps: c.laps})));
            return out;
        }
        function maxLaps() { return Math.max(...cats().map(c => c.laps)); }
        function gapLabels(n) {
            return ['Старт', ...Array.from({length:n}, (_,i) => (i === n-1 && mode !== 'all') ? 'Финиш' : 'Круг ' + (i+1))];
        }
        function triLabels() {
            return (data && data.triathlon && Array.isArray(data.stage_labels)) ? data.stage_labels : null;
        }
        function stageDurations(split) {
            let prev = 0;
            const out = [];
            (split || []).forEach(v => {
                if (v == null) { out.push(null); return; }
                out.push(v - prev);
                prev = v;
            });
            return out;
        }
        function lapLabels(n) {
            const tri = triLabels();
            if (tri) return tri.slice(0, n);
            return Array.from({length:n}, (_,i) => 'Круг ' + (i+1));
        }
        function pointDefs(hasMarks) {
            const tri = triLabels();
            const cps = (hasMarks && !tri) ? (data.checkpoints || []) : [];
            const n = maxLaps();
            const defs = [{key:'start', label:'Старт', short:'Старт', x:0}];
            for (let lap = 1; lap <= n; lap++) {
                cps.forEach((cp, idx) => {
                    const pct = Number(cp.relative_pct);
                    const frac = (isFinite(pct) && pct > 0 && pct < 100) ? pct / 100 : (idx + 1) / (cps.length + 1);
                    defs.push({key:'l' + lap + 'c' + cp.id, label: cp.name + ' · К' + lap,
                               short: cp.name, x: ((lap - 1) + frac) / n, cp: cp});
                });
                const triLabel = tri ? (tri[lap - 1] || ('Э' + lap)) : null;
                defs.push({key:'l' + lap + 'f',
                           label: triLabel || ((lap === n && mode !== 'all') ? 'Финиш' : 'Круг ' + lap),
                           short: triLabel || ((lap === n && mode !== 'all') ? 'Финиш' : 'К' + lap),
                           x: lap / n});
            }
            return defs;
        }
        function rowsColor(rows) {
            return rows.map(r => {
                const ci = Math.max(0, data.categories.findIndex(c => c.name === r.cat));
                const base = COLORS[ci % COLORS.length];
                const cat = data.categories[ci];
                const pIdx = cat ? Math.max(0, cat.rows.findIndex(x => x.number === r.number && x.name === r.name)) : 0;
                return {...r, color: shade(base, SHADES[pIdx % SHADES.length])};
            });
        }
        function renderLegend(rows) {
            legend.innerHTML = '';
            if (mode === 'all') {
                data.categories.forEach((c, i) => {
                    const sp = document.createElement('span');
                    sp.innerHTML = '<i class="rc-dot" style="background:' + COLORS[i % COLORS.length] + '"></i> ' + c.name;
                    legend.appendChild(sp);
                });
                const hint = document.createElement('span');
                hint.style.marginLeft = 'auto';
                hint.style.color = 'var(--text-4)';
                hint.textContent = 'цвет категории, оттенки — участники';
                legend.appendChild(hint);
                rows.slice(0, 16).forEach(r => {
                    const sp = document.createElement('span');
                    sp.innerHTML = '<i class="rc-dot" style="background:' + r.color + '"></i> №' + r.number + ' ' + shortName(r.name);
                    legend.appendChild(sp);
                });
                return;
            }
            rows.forEach(r => {
                const sp = document.createElement('span');
                sp.innerHTML = '<i class="rc-dot" style="background:' + r.color + '"></i> №' + r.number + ' ' + shortName(r.name);
                legend.appendChild(sp);
            });
        }
        function applyRobust(rows, valsOf) {
            if (!robust) return {rows, hidden: []};
            const values = rows.flatMap(r => valsOf(r).filter(v => v != null));
            const cut = robustCut(values);
            if (!isFinite(cut)) return {rows, hidden: []};
            const hidden = rows.filter(r => Math.max(...valsOf(r).filter(v => v != null)) > cut);
            return {rows: rows.filter(r => hidden.indexOf(r) < 0), hidden};
        }
        function showOutliers(hidden) {
            if (!hidden.length) { outlierBox.style.display = 'none'; outlierBox.innerHTML = ''; return; }
            outlierBox.style.display = 'block';
            outlierBox.innerHTML = '<b>Вне шкалы (' + hidden.length + '):</b> ' +
                hidden.map(r => '№' + r.number + ' ' + shortName(r.name) + ' — ' + fmt(Math.max(...r.vals.filter(v => v != null)))).join(' · ') +
                ' <span style="opacity:.8">— снимите «Убирать выбросы», чтобы увидеть полностью</span>';
        }

        function gapData() {
            let all = rowsColor(allRows());
            if (data.triathlon && triMode === 'stage') {
                all = all.map(r => Object.assign({}, r, {split: stageDurations(r.split)}));
            }
            const hasMarks = all.some(r => (r.splits || []).length > 0);
            const defs = pointDefs(hasMarks);
            all.forEach(r => {
                const times = {start: 0};
                (r.splits || []).forEach(m => { times['l' + m.lap + 'c' + m.checkpoint_id] = m.time; });
                r.split.forEach((t, i) => { if (t != null) times['l' + (i + 1) + 'f'] = t; });
                r._times = times;
            });
            all.forEach(r => {
                r.vals = defs.map(d => {
                    const t = r._times[d.key];
                    if (t == null) return null;
                    const leader = Math.min(...all.map(x => x._times[d.key]).filter(v => v != null));
                    return t - leader;
                });
            });
            const filtered = applyRobust(all, r => r.vals);
            return {rows: filtered.rows, hidden: filtered.hidden, defs};
        }
        function renderGap() {
            const {rows, hidden, defs} = gapData();
            const W = 980, H = 420, L = 58, R = 150, T = 24, B = 54;
            svg.innerHTML = '';
            const all = rows.flatMap(r => r.vals).filter(v => v != null);
            const max = Math.max(10, Math.max(...all) * 1.12);
            const xs = d => L + (d.x * (W - L - R));
            const ys = v => T + ((v / max) * (H - T - B));
            for (let i = 0; i <= 4; i++) {
                const v = max * i / 4, y = ys(v);
                svg.appendChild(svgEl('line', {x1:L, x2:W-R, y1:y, y2:y, class:'rc-grid-line'}));
                svg.appendChild(svgEl('text', {x:L-10, y:y+4, 'text-anchor':'end', 'font-size':11, class:'rc-axis-muted'}, Math.round(v) + ' с'));
            }
            const rotate = defs.length > 7;
            defs.forEach(d => {
                const x = xs(d);
                const txt = svgEl('text', {x:x, y:H-16, 'text-anchor': rotate ? 'end' : 'middle', 'font-size':10, class:'rc-axis-text'},
                                   d.short || d.label);
                if (rotate) txt.setAttribute('transform', 'rotate(-35 ' + x + ' ' + (H-16) + ')');
                svg.appendChild(txt);
            });
            const endLabels = [];
            rows.forEach(r => {
                // Пропущенная отсечка не должна обрывать всю линию:
                // строим точки по всем непустым значениям, пропуски просто не рисуем.
                const pts = [];
                r.vals.forEach((v, i) => {
                    if (v != null) pts.push([xs(defs[i]), ys(v), v]);
                });
                if (pts.length < 2) return;
                svg.appendChild(svgEl('polyline', {points: pts.map(p => p[0] + ',' + p[1]).join(' '), fill:'none', stroke:r.color, 'stroke-width':2.2, 'stroke-linejoin':'round', 'stroke-linecap':'round'}));
                pts.forEach(([x,y,v], i) => {
                    const c = svgEl('circle', {cx:x, cy:y, r:4, class:'rc-chart-point', stroke:r.color, 'stroke-width':2});
                    c.appendChild(svgEl('title', {}, '№' + r.number + ' ' + r.name + ' · ' + (i === pts.length-1 ? 'финиш' : defs[i].label) + ': ' + (v === 0 ? 'лидер' : '+' + fmt(v))));
                    svg.appendChild(c);
                });
                if (rows.length <= 8) {
                    const last = pts[pts.length - 1];
                    endLabels.push({x:last[0], y:last[1], color:r.color, text:'№' + r.number + ' ' + shortName(r.name)});
                }
            });
            drawEndLabels(svg, endLabels, H);
            meta.textContent = data.title + (mode === 'all' ? ' · общий старт' : ' · ' + cats()[0].name) +
                ' · участников: ' + rows.length + ' · категорий: ' + cats().length +
                (defs.length > 1 && defs.some(d => d.cp) ? ' · отсечек: ' + (data.checkpoints || []).length : '');
            note.textContent = 'Y — секунды отставания от лучшего времени на этой точке. 0 сверху. Последняя точка — финиш участника.' + (mode === 'all' ? ' Цвет — категория, оттенки — участники.' : '');
            if (data.hidden_rows) note.textContent += ' Показано ' + Math.max(0, rows.length) + ' из ' + (rows.length + data.hidden_rows) + ' участников графика.';
            showOutliers(hidden);
            renderLegend(rows);
        }

        function lapsData() {
            const rows = rowsColor(allRows());
            rows.forEach(r => {
                r.vals = [];
                if (data.triathlon && triMode === 'stage') {
                    for (let i = 0; i < r.split.length; i++) {
                        if (r.split[i] == null) break;
                        r.vals.push(r.split[i]);
                    }
                    return;
                }
                for (let i = 0; i < r.split.length; i++) {
                    if (r.split[i] == null) break;
                    r.vals.push(i === 0 ? r.split[i] : r.split[i] - r.split[i-1]);
                }
            });
            const filtered = applyRobust(rows, r => r.vals);
            return {rows: filtered.rows, hidden: filtered.hidden};
        }
        function renderLaps() {
            const {rows, hidden} = lapsData(), n = maxLaps(), labs = lapLabels(n);
            const W = 980, H = 420, L = 58, R = 150, T = 24, B = 44;
            svg.innerHTML = '';
            const vals = rows.flatMap(r => r.vals).filter(v => v != null);
            const lo = Math.min(...vals), hi = Math.max(...vals);
            const pad = Math.max(2, (hi - lo) * 0.08);
            const min = Math.max(0, lo - pad), max = hi + pad;
            const xs = i => L + (i * (W - L - R) / Math.max(1, labs.length - 1));
            const ys = v => T + (((v - min) / (max - min)) * (H - T - B));
            for (let i = 0; i <= 4; i++) {
                const v = min + (max - min) * i / 4, y = ys(v);
                svg.appendChild(svgEl('line', {x1:L, x2:W-R, y1:y, y2:y, class:'rc-grid-line'}));
                svg.appendChild(svgEl('text', {x:L-10, y:y+4, 'text-anchor':'end', 'font-size':11, class:'rc-axis-muted'}, fmt(Math.round(v))));
            }
            labs.forEach((l, i) => svg.appendChild(svgEl('text', {x:xs(i), y:H-14, 'text-anchor':'middle', 'font-size':11, class:'rc-axis-text'}, l)));
            const endLabels = [];
            rows.forEach(r => {
                const pts = r.vals.map((v, i) => [xs(i), ys(v), v]);
                if (pts.length < 2) return;
                svg.appendChild(svgEl('polyline', {points: pts.map(p => p[0] + ',' + p[1]).join(' '), fill:'none', stroke:r.color, 'stroke-width':2.2}));
                pts.forEach(([x,y,v], i) => {
                    const c = svgEl('circle', {cx:x, cy:y, r:4, class:'rc-chart-point', stroke:r.color, 'stroke-width':2});
                    c.appendChild(svgEl('title', {}, '№' + r.number + ' ' + r.name + ' · Круг ' + (i+1) + ': ' + fmt(v)));
                    svg.appendChild(c);
                });
                if (rows.length <= 8) {
                    const last = pts[pts.length - 1];
                    endLabels.push({x:last[0], y:last[1], color:r.color, text:'№' + r.number + ' ' + shortName(r.name)});
                }
            });
            drawEndLabels(svg, endLabels, H);
            meta.textContent = 'Время кругов · ' + data.title + (mode === 'all' ? ' · общий старт' : ' · ' + cats()[0].name) +
                ' · участников: ' + rows.length;
            note.textContent = 'Точка — время круга, а не момент старта. Первая точка — круг 1; все участники стартовали вместе.';
            if (data.hidden_rows) note.textContent += ' Показано ' + Math.max(0, rows.length) + ' из ' + (rows.length + data.hidden_rows) + ' участников графика.';
            showOutliers(hidden);
            renderLegend(rows);
        }

        function renderFinish() {
            const rows = rowsColor(allRows());
            const diffDist = new Set(rows.map(r => r.split.length)).size > 1;
            svg.innerHTML = '';
            if (diffDist) {
                const finished = rows.filter(r => r.split[r.split.length-1] != null)
                    .sort((a,b) => a.split[a.split.length-1] - b.split[b.split.length-1]);
                const W = 980, H = 420, L = 58, R = 170, T = 24, B = 44;
                const max = Math.max(...finished.map(r => r.split[r.split.length-1])) * 1.05;
                const ys = i => T + (i * (H - T - B) / Math.max(1, finished.length - 1));
                finished.forEach((r, i) => {
                    const y = ys(i), fin = r.split[r.split.length-1];
                    svg.appendChild(svgEl('text', {x:L-10, y:y+4, 'text-anchor':'end', 'font-size':11, class:'rc-axis-text'}, '№' + r.number));
                    svg.appendChild(svgEl('rect', {x:L, y:y-9, width:W-L-R, height:18, rx:9, class:'rc-chart-track'}));
                    const barW = Math.max(2, (fin/max)*(W-L-R));
                    svg.appendChild(svgEl('rect', {x:L, y:y-9, width:barW, height:18, rx:9, fill:r.color}));
                    const inside = barW > 120;
                    const nameAttrs = {x:inside ? L+8 : L+barW+8, y:y+4, 'font-size':12, 'font-weight':700};
                    if (inside) nameAttrs.fill = textOn(r.color); else nameAttrs.class = 'rc-chart-value';
                    svg.appendChild(svgEl('text', nameAttrs, shortName(r.name) + ' · ' + r.split.length + ' кр.'));
                    svg.appendChild(svgEl('text', {x:W-R, y:y+4, 'text-anchor':'end', 'font-size':12, 'font-weight':700, class:'rc-chart-value'}, fmt(fin)));
                });
                meta.textContent = 'Финиш · ' + data.title + ' · общий старт · разные дистанции';
                note.textContent = 'В общем старте категории едут разное число кругов — показано время финиша и дистанция.';
                if (data.hidden_rows) note.textContent += ' Показано ' + Math.max(0, rows.length) + ' из ' + (rows.length + data.hidden_rows) + ' участников графика.';
                renderLegend(finished);
            } else {
                const n = maxLaps();
                const leader = Math.min(...rows.map(r => r.split[n-1] != null ? r.split[n-1] : 1e9));
                rows.forEach(r => { r.gap = (r.split[r.split.length-1] || leader) - leader; });
                rows.sort((a,b) => a.gap - b.gap);
                const W = 980, L = 58, R = 170, T = 24, B = 44;
                const max = Math.max(10, ...rows.map(r => r.gap)) * 1.1;
                const ys = i => T + (i * (420 - T - B) / Math.max(1, rows.length - 1));
                rows.forEach((r, i) => {
                    const y = ys(i);
                    svg.appendChild(svgEl('text', {x:L-10, y:y+4, 'text-anchor':'end', 'font-size':11, class:'rc-axis-text'}, '№' + r.number));
                    svg.appendChild(svgEl('rect', {x:L, y:y-9, width:W-L-R, height:18, rx:9, class:'rc-chart-track'}));
                    const barW = Math.max(2, (r.gap/max)*(W-L-R));
                    svg.appendChild(svgEl('rect', {x:L, y:y-9, width:barW, height:18, rx:9, fill:r.color}));
                    const inside = barW > 120;
                    const nameAttrs = {x:inside ? L+8 : L+barW+8, y:y+4, 'font-size':12, 'font-weight':700};
                    if (inside) nameAttrs.fill = textOn(r.color); else nameAttrs.class = 'rc-chart-value';
                    svg.appendChild(svgEl('text', nameAttrs, shortName(r.name)));
                    svg.appendChild(svgEl('text', {x:W-R, y:y+4, 'text-anchor':'end', 'font-size':12, 'font-weight':700, class:'rc-chart-value'}, r.gap ? ('+' + fmt(r.gap)) : 'лидер'));
                });
                meta.textContent = 'Финиш · ' + data.title + (mode === 'all' ? ' · общий старт' : ' · ' + cats()[0].name);
                note.textContent = 'Итоговое отставание от победителя.';
                if (data.hidden_rows) note.textContent += ' Показано ' + Math.max(0, rows.length) + ' из ' + (rows.length + data.hidden_rows) + ' участников графика.';
                renderLegend(rows);
            }
        }
        function render() {
            if (!data) return;
            syncModeControl();
            if (!data.categories || !data.categories.length) {
                clearView();
                if (meta && data.title) meta.textContent = data.title;
                if (note) note.textContent = 'Нет данных для графика по выбранной цели.';
                return;
            }
            if (tab === 'gap') renderGap(); else if (tab === 'laps') renderLaps(); else renderFinish();
        }

        /* ----- управление режимом просмотра и вкладками ----- */
        let modeSignature = null;
        function syncModeControl() {
            const list = (data && data.categories) || [];
            const controls = root.querySelector('.rc-controls');
            let sel = root.querySelector('#race-chart-mode');
            if (list.length > 1) {
                if (!sel && controls) {
                    sel = document.createElement('select');
                    sel.id = 'race-chart-mode';
                    sel.setAttribute('aria-label', 'Просмотр');
                    controls.insertBefore(sel, controls.firstChild);
                }
                if (sel) {
                    const sig = list.map(c => c.name).join('\u0001');
                    // Не перестраиваем открытый список на каждом опросе 10 с.
                    if (sig !== modeSignature || !sel.options.length) {
                        sel.innerHTML = '';
                        const all = document.createElement('option');
                        all.value = 'all';
                        all.textContent = 'Общий старт (все категории)';
                        sel.appendChild(all);
                        list.forEach((c, i) => {
                            const o = document.createElement('option');
                            o.value = String(i);
                            o.textContent = c.name;
                            sel.appendChild(o);
                        });
                        modeSignature = sig;
                    }
                    sel.hidden = false;
                    if (mode !== 'all' && !list[+mode]) mode = 'all';
                    sel.value = mode;
                }
            } else {
                if (sel) { sel.innerHTML = ''; sel.hidden = true; }
                modeSignature = null;
                mode = list.length ? '0' : 'all';
            }
        }

        function resetViewState() {
            mode = 'all';
            tab = 'gap';
            triMode = 'total';
            robustTouched = false;
            robust = defaultRobust();
            const chk = root.querySelector('#race-chart-robust');
            if (chk) chk.checked = robust;
            const triSel = root.querySelector('#race-chart-tri-mode');
            if (triSel) triSel.value = triMode;
            root.querySelectorAll('.rc-tab').forEach(b => b.classList.toggle('on', b.dataset.tab === 'gap'));
        }

        function clearView() {
            if (svg) svg.innerHTML = '';
            if (legend) legend.innerHTML = '';
            if (meta) meta.textContent = '';
            if (note) note.textContent = '';
            if (outlierBox) { outlierBox.style.display = 'none'; outlierBox.innerHTML = ''; }
        }

        function applyData(next) {
            const source = (next && next.categories) || [];
            let extraHidden = 0;
            const categories = source.map(function (c) {
                const rows = (c.rows || []).map(function (r) {
                    return Object.assign({}, r, {
                        split: Array.isArray(r.split) ? r.split.slice() : [],
                        splits: Array.isArray(r.splits) ? r.splits.slice() : []
                    });
                });
                if (rows.length > MAX_SERIES) extraHidden += rows.length - MAX_SERIES;
                return Object.assign({}, c, {rows: rows.slice(0, MAX_SERIES)});
            });
            data = Object.assign({}, next, {
                categories: categories,
                checkpoints: (next && next.checkpoints) || [],
                hidden_rows: (Number(next && next.hidden_rows) || 0) + extraHidden
            });
        }

        function resetStateForData() {
            resetViewState();
            if (data && data.categories && data.categories.length > 1) mode = 'all';
            else if (data && data.categories && data.categories.length) mode = '0';
        }

        async function load(options) {
            const resetState = !!(options && options.resetState);
            if (destroyed) return;
            if (!target) {
                data = null;
                clearView();
                if (note) note.textContent = 'Выберите старт или категорию для графика.';
                return;
            }
            if (!window.RACE_CHART_API) {
                if (note) note.textContent = 'Не удалось загрузить график. Таблица результатов доступна ниже.';
                return;
            }
            const gen = ++generation;
            if (inflightController) { try { inflightController.abort(); } catch (e) {} }
            const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
            inflightController = ctrl;

            const q = new URLSearchParams(window.RACE_CHART_QUERY || {});
            q.set('target', target);
            try {
                const fetchOpts = {cache: 'no-store', credentials: 'same-origin'};
                if (ctrl) fetchOpts.signal = ctrl.signal;
                const resp = await fetch(window.RACE_CHART_API + '?' + q.toString(), fetchOpts);
                if (!resp.ok) throw new Error('chart ' + resp.status);
                const next = await resp.json();
                if (destroyed || gen !== generation) return;
                if (!next || !Array.isArray(next.categories)) throw new Error('bad chart payload');
                applyData(next);
                if (resetState) resetStateForData();
                started = true;
                render();
            } catch (err) {
                if (destroyed || gen !== generation) return;
                if (err && err.name === 'AbortError') return;
                // Ошибка графика не блокирует таблицу: она уже отрисована.
                if (!data) {
                    clearView();
                    if (note) note.textContent = 'Не удалось загрузить график. Таблица результатов доступна ниже.';
                }
            } finally {
                if (gen === generation) inflightController = null;
            }
        }

        function start() {
            if (started || destroyed) return;
            if (!('IntersectionObserver' in window)) {
                started = true;
                load({resetState: true});
                return;
            }
            io = new IntersectionObserver(function (entries) {
                if (destroyed) return;
                for (const entry of entries) {
                    if (entry.isIntersecting) {
                        if (!started) {
                            started = true;
                            load({resetState: true});
                        }
                        break;
                    }
                }
            }, {rootMargin: '200px 0px'});
            io.observe(root);
        }

        function reset(nextTarget) {
            if (destroyed) return;
            target = (nextTarget == null) ? target : String(nextTarget);
            if (window.RACE_CHART_QUERY) window.RACE_CHART_QUERY.target = target;
            generation++;
            if (inflightController) {
                try { inflightController.abort(); } catch (e) {}
                inflightController = null;
            }
            data = null;
            resetViewState();
            syncModeControl();
            clearView();
            if (!target) {
                if (note) note.textContent = 'Выберите старт или категорию для графика.';
                return;
            }
            if (started) load({resetState: true});
        }

        function destroy() {
            if (destroyed) return;
            destroyed = true;
            generation++;
            if (inflightController) {
                try { inflightController.abort(); } catch (e) {}
                inflightController = null;
            }
            if (io) { io.disconnect(); io = null; }
            if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
            root.removeEventListener('change', onRootChange);
            root.removeEventListener('click', onRootClick);
            window.removeEventListener('beforeprint', onBeforePrint);
            clearView();
            data = null;
        }

        function onRootChange(e) {
            const t = e.target;
            if (!t) return;
            if (t.id === 'race-chart-mode') {
                mode = t.value;
                if (!robustTouched) {
                    robust = defaultRobust();
                    const chk = root.querySelector('#race-chart-robust');
                    if (chk) chk.checked = robust;
                }
                render();
            } else if (t.id === 'race-chart-tri-mode') {
                triMode = t.value === 'stage' ? 'stage' : 'total';
                render();
            } else if (t.id === 'race-chart-robust') {
                robustTouched = true;
                robust = !!t.checked;
                render();
            }
        }

        function onRootClick(e) {
            const b = e.target && e.target.closest ? e.target.closest('.rc-tab') : null;
            if (!b || !root.contains(b)) return;
            e.preventDefault();
            tab = b.dataset.tab || 'gap';
            root.querySelectorAll('.rc-tab').forEach(x => x.classList.toggle('on', x === b));
            render();
        }

        function onBeforePrint() {
            if (destroyed) return;
            /* Печать: график не должен оказаться пустым из-за ленивой загрузки. */
            if (!started) {
                started = true;
                load({resetState: true});
            } else if (data) {
                render();
            }
        }

        root.addEventListener('change', onRootChange);
        root.addEventListener('click', onRootClick);
        window.addEventListener('beforeprint', onBeforePrint);

        pollTimer = setInterval(function () {
            if (destroyed || document.hidden || !started) return;
            if (inflightController) return;
            load({resetState: false});
        }, POLL_MS);

        return {
            root: root,
            reset: reset,
            destroy: destroy,
            start: start,
            startNow: function () { started = true; load({resetState: true}); },
            refresh: function () { load({resetState: false}); },
            getTarget: function () { return target; }
        };
    }

    let instance = null;

    function chartRoot() { return document.getElementById('race-chart'); }

    function queryTarget() {
        const q = window.RACE_CHART_QUERY || {};
        return q.target == null ? '' : String(q.target);
    }

    function init(target, options) {
        const root = chartRoot();
        if (!root) return null;
        if (instance) { instance.destroy(); instance = null; }
        const value = (target === undefined || target === null) ? queryTarget() : String(target);
        instance = createChart(root, value);
        if (!instance) return null;
        if (window.RACE_CHART_QUERY) window.RACE_CHART_QUERY.target = value;
        /* Наблюдатель ставим всегда: если цель появится позже (live-фильтр),
           reset() загрузит данные, как только карточка станет видимой. */
        if (options && options.lazy === false) {
            if (value) instance.startNow();
        } else {
            instance.start();
        }
        return instance;
    }

    window.RaceChart = {
        init: init,
        reset: function (target) {
            if (!instance) return init(target);
            instance.reset(target);
            return instance;
        },
        destroy: function () {
            if (instance) instance.destroy();
            instance = null;
        },
        refresh: function () {
            if (!instance) return init();
            instance.refresh();
            return instance;
        },
        get target() {
            return instance ? instance.getTarget() : queryTarget();
        }
    };

    function boot() {
        if (!instance && chartRoot()) init();
    }
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot, {once: true});
    } else {
        boot();
    }
})();
