# -*- coding: utf-8 -*-
"""PERF-08/PERF-09: профиль холодного рендера результатов и графика.

Скрипт полностью изолирован: создаёт временную БД в `.profile-results/`
внутри проекта и НЕ открывает рабочие chrono.db / comps / log. Пути задаются
через переменные окружения до импорта приложения.

Что делает:
* сейвит ~200 участников, несколько стартов, круги, отсечки и штрафы;
* считает SQL-запросы через sqlite3 trace-callback на соединениях приложения;
* замеряет CPU фаз: данные (SQL+Python), Jinja-рендер, JSON графика;
* снимает cProfile и печатает топ-10 функций по cumtime;
* печатает EXPLAIN QUERY PLAN для основных запросов.

Запуск:
    .venv\\Scripts\\python.exe tools\\profile_results.py
    .venv\\Scripts\\python.exe tools\\profile_results.py --rows 50 --runs 7 --out baseline.txt
"""
import argparse
import cProfile
import io
import json
import os
import pstats
import shutil
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_ROOT = os.path.join(BASE, '.profile-results')
TMP_DIR = os.path.join(TMP_ROOT, '%s-%s' % (os.getpid(), uuid.uuid4().hex[:8]))

# --- изоляция: пути выставляются ДО импорта приложения ---
os.makedirs(TMP_DIR, exist_ok=True)
os.environ['CHRONO_DB'] = os.path.join(TMP_DIR, 'chrono.db')
os.environ['CHRONO_REGISTRY'] = os.path.join(TMP_DIR, 'competitions.json')
os.environ['CHRONO_LOG_DIR'] = os.path.join(TMP_DIR, 'log')
os.environ['CHRONO_CERT_DIR'] = os.path.join(TMP_DIR, 'cert')
os.environ['CHRONO_SECRET_KEY'] = 'profile-secret'

if BASE not in sys.path:
    sys.path.insert(0, BASE)

import app as chrono  # noqa: E402
import chrono.db as dbmod  # noqa: E402
from chrono.db import init_db, _connect  # noqa: E402
from chrono.penalties import ensure_penalties_table  # noqa: E402
from chrono.results_helpers import (  # noqa: E402
    _CHART_CACHE, _CHART_CACHE_LOCK, _paginate_details, _pagination_info,
    _prepare_results_data, get_cached_chart_data,
)
from flask import render_template  # noqa: E402

# --- счётчик SQL-запросов ---
_QUERIES = []
_ORIG_CONNECT = dbmod._connect


def _traced_connect(path):
    conn = _ORIG_CONNECT(path)
    try:
        conn.set_trace_callback(_QUERIES.append)
    except Exception:
        pass
    return conn


dbmod._connect = _traced_connect


def _reset_queries():
    _QUERIES.clear()


def _query_count():
    return len(_QUERIES)


def _parse_stats(profiler):
    buf = io.StringIO()
    stats = pstats.Stats(profiler, stream=buf).sort_stats('cumulative')
    stats.print_stats(10)
    top_all = buf.getvalue()
    buf = io.StringIO()
    stats = pstats.Stats(profiler, stream=buf).sort_stats('cumulative')
    stats.print_stats('chrono', 10)
    return top_all, buf.getvalue()


def _median(values):
    values = sorted(values)
    if not values:
        return 0.0
    mid = len(values) // 2
    if len(values) % 2:
        return values[mid]
    return (values[mid - 1] + values[mid]) / 2.0


def _sql_breakdown(statements):
    counts = {}
    for sql in statements:
        key = ' '.join(sql.split())[:140]
        counts[key] = counts.get(key, 0) + 1
    return ['x%d %s' % (n, sql) for sql, n in counts.items()]


# ======================= данные =======================

def seed(rows=50):
    """200 участников, 4 старта, круги/отсечки/штрафы."""
    init_db()
    chrono._ensure_registry()
    entry = dbmod._registry_load()['competitions'][0]
    slug = entry['slug']
    conn = _connect(dbmod._comp_db_path(entry))
    base = datetime(2026, 12, 1, 10, 0, 0)
    try:
        with conn:
            cid = conn.execute('SELECT id FROM competitions ORDER BY id LIMIT 1').fetchone()['id']
            conn.execute("UPDATE competitions SET name = 'Профиль', format = 'mass' WHERE id = ?", (cid,))
            cats = []
            for name, laps, sort in [('Элита', 2, 1), ('Любители', 3, 2), ('Новички', 1, 3)]:
                cats.append(conn.execute(
                    'INSERT INTO categories (competition_id, name, laps_total, sort_order) '
                    'VALUES (?, ?, ?, ?)', (cid, name, laps, sort)).lastrowid)

            checkpoints = []
            for i, (name, pct) in enumerate([('Отсечка 1', 30), ('Отсечка 2', 70)], start=1):
                checkpoints.append(conn.execute(
                    'INSERT INTO checkpoints (competition_id, name, sort_order, relative_pct, '
                    'created_at) VALUES (?, ?, ?, ?, ?)',
                    (cid, name, i, pct, base.isoformat())).lastrowid)

            pids, numbers = [], []
            for n in range(1, 201):
                pids.append(conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name, gender, '
                    'birth_year, city, team, category_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (cid, n, 'Участник %03d' % n, 'M' if n % 2 else 'F', 1980 + n % 30,
                     'Город %d' % (n % 7), 'Команда %d' % (n % 5), cats[n % len(cats)])).lastrowid)
                numbers.append(n)

            _seed_heat(conn, cid, base, 1, 'finished', pids[0:rows], numbers[0:rows],
                       cats, checkpoints)
            _seed_heat(conn, cid, base + timedelta(hours=1), 2, 'finished',
                       pids[rows:2 * rows], numbers[rows:2 * rows], cats, checkpoints)
            _seed_heat(conn, cid, base + timedelta(hours=2), 3, 'running',
                       pids[2 * rows:3 * rows], numbers[2 * rows:3 * rows], cats, checkpoints,
                       running=True)
            _seed_heat(conn, cid, base + timedelta(hours=3), 4, 'finished',
                       pids[3 * rows:4 * rows], numbers[3 * rows:4 * rows], cats, checkpoints)

            ensure_penalties_table(conn)
            for rid in (1, 2):
                conn.execute(
                    'INSERT INTO penalties (competition_id, race_id, type, value_seconds, '
                    'created_at) VALUES (?, ?, ?, ?, ?)',
                    (cid, rid, 'time', 5, base.isoformat()))
        heats = conn.execute(
            "SELECT id, heat_number, status FROM heats WHERE competition_id = ? "
            "ORDER BY heat_number", (cid,)).fetchall()
    finally:
        conn.close()
    return slug, cid, [dict(h) for h in heats]


def _seed_heat(conn, cid, base, number, status, pids, numbers, cats, checkpoints,
               running=False):
    hid = conn.execute(
        'INSERT INTO heats (competition_id, heat_number, status, format, start_order, '
        'started_at) VALUES (?, ?, ?, ?, ?, ?)',
        (cid, number, status, 'mass', 'number', base.isoformat())).lastrowid
    conn.executemany(
        'INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, ?)',
        [(hid, pid, 'active') for pid in pids])
    conn.executemany(
        'INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?)',
        [(hid, cat_id) for cat_id in cats])
    conn.executemany(
        'INSERT INTO heat_checkpoints (heat_id, checkpoint_id) VALUES (?, ?)',
        [(hid, cp) for cp in checkpoints])
    for i, (pid, number) in enumerate(zip(pids, numbers)):
        cat_laps = 1 + (i % 3)
        start = base + timedelta(seconds=i * 30)
        finish = start + timedelta(seconds=60 * cat_laps) if not running else None
        rid = conn.execute(
            'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
            'planned_laps, start_time, finish_time, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (pid, cid, hid, cat_laps, cat_laps, start.isoformat(),
             finish.isoformat() if finish else None, 'running' if running else 'ok')).lastrowid
        lap_rows = []
        finished_laps = cat_laps if not running else 1
        for lap in range(1, finished_laps + 1):
            lap_time = start + timedelta(seconds=60 * lap)
            lap_rows.append((rid, lap, lap_time.isoformat()))
        conn.executemany(
            'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)', lap_rows)
        split_rows = []
        for lap in range(1, finished_laps + 1):
            for pct in (30, 70):
                cp = checkpoints[0] if pct == 30 else checkpoints[1]
                stamp = start + timedelta(seconds=60 * (lap - 1) + 60 * pct / 100.0)
                split_rows.append((rid, cp, lap, stamp.isoformat(), 'manual', base.isoformat()))
        conn.executemany(
            'INSERT INTO race_splits (race_id, checkpoint_id, lap_number, time, source, '
            'created_at) VALUES (?, ?, ?, ?, ?, ?)', split_rows)


# ======================= измерения =======================

def _login(client, slug):
    client.get('/c/' + slug)
    client.post('/login', data={'username': 'admin', 'password': 'admin'})


def measure(slug, cid, heats, rows, runs):
    heat = next(h for h in heats if h['status'] == 'finished')
    target = 'heat:%s' % heat['id']
    client = chrono.app.test_client()
    _login(client, slug)
    url = '/results?target=%s&per_page=%d' % (target, rows)

    results = {'target': target, 'heat': heat, 'queries': 0, 'queries_last': 0,
               'runs': [], 'sql': []}
    for _ in range(runs):
        _reset_queries()
        started = time.perf_counter()
        resp = client.get(url)
        elapsed = (time.perf_counter() - started) * 1000.0
        assert resp.status_code == 200, resp.status_code
        results['runs'].append(elapsed)
        results['queries'] = max(results['queries'], _query_count())
        results['queries_last'] = _query_count()
        results['sql'] = list(_QUERIES)
    results['cpu'] = _median(results['runs'])

    phase = {'data_ms': [], 'render_ms': [], 'queries': []}
    for _ in range(runs):
        with chrono.app.test_request_context(url):
            conn = dbmod._connect(dbmod._comp_db_path(dbmod._registry_find(slug)))
            try:
                _reset_queries()
                t0 = time.perf_counter()
                competition, heats_rows, categories, details, info, sh, sc = \
                    _prepare_results_data(conn, cid, target)
                details, total, page, pages = _paginate_details(details, 1, rows)
                pagination = _pagination_info(page, rows, total, pages, target,
                                              False, None)
                phase['data_ms'].append((time.perf_counter() - t0) * 1000.0)
                phase['queries'].append(_query_count())
                has_pen = bool((info or {}).get('has_penalties'))
                t0 = time.perf_counter()
                render_template('results.html', competition=competition,
                                heats=heats_rows, categories=categories,
                                details=details, info=info, target=target,
                                selected_heat_id=sh, selected_cat_id=sc,
                                public_view=False, public_slug=None,
                                pagination=pagination, has_penalties=has_pen,
                                chart_available=bool(details))
                phase['render_ms'].append((time.perf_counter() - t0) * 1000.0)
            finally:
                conn.close()
    results['data_ms'] = _median(phase['data_ms'])
    results['render_ms'] = _median(phase['render_ms'])
    results['data_queries'] = max(phase['queries']) if phase['queries'] else 0

    chart = {'queries': 0, 'queries_max': 0, 'runs': [], 'data_ms': [],
             'json_ms': [], 'sql': []}
    chart_url = '/results/chart?cid=%s&target=%s' % (cid, target)
    data = None
    for _ in range(runs):
        with _CHART_CACHE_LOCK:
            _CHART_CACHE.clear()
        _reset_queries()
        started = time.perf_counter()
        resp = client.get(chart_url)
        chart['runs'].append((time.perf_counter() - started) * 1000.0)
        assert resp.status_code == 200
        chart['queries'] = _query_count()
        chart['queries_max'] = max(chart['queries_max'], _query_count())
        chart['sql'] = list(_QUERIES)
        with chrono.app.test_request_context(chart_url):
            conn = dbmod._connect(dbmod._comp_db_path(dbmod._registry_find(slug)))
            try:
                with _CHART_CACHE_LOCK:
                    _CHART_CACHE.clear()
                t0 = time.perf_counter()
                data = get_cached_chart_data(conn, cid, target)
                chart['data_ms'].append((time.perf_counter() - t0) * 1000.0)
                t0 = time.perf_counter()
                json.dumps(data, ensure_ascii=False)
                chart['json_ms'].append((time.perf_counter() - t0) * 1000.0)
            finally:
                conn.close()
    chart['cpu'] = _median(chart['runs'])
    chart['data_ms'] = _median(chart['data_ms'])
    chart['json_ms'] = _median(chart['json_ms'])
    chart['json_size'] = len(json.dumps(data, ensure_ascii=False)) if data else 0
    return results, chart


def profile_top(client, url):
    profiler = cProfile.Profile()
    _reset_queries()
    profiler.enable()
    resp = client.get(url)
    profiler.disable()
    top_all, top_chrono = _parse_stats(profiler)
    return resp, top_all, top_chrono, _query_count()


def explain(conn, cid, heat_id):
    queries = [
        ('results: races+participants+categories',
         'SELECT r.id FROM races r JOIN participants p ON p.id = r.participant_id '
         'LEFT JOIN categories c ON c.id = p.category_id WHERE r.heat_id = ?', (heat_id,)),
        ('laps batch', 'SELECT * FROM laps WHERE race_id IN (?, ?, ?)', (1, 2, 3)),
        ('penalties by competition',
         'SELECT race_id, type, value_seconds FROM penalties WHERE competition_id = ?', (cid,)),
        ('chart: splits batch',
         'SELECT race_id, checkpoint_id, lap_number, time FROM race_splits '
         'WHERE race_id IN (?, ?, ?) ORDER BY race_id, lap_number, checkpoint_id', (1, 2, 3)),
        ('heats by competition',
         'SELECT id FROM heats WHERE competition_id = ? AND status IN (?, ?)',
         (cid, 'running', 'finished')),
        ('categories by heats',
         'SELECT c.id, h.id FROM categories c JOIN heat_categories hc ON hc.category_id = c.id '
         'JOIN heats h ON h.id = hc.heat_id WHERE c.competition_id = ?', (cid,)),
        ('races by competition+status',
         'SELECT id FROM races WHERE competition_id = ? AND status = ?', (cid, 'ok')),
        ('splits by checkpoint',
         'SELECT id FROM race_splits WHERE checkpoint_id = ?', (1,)),
        ('participants by competition+category',
         'SELECT id FROM participants WHERE competition_id = ? AND category_id = ?',
         (cid, 1)),
        ('heat_participants by participant',
         'SELECT heat_id FROM heat_participants WHERE participant_id = ?', (1,)),
    ]
    out = []
    for label, sql, params in queries:
        try:
            plan = conn.execute('EXPLAIN QUERY PLAN ' + sql, params).fetchall()
            out.append((label, [tuple(row) for row in plan]))
        except sqlite3.Error as ex:
            out.append((label, [('ERROR', str(ex))]))
    return out


def build_report(args, results, chart, top_all, top_chrono, top_chart_all,
                 top_chart_chrono, plans):
    lines = []
    lines.append('=' * 72)
    lines.append('PERF-08/09: профиль результатов (изолированная БД)')
    lines.append('=' * 72)
    lines.append('Старт: %s, строк на странице: %d, повторов: %d'
                 % (results['target'], args.rows, args.runs))
    lines.append('')
    lines.append('--- RESULTS /results ---')
    lines.append('SQL-запросов на рендер: %d (последний прогон %d)'
                 % (results['queries'], results['queries_last']))
    lines.append('SQL-запросов в подготовке данных: %d' % results['data_queries'])
    lines.append('CPU total:  %.2f мс (мин %.2f / макс %.2f)'
                 % (results['cpu'], min(results['runs']), max(results['runs'])))
    lines.append('  данные (SQL+Python): %.2f мс' % results['data_ms'])
    lines.append('  Jinja-рендер:        %.2f мс' % results['render_ms'])
    if results.get('sql'):
        lines.append('  SQL-запросы последнего прогона (xN):')
        for row in _sql_breakdown(results['sql']):
            lines.append('    ' + row)
    lines.append('')
    lines.append('--- CHART /results/chart ---')
    lines.append('SQL-запросов: %d (макс %d)'
                 % (chart['queries'], chart['queries_max']))
    lines.append('CPU total:  %.2f мс' % chart['cpu'])
    lines.append('  данные:    %.2f мс' % chart['data_ms'])
    lines.append('  JSON:      %.2f мс (%.1f КБ)'
                 % (chart['json_ms'], chart['json_size'] / 1024.0))
    if chart.get('sql'):
        lines.append('  SQL-запросы последнего прогона (xN):')
        for row in _sql_breakdown(chart['sql']):
            lines.append('    ' + row)
    lines.append('')
    lines.append('--- cProfile results, топ-10 по cumtime (весь стек) ---')
    lines.append(top_all)
    lines.append('--- cProfile results, топ-10 по cumtime (только chrono) ---')
    lines.append(top_chrono)
    lines.append('--- cProfile chart, топ-10 по cumtime (весь стек) ---')
    lines.append(top_chart_all)
    lines.append('--- cProfile chart, топ-10 по cumtime (только chrono) ---')
    lines.append(top_chart_chrono)
    lines.append('--- EXPLAIN QUERY PLAN ---')
    for label, plan in plans:
        lines.append(label)
        for row in plan:
            lines.append('    %s' % (row,))
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description='Профиль результатов и графика')
    parser.add_argument('--rows', type=int, default=50, help='участников в старте')
    parser.add_argument('--runs', type=int, default=5, help='повторов замера')
    parser.add_argument('--out', help='файл для сохранения вывода (UTF-8)')
    parser.add_argument('--keep', action='store_true', help='не удалять временную БД')
    args = parser.parse_args()

    chrono.app.config.update(TESTING=True)
    slug, cid, heats = seed(rows=args.rows)
    results, chart = measure(slug, cid, heats, args.rows, args.runs)
    client = chrono.app.test_client()
    _login(client, slug)
    url = '/results?target=%s&per_page=%d' % (results['target'], args.rows)
    _, top_all, top_chrono, _ = profile_top(client, url)

    with _CHART_CACHE_LOCK:
        _CHART_CACHE.clear()
    chart_url = '/results/chart?cid=%s&target=%s' % (cid, results['target'])
    _, top_chart_all, top_chart_chrono, _ = profile_top(client, chart_url)

    conn = _connect(dbmod._comp_db_path(dbmod._registry_find(slug)))
    try:
        plans = explain(conn, cid, results['heat']['id'])
    finally:
        conn.close()

    report = build_report(args, results, chart, top_all, top_chrono,
                          top_chart_all, top_chart_chrono, plans)
    print(report)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as f:
            f.write(report + '\n')

    if not args.keep:
        shutil.rmtree(TMP_DIR, ignore_errors=True)
        try:
            os.rmdir(TMP_ROOT)
        except OSError:
            pass


if __name__ == '__main__':
    main()
