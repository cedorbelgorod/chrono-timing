# -*- coding: utf-8 -*-
"""Результаты и протоколы: данные страниц, погода, публичные разделы."""
from datetime import datetime
import hashlib, json, os, threading, time
from flask import make_response, render_template, request, url_for
from chrono.catalog import (_scalar, _to_float)
from chrono.db import (_comp_db_path, _db_key, _get_competition, _registry_find)
from chrono.settings import PROTOCOL_DEFAULTS, _comp_format, get_cached_setting, set_cached_setting
from chrono.timing import (
    _build_heat_view, _build_results_detail, _count_races, _heat_participant_counts,
    _load_laps_by_race, _load_penalties_by_comp, _load_splits_by_race, _predict_race,
    _triathlon_cell_seconds, _triathlon_stage_columns, prepare_race,
)
from chrono import triathlon
from chrono.utils import (_fmt_eta_10, _speed_kmh, format_secs)
from chrono.checkpoints import checkpoint_eta
from chrono.penalties import has_penalties

def _public_competition(slug):
    """Соревнование для публичной страницы: None, если скрыто/архив/нет базы."""
    entry = _registry_find(slug)
    if not entry or entry.get('hidden') or entry.get('archived'):
        return None
    path = _comp_db_path(entry)
    if not os.path.exists(path):
        return None
    return entry

WMO_RU = {
    0: 'Ясно', 1: 'Малооблачно', 2: 'Переменная облачность', 3: 'Пасмурно',
    45: 'Туман', 48: 'Изморозь',
    51: 'Слабая морось', 53: 'Морось', 55: 'Сильная морось',
    56: 'Ледяная морось', 57: 'Сильная ледяная морось',
    61: 'Слабый дождь', 63: 'Дождь', 65: 'Сильный дождь',
    66: 'Ледяной дождь', 67: 'Сильный ледяной дождь',
    71: 'Слабый снег', 73: 'Снег', 75: 'Сильный снег', 77: 'Снежная крупа',
    80: 'Слабый ливень', 81: 'Ливень', 82: 'Сильный ливень',
    85: 'Снежный ливень', 86: 'Сильный снежный ливень',
    95: 'Гроза', 96: 'Гроза с градом', 99: 'Сильная гроза с градом',
}

def _base_url():
    """Базовый URL сайта (с учётом CHRONO_PUBLIC_URL)."""
    return (os.environ.get('CHRONO_PUBLIC_URL') or request.url_root).rstrip('/')

def _save_proto_settings(conn):
    """Сохраняет все поля протокола, пришедшие в форме."""
    for k in PROTOCOL_DEFAULTS:
        if k in request.form:
            set_cached_setting(conn, k, (request.form.get(k) or '').strip())

def _prepare_results_data(conn, cid, target, competition=None):
    """Данные страницы результатов: «шапка» одним запросом + пакетные круги/штрафы.

    competition можно передать, если вызывающий уже получил его (страница
    результатов знает cid) — тогда не делаем лишний SELECT.
    """
    if competition is None:
        competition = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
    if not competition:
        return None, [], [], [], {}, None, None
    # Старты и категории (вместе со связями категория → старт) — один запрос.
    selector_rows = conn.execute('''
        SELECT 'heat' AS kind, h.id AS id, h.heat_number AS heat_number,
               h.name AS name, h.status AS status, h.format AS format,
               NULL AS category_id, NULL AS heat_id, NULL AS sort_order
        FROM heats h
        WHERE h.competition_id = ? AND h.status IN ('running','finished')
        UNION ALL
        SELECT 'cat', c.id, NULL, c.name, NULL, NULL, c.id, h.id,
               COALESCE(c.sort_order, c.id)
        FROM categories c
        JOIN heat_categories hc ON hc.category_id = c.id
        JOIN heats h ON h.id = hc.heat_id
        WHERE c.competition_id = ? AND h.status IN ('running','finished')
    ''', (cid, cid)).fetchall()
    heats, cat_items, cat_heats = [], {}, {}
    for row in selector_rows:
        if row['kind'] == 'heat':
            heats.append({'id': row['id'], 'heat_number': row['heat_number'],
                          'name': row['name'], 'status': row['status'],
                          'format': row['format']})
        else:
            cat_id = row['category_id']
            cat = cat_items.get(cat_id)
            if cat is None:
                cat = {'id': cat_id, 'name': row['name'],
                       'sort_order': row['sort_order']}
                cat_items[cat_id] = cat
            cat_heats.setdefault(cat_id, []).append(row['heat_id'])
    heats.sort(key=lambda h: (h['heat_number'] is None, h['heat_number'] or 0))
    categories = [{'id': c['id'], 'name': c['name']}
                  for c in sorted(cat_items.values(),
                                  key=lambda c: (c['sort_order'], c['name']))]
    heats_by_id = {h['id']: h for h in heats}
    details, info, selected_heat_id, selected_cat_id = [], {}, None, None

    if target.startswith('heat:'):
        try: selected_heat_id = int(target.split(':', 1)[1])
        except (TypeError, ValueError): pass
        h = heats_by_id.get(selected_heat_id)
        if h is not None:
            penalties_map, has_pen = _load_penalties_by_comp(conn, cid)
            details = _build_results_detail(conn, h['id'], heat_row=h,
                                            penalties_map=penalties_map)
            info = {'mode': 'heat', 'heat': dict(h),
                    'has_penalties': has_pen}
    elif target.startswith('cat:'):
        try: selected_cat_id = int(target.split(':', 1)[1])
        except (TypeError, ValueError): pass
        if selected_cat_id:
            # C9: категория может быть в нескольких стартах (разделение группы) —
            # объединяем все её running/finished старты, а не только последний.
            hids = sorted(cat_heats.get(selected_cat_id) or [])
            if hids:
                penalties_map, has_pen = _load_penalties_by_comp(conn, cid)
                h = heats_by_id.get(hids[-1])
                cat = cat_items.get(selected_cat_id)
                details = _build_results_detail(conn, hids, cat_filter_id=selected_cat_id,
                                                heat_row=heats_by_id.get(hids[0]),
                                                penalties_map=penalties_map)
                info = {'mode': 'category',
                        'heat': dict(h) if h is not None else None,
                        'category': dict(cat) if cat is not None else None,
                        'has_penalties': has_pen}
    return competition, heats, categories, details, info, selected_heat_id, selected_cat_id

def _build_chart_data(conn, details, info):
    """Данные для графика гонки: круги, отсечки и накопленные времена.

    Для триатлона точки графика — границы этапов/транзитов (накопленный итог),
    а не круги: форма JSON single при этом не меняется.
    """
    max_series = 30
    hidden_rows = 0
    heat = (info or {}).get('heat') or {}
    heat_id = heat.get('id')
    checkpoints = []
    if heat_id:
        checkpoints = [dict(r) for r in conn.execute(
            'SELECT c.id, c.name, c.sort_order, c.relative_pct FROM checkpoints c '
            'JOIN heat_checkpoints hc ON hc.checkpoint_id = c.id '
            'WHERE hc.heat_id = ? AND c.active = 1 ORDER BY c.sort_order, c.id', (heat_id,)).fetchall()]
    categories = []
    # отсечки всех заездов страницы — одним запросом, а не по строке
    race_ids = [item['race']['id'] for block in details or []
                for item in (block.get('rows') or [])
                if (item.get('race') or {}).get('id') is not None]
    splits_map = _load_splits_by_race(conn, race_ids) if checkpoints else {}
    global_tri_labels = None

    def _distance_defs(distance_id):
        if not distance_id:
            return []
        try:
            return conn.execute(
                'SELECT ord, transit_after FROM distance_stages '
                'WHERE distance_id = ? ORDER BY ord, id', (distance_id,)).fetchall()
        except Exception:
            return []

    def _points_for(defs, transit_mode):
        points = []
        for d in defs:
            try:
                ord_ = int(d['ord'] or 0)
            except (TypeError, ValueError):
                continue
            points.append(('stage', ord_, f'Э{ord_}'))
            if transit_mode == 'record' and d['transit_after']:
                points.append(('transit', ord_, f'T{ord_}'))
        return points

    for block in details or []:
        rows = []
        block_has_tri = False
        block_labels = None
        block_deds = _distance_defs(
            (block.get('category') or {}).get('distance_id'))
        for item in block.get('rows') or []:
            race = item.get('race') or {}
            laps = race.get('laps') or []
            is_tri = bool(race.get('is_triathlon') and race.get('stages'))
            if is_tri:
                block_has_tri = True
                tri_mode = race.get('transit_mode') or 'skip'
                defs = block_deds or [
                    {'ord': st.get('ord'), 'transit_after': st.get('transit_after')}
                    for st in (race.get('stages') or [])]
                tri_points = _points_for(defs, tri_mode)
                labels = [p[2] for p in tri_points]
                if block_labels is None:
                    block_labels = labels
                if global_tri_labels is None or len(labels) > len(global_tri_labels):
                    global_tri_labels = labels
                by_ord = {}
                for st in race.get('stages') or []:
                    try:
                        by_ord[int(st.get('ord') or 0)] = st
                    except (TypeError, ValueError):
                        continue
                split = []
                cumulative = 0.0
                for kind, ord_, _label in tri_points:
                    st = by_ord.get(ord_)
                    sec = None
                    if st is not None:
                        if kind == 'stage':
                            sec = st.get('elapsed_seconds')
                        elif tri_mode == 'record' and st.get('transit_after'):
                            sec = st.get('transit_seconds')
                    if sec is None:
                        split.append(None)
                    else:
                        cumulative += float(sec)
                        split.append(round(cumulative, 3))
            else:
                split = []
                for lap in laps:
                    sec = lap.get('elapsed_seconds')
                    if sec is None:
                        break
                    split.append(round(float(sec), 3))
            status = race.get('status') or ''
            finish = None
            if status == 'ok':
                st = race.get('sort_time')
                if st is not None and st != float('inf'):
                    finish = round(float(st), 3)
            marks = []
            if checkpoints and not is_tri:
                for mark in splits_map.get(race.get('id'), []):
                    try:
                        sec = (datetime.fromisoformat(mark['time'])
                               - datetime.fromisoformat(race.get('start_time'))).total_seconds()
                    except (TypeError, ValueError):
                        continue
                    marks.append({'checkpoint_id': mark['checkpoint_id'],
                                  'lap': int(mark['lap_number']),
                                  'time': round(sec, 3)})
            if not split and not marks:
                continue
            if finish is None:
                finish = split[-1] if split else marks[-1]['time']
            rows.append({
                'number': str(race.get('number') or ''),
                'name': race.get('full_name') or '',
                'status': status,
                'split': split,
                'finish': finish,
                'splits': marks,
            })
        if rows:
            if len(rows) > max_series:
                hidden_rows += len(rows) - max_series
                rows = rows[:max_series]
            cat = block.get('category') or {}
            if block_has_tri and block_labels:
                laps_count = len(block_labels)
            else:
                laps_count = int(block.get('laps_total') or max(len(r['split']) for r in rows))
            cat_item = {
                'name': cat.get('name') or 'Без категории',
                'laps': laps_count,
                'rows': rows,
            }
            if block_has_tri and block_labels:
                cat_item['stage_labels'] = block_labels
            categories.append(cat_item)
    title = heat.get('name') or (f"Старт №{heat.get('heat_number')}" if heat.get('heat_number') else 'Старт')
    result = {'title': title, 'mode': (info or {}).get('mode', ''), 'checkpoints': checkpoints,
              'categories': categories, 'hidden_rows': hidden_rows}
    # Дополнительные поля только для триатлона: single-JSON остаётся прежним.
    if global_tri_labels:
        result['triathlon'] = True
        result['stage_labels'] = global_tri_labels
    return result


def _db_stamp(conn):
    try:
        st = os.stat(_db_key(conn))
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def _paginate_details(details, page, per_page):
    total = sum(len(b.get('rows') or []) for b in details or [])
    if per_page <= 0:
        return details, total, 1, 1
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, page), pages)
    start = (page - 1) * per_page
    end = start + per_page
    out = []
    offset = 0
    for block in details or []:
        rows = block.get('rows') or []
        lo = max(0, start - offset)
        hi = min(len(rows), end - offset)
        if lo < hi:
            nb = dict(block)
            nb['rows'] = rows[lo:hi]
            out.append(nb)
        offset += len(rows)
    return out, total, page, pages


def _page_url(page, per_page, target, public_view, public_slug):
    endpoint = 'public_results' if public_view else 'results_page'
    kwargs = {'page': page, 'per_page': per_page, 'target': target}
    if public_view:
        kwargs['slug'] = public_slug
    try:
        return url_for(endpoint, **kwargs)
    except Exception:
        return '?' + '&'.join(f'{k}={v}' for k, v in kwargs.items())


def _pagination_info(page, per_page, total, pages, target, public_view, public_slug):
    start = (page - 1) * per_page + 1 if total else 0
    end = min(total, page * per_page)
    links = []
    if pages <= 7:
        nums = range(1, pages + 1)
    else:
        nums = sorted(set([1, 2, page - 1, page, page + 1, pages - 1, pages]))
        nums = [n for n in nums if 1 <= n <= pages]
    for n in nums:
        links.append({'n': n, 'url': _page_url(n, per_page, target,
                                                public_view, public_slug),
                      'current': n == page})
    return {
        'page': page, 'per_page': per_page, 'total': total, 'pages': pages,
        'start': start, 'end': end,
        'prev_url': _page_url(page - 1, per_page, target,
                              public_view, public_slug) if page > 1 else None,
        'next_url': _page_url(page + 1, per_page, target,
                              public_view, public_slug) if page < pages else None,
        'all_url': _page_url(1, 1000, target,
                             public_view, public_slug) if total > per_page else None,
        'links': links,
        'size_links': [
            {'n': n, 'label': str(n),
             'url': _page_url(1, n, target, public_view, public_slug),
             'current': n == per_page}
            for n in (25, 50, 100)
        ],
    }


_RESULTS_CACHE = {}
_RESULTS_CACHE_LOCK = threading.Lock()
_RESULTS_CACHE_TTL = 30


def _stage_signature(conn, target):
    """Отпечаток вида старта и этапов/транзитов для ключа кэша.

    Файловый mtime может совпасть у нескольких правок подряд, поэтому
    отдельно хэшируем kind/transit_mode и строки distance_stages/race_stages:
    правка этапа или транзита сразу меняет ключ готового старта.
    """
    try:
        hid = None
        if target and target.startswith('heat:'):
            try:
                hid = int(target.split(':', 1)[1])
            except (TypeError, ValueError):
                hid = None
        if hid is None:
            return ''
        heat = conn.execute(
            'SELECT kind, transit_mode, auto_next_start FROM heats WHERE id = ?',
            (hid,)).fetchone()
        base = [tuple(heat) if heat is not None else ()]
        if heat is not None and (heat['kind'] or 'single') == 'triathlon':
            stages = conn.execute(
                'SELECT ds.id, ds.ord, ds.sport, ds.laps, ds.transit_after, '
                '       COALESCE(lt.name, \'\') '
                'FROM distance_stages ds JOIN distances d ON d.id = ds.distance_id '
                'LEFT JOIN lap_types lt ON lt.id = ds.lap_type_id '
                'WHERE d.competition_id = (SELECT competition_id FROM heats WHERE id = ?) '
                'ORDER BY ds.id', (hid,)).fetchall()
            base.append([tuple(r) for r in stages])
            race_stages = conn.execute(
                'SELECT rs.id, rs.distance_stage_id, rs.status, '
                '       COALESCE(rs.start_time, \'\'), COALESCE(rs.finish_time, \'\'), '
                '       COALESCE(rs.transit_in_time, \'\'), COALESCE(rs.transit_out_time, \'\') '
                'FROM race_stages rs JOIN races r ON r.id = rs.race_id '
                'WHERE r.heat_id = ? ORDER BY rs.id', (hid,)).fetchall()
            base.append([tuple(r) for r in race_stages])
        return hashlib.sha1(repr(base).encode('utf-8')).hexdigest()
    except Exception:
        return ''


def _results_cache_key(conn, cid, target, slug, page=1, per_page=0):
    try:
        version = conn.execute('PRAGMA data_version').fetchone()[0]
    except Exception:
        version = 0
    return (_db_key(conn), _db_stamp(conn), cid, target, slug, version, page, per_page,
            _stage_signature(conn, target))


_CHART_CACHE = {}
_CHART_CACHE_LOCK = threading.Lock()


def _chart_cache_key(conn, cid, target):
    try:
        version = conn.execute('PRAGMA data_version').fetchone()[0]
    except Exception:
        version = 0
    return (_db_key(conn), _db_stamp(conn), cid, target, version,
            _stage_signature(conn, target))


def get_cached_chart_data(conn, cid, target):
    """Данные графика с коротким кэшем: на живом старте 3 с, на финише 30 с."""
    if not target:
        return {'title': '', 'mode': '', 'checkpoints': [], 'categories': []}
    ttl = 3
    if target.startswith('heat:'):
        try:
            hid = int(target.split(':', 1)[1])
        except (TypeError, ValueError):
            hid = None
        if hid:
            row = conn.execute('SELECT status FROM heats WHERE id = ?', (hid,)).fetchone()
            if row and row['status'] == 'finished':
                ttl = 30
    key = _chart_cache_key(conn, cid, target)
    with _CHART_CACHE_LOCK:
        cached = _CHART_CACHE.get(key)
    if cached and (time.time() - cached[0]) < ttl:
        return cached[1]
    _, _, _, details, info, _, _ = _prepare_results_data(
        conn, cid, target, competition={'id': cid})
    data = _build_chart_data(conn, details, info)
    with _CHART_CACHE_LOCK:
        _CHART_CACHE[key] = (time.time(), data)
        if len(_CHART_CACHE) > 128:
            oldest = min(_CHART_CACHE, key=lambda k: _CHART_CACHE[k][0])
            _CHART_CACHE.pop(oldest, None)
    return data


def _results_response(conn, cid, target, public_view=False, public_slug=None,
                      competition=None):
    """Страница результатов для указанной базы (используется и публично)."""
    # без выбора показываем последний старт — публичная страница должна быть сразу осмысленной
    if not target:
        last = conn.execute(
            "SELECT id FROM heats WHERE competition_id = ? "
            "ORDER BY (finished_at IS NULL), finished_at DESC, id DESC LIMIT 1", (cid,)).fetchone()
        if last: target = f'heat:{last["id"]}'
    try:
        page = max(1, request.args.get('page', 1, type=int) or 1)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(request.args.get('per_page', '25'))
    except (TypeError, ValueError):
        per_page = 25
    per_page = 1000 if per_page >= 1000 else max(10, min(500, per_page))

    # Кэш проверяем до тяжёлой подготовки данных: иначе кэш экономит только Jinja.
    cache_key = None
    cache_ttl = 0
    if public_view and target.startswith('heat:'):
        try:
            hid = int(target.split(':', 1)[1])
        except (TypeError, ValueError):
            hid = None
        if hid:
            row = conn.execute('SELECT status FROM heats WHERE id = ?', (hid,)).fetchone()
            cache_ttl = 30 if (row and row['status'] == 'finished') else 2
            cache_key = _results_cache_key(conn, cid, target, public_slug, page, per_page)
            with _RESULTS_CACHE_LOCK:
                cached = _RESULTS_CACHE.get(cache_key)
            if cached and (time.time() - cached[0]) < cache_ttl:
                etag = cached[2] if len(cached) > 2 else hashlib.sha1(cached[1].encode('utf-8')).hexdigest()
                policy = 'public, max-age=30' if cache_ttl >= 30 else 'public, max-age=2'
                if request.if_none_match.contains(etag):
                    resp = make_response('', 304)
                else:
                    resp = make_response(cached[1])
                resp.headers['ETag'] = etag
                resp.headers['Cache-Control'] = policy
                return resp

    competition, heats, categories, details, info, selected_heat_id, selected_cat_id = \
        _prepare_results_data(conn, cid, target, competition=competition)
    details, total, page, pages = _paginate_details(details, page, per_page)
    pagination = _pagination_info(page, per_page, total, pages, target,
                                  public_view, public_slug)
    chart_triathlon = any(
        (row.get('race') or {}).get('is_triathlon')
        for block in (details or []) for row in (block.get('rows') or []))
    html = render_template('results.html', competition=competition, heats=heats, categories=categories,
                           details=details, info=info, target=target,
                           selected_heat_id=selected_heat_id, selected_cat_id=selected_cat_id,
                           public_view=public_view, public_slug=public_slug,
                           pagination=pagination,
                           has_penalties=bool((info or {}).get('has_penalties')),
                           chart_available=bool(details),
                           chart_triathlon=chart_triathlon)
    resp = make_response(html)
    if public_view and cache_ttl:
        etag = hashlib.sha1(html.encode('utf-8')).hexdigest()
        policy = 'public, max-age=30' if cache_ttl >= 30 else 'public, max-age=2'
        resp.headers['ETag'] = etag
        resp.headers['Cache-Control'] = policy
        if request.if_none_match.contains(etag):
            resp = make_response('', 304)
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = policy
            return resp
        if cache_key:
            with _RESULTS_CACHE_LOCK:
                _RESULTS_CACHE[cache_key] = (time.time(), html, etag)
                if len(_RESULTS_CACHE) > 128:
                    oldest = min(_RESULTS_CACHE, key=lambda k: _RESULTS_CACHE[k][0])
                    _RESULTS_CACHE.pop(oldest, None)
    return resp

def _proto_time(sec):
    """Время в формате протокола: ММ:СС,сс или Ч:ММ:СС,сс."""
    if sec is None: return ''
    cs = int(round(max(0.0, float(sec)) * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, frac = divmod(rem, 100)
    if h: return f'{h}:{m:02d}:{s:02d},{frac:02d}'
    return f'{m:02d}:{s:02d},{frac:02d}'

def _build_protocol(conn, cid):
    """Данные итогового протокола по всему соревнованию."""
    s = {k: get_cached_setting(k, '') for k in PROTOCOL_DEFAULTS}

    # дата и время — из фактических стартов, а не из ручных полей
    first_start = conn.execute("SELECT MIN(started_at) FROM heats WHERE competition_id = ? AND started_at IS NOT NULL",
                               (cid,)).fetchone()[0]
    last_finish = conn.execute("SELECT MAX(finished_at) FROM heats WHERE competition_id = ? AND finished_at IS NOT NULL",
                               (cid,)).fetchone()[0]

    def fmt_date(iso):
        if not iso: return s.get('proto_date') or ''
        return f'{iso[8:10]}.{iso[5:7]}.{iso[0:4]}'

    def fmt_hm(iso):
        return iso[11:16] if iso else ''

    date_display = fmt_date(first_start)
    start_display = fmt_hm(first_start) or (s.get('proto_start_time') or '')
    finish_display = fmt_hm(last_finish)
    starts_display = []
    for row in conn.execute(
            'SELECT started_at FROM heats WHERE competition_id = ? AND started_at IS NOT NULL '
            'ORDER BY heat_number, id', (cid,)).fetchall():
        stamp = (row['started_at'] or '')[11:19]
        if stamp and stamp not in starts_display:
            starts_display.append(stamp)

    cats = [dict(c) for c in conn.execute('SELECT * FROM categories WHERE competition_id = ? ORDER BY COALESCE(sort_order, id), name', (cid,)).fetchall()]
    uncategorized = _scalar(conn, 'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND category_id IS NULL', cid)
    if uncategorized:
        cats.append({'id': 0, 'name': 'Без категории', 'laps_total': 1, 'lap_length': None,
                     'route_length': None, 'hd': None, 'ms': None, 'ts': None})
    blocks = []
    penalties_map, _ = _load_penalties_by_comp(conn, cid)
    comp_row = conn.execute('SELECT kind FROM competitions WHERE id = ?', (cid,)).fetchone()
    is_tri_comp = ((comp_row['kind'] if comp_row else '') or 'single') == 'triathlon'
    for cat in cats:
        # маршрут: у дистанции триатлона — Σ этапов (круг × кругов),
        # у single — прежний круг × кругов
        distance_id = cat.get('distance_id') if hasattr(cat, 'get') else None
        cat_laps = cat.get('laps_total') if hasattr(cat, 'get') else None
        if distance_id and is_tri_comp:
            route = triathlon.distance_total_length(conn, distance_id)
            # КРУГОВ в шапке протокола — Σ кругов этапов дистанции категории,
            # а не устаревшее categories.laps_total.
            laps_sum = triathlon.distance_total_laps(conn, distance_id)
            if laps_sum:
                cat_laps = laps_sum
        else:
            lap = _to_float(cat['lap_length'])
            route = round(lap * (cat['laps_total'] or 0), 1) if lap else None
        cat_distance = route or _to_float(s.get('proto_route_length'))
        route_display = f'{route:.1f}'.replace('.', ',') if route else ''
        if cat['id']:
            zayav = _scalar(conn, 'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND category_id = ?',
                            cid, cat['id'])
            races = conn.execute(
                'SELECT r.*, p.number, p.full_name, p.birth_year, p.gender, p.city, p.team, '
                '       h.kind AS kind, h.transit_mode AS transit_mode, '
                '       h.auto_next_start AS auto_next_start '
                'FROM races r JOIN participants p ON p.id = r.participant_id '
                'JOIN heats h ON h.id = r.heat_id '
                'WHERE r.competition_id = ? AND p.category_id = ? ORDER BY p.number',
                (cid, cat['id'])).fetchall()
        else:
            zayav = uncategorized
            races = conn.execute(
                'SELECT r.*, p.number, p.full_name, p.birth_year, p.gender, p.city, p.team, '
                '       h.kind AS kind, h.transit_mode AS transit_mode, '
                '       h.auto_next_start AS auto_next_start '
                'FROM races r JOIN participants p ON p.id = r.participant_id '
                'JOIN heats h ON h.id = r.heat_id '
                'WHERE r.competition_id = ? AND p.category_id IS NULL ORDER BY p.number',
                (cid,)).fetchall()
        race_ids = [r['id'] for r in races]
        laps_map = _load_laps_by_race(conn, race_ids)
        prepared, dns_count, dns_races = [], 0, []
        for r in races:
            if r['status'] == 'dns':
                dns_count += 1
                dns_races.append({
                    'number': r['number'], 'full_name': r['full_name'],
                    'birth_year': r['birth_year'], 'city': r['city'] or '',
                    'team': r['team'] or '', 'category': cat['name'],
                })
                continue
            prepared.append(prepare_race(r, conn, laps_map.get(r['id'], []),
                                         penalties_map.get(r['id'], [])))
        prepared.sort(key=lambda r: (0 if r['status'] == 'ok' else 1, r.get('sort_time', float('inf')), r['number']))

        place, winner = 0, None
        for r in prepared:
            r['start_display'] = (r['start_time'] or '')[11:19]
            r['finish_display'] = (r.get('finish_time') or '')[11:19] if r['status'] == 'ok' else ''
            r['laps_display'] = str(r.get('planned_laps') or r.get('laps_total') or 1)
            if r['status'] == 'ok':
                place += 1
                r['place'] = place
                if winner is None: winner = r['sort_time']
                r['time_display'] = _proto_time(r['sort_time'])
                r['gap_display'] = '' if place == 1 else _proto_time(r['sort_time'] - winner)
                r['speed_display'] = _speed_kmh(r['sort_time'], cat_distance)
            else:
                r['place'] = ''
                r['time_display'] = 'DSQ' if r['status'] == 'dsq' else ''
                r['gap_display'] = ''
                r['speed_display'] = ''

        # Ф3: колонки этапов/транзитов и значения ячеек для триатлонных забегов.
        proto_transit = ('record' if any(
            (r.get('transit_mode') or 'skip') == 'record' for r in prepared) else 'skip')
        tri_columns = _triathlon_stage_columns(
            prepared, conn=conn, distance_id=cat.get('distance_id'),
            transit_mode=proto_transit)
        if tri_columns:
            for r in prepared:
                cells = []
                if r.get('is_triathlon'):
                    for value in _triathlon_cell_seconds(r, tri_columns):
                        if isinstance(value, (int, float)):
                            cells.append(_proto_time(value))
                        elif value:
                            cells.append(str(value))
                        else:
                            cells.append('')
                else:
                    cells = [''] * len(tri_columns)
                r['triathlon_cells'] = cells

        checkpoint_rows = []
        if race_ids:
            marks = conn.execute(
                'SELECT rs.race_id, rs.lap_number, rs.time, c.name AS checkpoint_name '
                'FROM race_splits rs JOIN checkpoints c ON c.id = rs.checkpoint_id '
                'WHERE rs.race_id IN (%s) ORDER BY c.sort_order, c.id, rs.lap_number'
                % ','.join('?' * len(race_ids)), tuple(race_ids)).fetchall()
            prepared_by_id = {r['id']: r for r in prepared}
            for mark in marks:
                race = prepared_by_id.get(mark['race_id'])
                if not race:
                    continue
                checkpoint_rows.append({
                    'number': race['number_display'], 'full_name': race['full_name'],
                    'checkpoint': mark['checkpoint_name'], 'lap': mark['lap_number'],
                    'time_display': (mark['time'] or '')[11:19],
                })
        counts = _count_races(prepared)
        block_data = {
            'category': cat,
            'laps_total': cat_laps,
            'races': prepared,
            'dns_races': dns_races,
            'checkpoint_rows': checkpoint_rows,
            'route_display': route_display,
            'stats': {
                'zayav': zayav,
                'start': counts['total'],
                'dns': dns_count,
                'finish': counts['ok'],
                'dnf': counts['dnf'] + counts['lapped'],
            },
        }
        if tri_columns:
            block_data['is_triathlon'] = True
            block_data['triathlon_columns'] = tri_columns
        blocks.append(block_data)

    # Ф3: общие места по итогу внутри старта (для триатлонных забегов).
    tri_by_heat = {}
    for block in blocks:
        if not block.get('is_triathlon'):
            continue
        for r in block['races']:
            if r.get('is_triathlon'):
                tri_by_heat.setdefault(r.get('heat_id'), []).append(r)
    for races_all in tri_by_heat.values():
        finished = sorted([r for r in races_all if r.get('status') == 'ok'],
                          key=lambda r: (r.get('sort_time', float('inf')), r.get('number') or 0))
        for i, r in enumerate(finished, start=1):
            r['place_overall'] = i

    totals = {
        'zayav': _scalar(conn, 'SELECT COUNT(*) FROM participants WHERE competition_id = ?', cid),
        'start': _scalar(conn, "SELECT COUNT(*) FROM races WHERE competition_id = ? AND status != 'dns'", cid),
        'dns': _scalar(conn, "SELECT COUNT(*) FROM races WHERE competition_id = ? AND status = 'dns'", cid),
        'finish': _scalar(conn, "SELECT COUNT(*) FROM races WHERE competition_id = ? AND status = 'ok'", cid),
        'dnf': _scalar(conn, "SELECT COUNT(*) FROM races WHERE competition_id = ? AND status IN ('dnf','lapped')", cid),
        'dsk': 0,
    }
    return {'settings': s, 'blocks': blocks, 'totals': totals,
            'has_penalties': has_penalties(conn, cid),
            'format': _comp_format(conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()),
            'date_display': date_display, 'start_display': start_display, 'finish_display': finish_display,
            'starts_display': starts_display}

def _http_json(url, timeout=10):
    """GET JSON из открытого API (stdlib, без внешних зависимостей)."""
    import json
    import urllib.request
    req = urllib.request.Request(url, headers={'User-Agent': 'chrono-protocol/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))

def _geocode_city(city):
    """Координаты по названию города (Open-Meteo geocoding)."""
    import urllib.parse
    url = ('https://geocoding-api.open-meteo.com/v1/search?name='
           + urllib.parse.quote(city) + '&count=1&language=ru&format=json')
    results = _http_json(url).get('results') or []
    if not results: return None
    return float(results[0]['latitude']), float(results[0]['longitude'])

def _fetch_weather(lat, lon, date_iso, hour_start, hour_end):
    """Погода на дату гонки по координатам (Open-Meteo).

    Пробует подходящий по дате источник, при неудаче — второй.
    """
    from datetime import date as _date
    try: target = _date.fromisoformat(date_iso)
    except Exception: target = _date.today()
    delta = (target - _date.today()).days
    hosts = (['forecast', 'archive'] if -1 <= delta <= 16 else ['archive', 'forecast'])
    base_map = {
        'forecast': 'https://api.open-meteo.com/v1/forecast',
        'archive': 'https://archive-api.open-meteo.com/v1/archive',
    }
    last_error = None
    for host in hosts:
        url = (f'{base_map[host]}?latitude={lat}&longitude={lon}'
               f'&hourly=temperature_2m,relative_humidity_2m,weather_code'
               f'&start_date={target.isoformat()}&end_date={target.isoformat()}&timezone=auto')
        try:
            hourly = (_http_json(url, timeout=15) or {}).get('hourly') or {}
        except Exception as ex:
            last_error = ex
            continue
        times = hourly.get('time') or []
        if not times:
            last_error = RuntimeError('нет данных за выбранную дату')
            continue

        def pick(hour, hourly=hourly, times=times):
            hour = max(0, min(23, int(hour)))
            idx = next((i for i, t in enumerate(times) if t[11:13] == f'{hour:02d}'), None)
            if idx is None:
                idx = min(range(len(times)), key=lambda i: abs(int(times[i][11:13]) - hour))
            code = hourly['weather_code'][idx]
            temp = hourly['temperature_2m'][idx]
            hum = hourly['relative_humidity_2m'][idx]
            return WMO_RU.get(code, f'код {code}'), (f'{temp:+.0f}' if temp is not None else ''), hum

        ws, ts, hum = pick(hour_start)
        we, te, _ = pick(hour_end)
        return {'start': ws, 'end': we, 'temp_start': ts, 'temp_end': te,
                'humidity': '' if hum is None else str(int(hum))}
    raise RuntimeError(last_error or 'сервис погоды недоступен')

def _build_dashboard_heats(conn, cid):
    """Идущие старты с подготовленными заездами и счётчиками для дашборда."""
    return [_build_heat_view(conn, h)
            for h in conn.execute("SELECT * FROM heats WHERE competition_id = ? AND status = 'running' "
                                  "ORDER BY heat_number", (cid,)).fetchall()]

def _finish_screen_response(conn, data_url=None):
    """Экран финиша для базы подключения (публично и внутри)."""
    competition = _get_competition(conn)
    try:
        page_seconds = max(3, min(120, int(float(get_cached_setting('board_page_seconds', '10', conn=conn) or 10))))
    except (TypeError, ValueError):
        page_seconds = 10
    return render_template('finish_screen.html', competition=competition, cid=competition['id'],
                           data_url=data_url or url_for('finish_screen_data'),
                           page_seconds=page_seconds)

def _attach_stage_board_state(race, now):
    """Публичное табло: текущий этап/транзит участника и время этапа (триатлон)."""
    if not race.get('is_triathlon'):
        return
    stage_count = race.get('stage_count') or 0
    label = ''
    phase = ''
    begin_iso = None
    timer_key = ''
    cur = race.get('current_stage') or race.get('running_stage')
    transit_stage = race.get('transit_stage')
    if race.get('in_transit') and transit_stage:
        label = 'Транзит после этапа %s/%s' % (transit_stage.get('ord'), stage_count)
        phase = 'transit'
        begin_iso = transit_stage.get('transit_in_time')
        timer_key = '%s-transit-%s' % (race.get('id'), transit_stage.get('id'))
    elif cur:
        label = 'Этап %s/%s' % (cur.get('ord'), stage_count)
        sport_label = cur.get('sport_label') or cur.get('label') or ''
        if sport_label:
            label += ' · ' + sport_label
        phase = cur.get('status') or ''
        if phase == 'running':
            begin_iso = cur.get('start_time')
            timer_key = '%s-stage-%s-%s' % (race.get('id'), cur.get('id'), begin_iso or '')
        elif phase == 'finished':
            sec = cur.get('elapsed_seconds')
            if sec is not None:
                race['stage_elapsed_ms'] = int(round(float(sec) * 1000))
                race['stage_elapsed_display'] = format_secs(sec)
                race['stage_timer_static'] = True
                race['stage_timer_key'] = '%s-stage-%s' % (race.get('id'), cur.get('id'))
    race['stage_label'] = label
    race['stage_phase'] = phase
    if begin_iso:
        try:
            begin = datetime.fromisoformat(begin_iso)
            secs = max(0.0, (now - begin).total_seconds())
        except (TypeError, ValueError):
            secs = None
        if secs is not None:
            race['stage_elapsed_ms'] = int(secs * 1000)
            race['stage_elapsed_display'] = format_secs(secs)
            race['stage_timer_key'] = timer_key or ('%s-%s' % (race.get('id'), begin_iso))


def _finish_screen_data_response(conn, cid):
    """Табло: текущий старт (или последний завершённый) с разбивкой по категориям."""
    h = conn.execute("SELECT * FROM heats WHERE competition_id = ? AND status = 'running' "
                     "ORDER BY heat_number DESC LIMIT 1", (cid,)).fetchone()
    if not h:
        h = conn.execute("SELECT * FROM heats WHERE competition_id = ? AND status = 'finished' "
                         "ORDER BY finished_at DESC LIMIT 1", (cid,)).fetchone()
    if not h:
        return render_template('_finish_screen_data.html', heat=None, categories=[])

    view = _build_heat_view(conn, h)
    # прогноз финиша для тех, кто уже прошёл хотя бы круг
    now = datetime.now()
    for r in view['races']:
        _predict_race(r)
        last = conn.execute(
            'SELECT checkpoint_id FROM race_splits WHERE race_id = ? '
            'ORDER BY lap_number DESC, id DESC LIMIT 1', (r['id'],)).fetchone()
        if last:
            eta = checkpoint_eta(conn, r, last['checkpoint_id'], now)
            if eta:
                r['eta_finish_secs'] = eta['finish_secs']
                r['eta_next_event_secs'] = eta['next_secs']
                r['eta_next_10'] = _fmt_eta_10(eta['next_secs'])
                r['next_event_label'] = eta['next_label']
                r['is_finishing'] = eta['is_finishing']
        r['eta_finish_10'] = _fmt_eta_10(r.get('eta_finish_secs'))
        _attach_stage_board_state(r, now)
    order = {'ok': 0, 'running': 1, 'lapped': 2, 'dnf': 3, 'dsq': 4}
    for g in view['categories']:
        # Сначала лидер по числу пройденных кругов, затем отстающие.
        g['races'].sort(key=lambda r: (order.get(r['status'], 5),
                                       -len(r.get('laps') or []),
                                       r.get('sort_time', float('inf')), r['number']))
        position = 0
        for r in g['races']:
            if r.get('status') in ('ok', 'running', 'lapped'):
                position += 1
                r['position_display'] = position
            else:
                r['position_display'] = ''
    return render_template('_finish_screen_data.html', heat=view, categories=view['categories'])

def _hub_data(conn, entry):
    """Данные публичного хаба соревнования."""
    comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
    if not comp:
        return None
    cid = comp['id']
    counts = _heat_participant_counts(conn, cid)
    heats = []
    for h in conn.execute('SELECT * FROM heats WHERE competition_id = ? ORDER BY heat_number', (cid,)).fetchall():
        c = counts.get(h['id'], {'total': 0, 'active': 0})
        kind = (h['kind'] if 'kind' in h.keys() else 'single') or 'single'
        stage_summary = ''
        if kind == 'triathlon':
            # Знаменатель «этап k/N» — число этапов дистанции КОНКРЕТНОГО
            # участника (его категории), а не объединение этапов всех
            # дистанций старта (иначе в общем старте получалось 3/9).
            active = conn.execute(
                "SELECT ds.distance_id, ds.ord, rs.status, COUNT(*) AS c "
                'FROM race_stages rs '
                'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
                'JOIN races r ON r.id = rs.race_id '
                "WHERE r.heat_id = ? AND rs.status IN ('running','pending') "
                'GROUP BY ds.distance_id, ds.ord, rs.status ORDER BY ds.ord, ds.distance_id',
                (h['id'],)).fetchall()
            running = [r for r in active if r['status'] == 'running']
            chosen = max(running, key=lambda r: r['c']) if running else None
            if chosen is None:
                pending = [r for r in active if r['status'] == 'pending']
                chosen = min(pending, key=lambda r: (int(r['ord']), int(r['distance_id'] or 0))) \
                    if pending else None
            if chosen is not None:
                stages = triathlon.distance_stages_of(conn, chosen['distance_id'])
                st = next((s for s in stages if int(s['ord']) == int(chosen['ord'])), None)
                if st is not None:
                    sport = triathlon.stage_sport_label(st['sport'], st['lap_name'])
                    stage_summary = 'этап %s/%s · %s' % (st['ord'], len(stages), sport)
            elif h['status'] == 'finished':
                last_row = conn.execute(
                    'SELECT ds.distance_id FROM race_stages rs '
                    'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
                    'JOIN races r ON r.id = rs.race_id '
                    'WHERE r.heat_id = ? ORDER BY ds.ord DESC, ds.id DESC LIMIT 1',
                    (h['id'],)).fetchone()
                if last_row is not None:
                    stages = triathlon.distance_stages_of(conn, last_row['distance_id'])
                    if stages:
                        last = stages[-1]
                        stage_summary = 'этап %s/%s · финиш' % (last['ord'], len(stages))
        heat_item = {
            'id': h['id'],
            'number': h['heat_number'],
            'name': h['name'] or '',
            'status': h['status'],
            'total': c['active'],
            'has_protocol': True,
        }
        if kind == 'triathlon':
            heat_item['is_triathlon'] = True
            heat_item['stage_summary'] = stage_summary
        heats.append(heat_item)
    first = conn.execute(
        'SELECT MIN(started_at) FROM heats WHERE competition_id = ? AND started_at IS NOT NULL',
        (cid,)).fetchone()[0]
    date_display = ''
    if first:
        try:
            date_display = datetime.fromisoformat(first).strftime('%d.%m.%Y')
        except (TypeError, ValueError):
            date_display = ''
    return {
        'slug': entry.get('slug'),
        'name': comp['name'],
        'date_display': date_display,
        'heats': heats,
        'registration': get_cached_setting('reg_enabled', '0', conn=conn) == '1',
        'participants': conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?', (cid,)).fetchone()[0],
        'finished_heats': sum(1 for h in heats if h['status'] == 'finished'),
        'has_running': any(h['status'] == 'running' for h in heats),
    }
