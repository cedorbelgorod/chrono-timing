# -*- coding: utf-8 -*-
"""Домен хронометража: заезды, круги, финиши, результаты, стартовый протокол."""
import math
import os
import sqlite3
import time
from datetime import datetime, timedelta

from chrono.db import _comp_db_path, _connect, _registry_load
from chrono.settings import _comp_format, _heat_format, _itt_interval, get_cached_setting
from chrono.checkpoints import heat_checkpoint_rows
from chrono.utils import _fmt_eta_short, _fmt_start_at, format_secs, format_secs_short
from chrono.penalties import apply_penalties
from chrono import triathlon


SORT_MODES = ('number', 'category', 'name', 'rating')

SORT_LABELS = {'number': 'По номеру', 'category': 'По категории', 'name': 'По ФИО',
               'rating': 'По рейтингу'}

# порядок старта по умолчанию: категория и рейтинг — от большего к меньшему
DEFAULT_START_ORDER = 'category:desc,rating:desc,name:asc,number:asc'


def _default_dir(mode):
    """Направление по умолчанию: рейтинг — по убыванию (лучшие выше)."""
    return 'desc' if mode == 'rating' else 'asc'


def _parse_sort_spec(raw):
    """«category:asc,name:desc» → [(mode, dir)]; недостающие ключи дописываются в конец."""
    out = []
    for token in str(raw or '').split(','):
        token = token.strip().lower()
        if not token:
            continue
        mode, _, direction = token.partition(':')
        if mode not in SORT_MODES or any(m == mode for m, _ in out):
            continue
        out.append((mode, direction if direction in ('asc', 'desc') else _default_dir(mode)))
    for mode in SORT_MODES:
        if not any(m == mode for m, _ in out):
            out.append((mode, _default_dir(mode)))
    return out


def _format_sort_spec(spec):
    """[(mode, dir)] → «category:asc,name:asc,number:asc»."""
    return ','.join(f'{mode}:{direction}' for mode, direction in spec)


def _sort_spec_view(spec):
    """[(mode, dir)] → [{mode, dir, label, arrow}] для шаблонов."""
    return [{'mode': mode, 'dir': direction, 'label': SORT_LABELS[mode],
             'arrow': '↑' if direction == 'asc' else '↓'}
            for mode, direction in spec]


def _heat_sort_spec(heat):
    """Спецификация сортировки старта (с поддержкой старых значений без «:»)."""
    try:
        raw = heat['start_order'] or ''
    except (KeyError, IndexError, TypeError):
        raw = ''
    try:
        legacy_dir = heat['start_dir'] or 'asc'
    except (KeyError, IndexError, TypeError):
        legacy_dir = 'asc'
    if raw and ':' not in raw and raw in SORT_MODES:
        spec = [(raw, legacy_dir if legacy_dir in ('asc', 'desc') else 'asc')]
        spec += [(m, _default_dir(m)) for m in SORT_MODES if m != raw]
        return spec
    return _parse_sort_spec(raw)


def _heat_participant_counts(conn, cid):
    """{heat_id: {'total': n, 'active': m}} — для списков стартов."""
    out = {}
    for r in conn.execute(
            'SELECT hp.heat_id, COUNT(*) AS total, '
            "SUM(CASE WHEN hp.status != 'dns' THEN 1 ELSE 0 END) AS active "
            'FROM heat_participants hp JOIN heats h ON h.id = hp.heat_id '
            'WHERE h.competition_id = ? GROUP BY hp.heat_id', (cid,)).fetchall():
        out[r['heat_id']] = {'total': r['total'], 'active': r['active'] or 0}
    return out

def _build_merged_laps(conn, race_id, min_lap_sec=None, laps_total=None):
    """Отметки кругов заезда по порядку (только ручные)."""
    rows = conn.execute('SELECT id, lap_time, user_login FROM laps WHERE race_id = ? ORDER BY lap_number',
                        (race_id,)).fetchall()
    marks = [{'time': r['lap_time'], 'source': 'M', 'id': r['id'], 'user': r['user_login']}
             for r in rows]
    marks.sort(key=lambda x: x['time'])
    return marks[:laps_total] if laps_total is not None else marks

def _load_laps_by_race(conn, race_ids):
    if not race_ids: return {}
    placeholders = ','.join('?' * len(race_ids))
    rows = conn.execute(f'SELECT * FROM laps WHERE race_id IN ({placeholders}) ORDER BY race_id, lap_number', race_ids).fetchall()
    out = {}
    for r in rows: out.setdefault(r['race_id'], []).append(r)
    return out

def _load_splits_by_race(conn, race_ids):
    """Отсечки всех заездов страницы одним запросом (вместо запроса на строку)."""
    if not race_ids: return {}
    placeholders = ','.join('?' * len(race_ids))
    rows = conn.execute(
        f'SELECT race_id, checkpoint_id, lap_number, time FROM race_splits '
        f'WHERE race_id IN ({placeholders}) '
        f'ORDER BY race_id, lap_number, checkpoint_id', race_ids).fetchall()
    out = {}
    for r in rows: out.setdefault(r['race_id'], []).append(r)
    return out


def _load_penalties_by_comp(conn, cid):
    """Штрафы соревнования одним запросом: ({race_id: [строки]}, есть_ли_штрафы).

    Заменяет запрос на каждый заезд в prepare_race() и отдельный has_penalties().
    Таблица штрафов может отсутствовать в старой базе — тогда штрафов нет.
    """
    if not cid:
        return {}, False
    try:
        rows = conn.execute(
            'SELECT race_id, type, value_seconds FROM penalties WHERE competition_id = ?',
            (cid,)).fetchall()
    except sqlite3.OperationalError:
        return {}, False
    out = {}
    for r in rows:
        out.setdefault(r['race_id'], []).append(r)
    return out, bool(rows)


class _PenaltyRowsConn:
    """Соединение-заглушка для apply_penalties(): штрафы уже загружены пакетно."""
    __slots__ = ('_rows',)

    def __init__(self, rows):
        self._rows = rows

    def execute(self, _sql, _params=()):
        return _PenaltyRowsCursor(self._rows)


class _PenaltyRowsCursor:
    __slots__ = ('_rows',)

    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


def prepare_race(row, conn, laps_rows=None, penalties_rows=None):
    d = dict(row)
    is_triathlon = (d.get('kind') or d.get('heat_kind') or 'single') == 'triathlon'
    d['min_lap_time'] = d.get('min_lap_time') or 0
    # planned_laps — дистанция по регламенту (из категории). laps_total может быть
    # уменьшен механикой «финиш после лидера», поэтому для показа берём план.
    if not d.get('planned_laps'):
        d['planned_laps'] = d.get('laps_total') or 1
    # номер может отсутствовать (выдаётся на старте) — для сортировок приводим к числу
    if d.get('number') is None:
        d['number'] = 0
    d['number_display'] = d['number'] or '—'
    start = datetime.fromisoformat(d['start_time'])
    d['start_display'] = start.strftime('%H:%M:%S')
    d['start_dt_local'] = start.strftime('%Y-%m-%dT%H:%M:%S')
    d['start_epoch_ms'] = int(start.timestamp() * 1000)
    d['sort_time'] = float('inf')

    if laps_rows is None:
        laps_rows = conn.execute(
            'SELECT id, lap_time, user_login, stage_id, distance_stage_id '
            'FROM laps WHERE race_id = ? ORDER BY lap_number', (d['id'],)).fetchall()

    capped_rows = laps_rows[:d['laps_total']] if d.get('laps_total') else laps_rows
    laps = []
    prev = start
    last_elapsed = None
    for i, m in enumerate(capped_rows):
        lap_dt = datetime.fromisoformat(m['lap_time'])
        elapsed = (lap_dt - start).total_seconds()
        split_secs = (lap_dt - prev).total_seconds()
        try:
            stage_id = m['stage_id']
        except (KeyError, IndexError):
            stage_id = None
        try:
            distance_stage_id = m['distance_stage_id']
        except (KeyError, IndexError):
            distance_stage_id = None
        lap = {
            'lap_number': i + 1,
            'lap_time': m['lap_time'],
            'source': 'M',
            'id': m['id'],
            'user': m['user_login'],
            'stage_id': stage_id,
            'distance_stage_id': distance_stage_id,
            'display': lap_dt.strftime('%H:%M:%S'),
            'elapsed_seconds': elapsed,
            'elapsed_display': format_secs(elapsed),
            'split_seconds': split_secs,
            'split_display': format_secs(split_secs),
        }
        prev = lap_dt
        last_elapsed = elapsed
        laps.append(lap)
    d['laps'] = laps
    d['last_lap_display'] = laps[-1]['elapsed_display'] if laps else None

    orig_status = d.get('status') or 'running'
    if orig_status not in ('dns', 'dnf', 'lapped'):
        stored_finish = d.get('finish_time')
        if orig_status == 'ok' and stored_finish:
            # финиш сохранён (в т.ч. поправлен вручную) — он главнее последнего круга
            finish_dt = datetime.fromisoformat(stored_finish)
            d['finish_time'] = finish_dt.isoformat()
            d['finish_display'] = finish_dt.strftime('%H:%M:%S')
            d['total_display'] = format_secs((finish_dt - start).total_seconds())
            d['sort_time'] = (finish_dt - start).total_seconds()
            d['status_display'] = 'OK'
            d['result_display'] = d['total_display']
        elif (orig_status != 'running' and not is_triathlon
              and len(laps) >= d['laps_total']):
            finish_dt = datetime.fromisoformat(laps[d['laps_total'] - 1]['lap_time'])
            d['finish_time'] = finish_dt.isoformat()
            d['finish_display'] = finish_dt.strftime('%H:%M:%S')
            d['total_display'] = format_secs((finish_dt - start).total_seconds())
            d['sort_time'] = (finish_dt - start).total_seconds()
            d['status'] = 'ok'
            d['status_display'] = 'OK'
            d['result_display'] = d['total_display']
        else:
            d['finish_time'] = None
            d['finish_display'] = None
            d['total_display'] = None
            d['status'] = 'running'
            d['status_display'] = '—'
            d['result_display'] = ''
            if last_elapsed is not None:
                d['sort_time'] = last_elapsed

    status = d.get('status') or 'running'
    if status == 'ok':
        d['status_display'] = 'OK'; d['result_display'] = d['total_display'] or '—'
    elif status == 'dns':
        d['status_display'] = 'DNS'; d['result_display'] = 'DNS'
    elif status == 'dnf':
        d['status_display'] = 'DNF'; d['result_display'] = 'DNF'
    elif status == 'lapped':
        d['status_display'] = f'+{d.get("laps_behind", 0)} кр.'; d['result_display'] = d['status_display']
    else:
        d['status_display'] = '—'; d['result_display'] = ''
    if penalties_rows is None:
        d = apply_penalties(conn, d)
    else:
        d = apply_penalties(_PenaltyRowsConn(penalties_rows), d)
    if is_triathlon:
        _attach_triathlon_stage_data(conn, d)
    return d


def _attach_triathlon_stage_data(conn, d):
    """Добавляет в подготовленный заезд список этапов с временами/транзитами
    и пересчитывает итог триатлона (Σ этапов + транзиты при record).

    Для single эта функция не вызывается.
    """
    rows = triathlon.race_stages_of(conn, d['id'])
    d['is_triathlon'] = True
    d['stages'] = []
    d['triathlon_stages'] = d['stages']
    cat_id = d.get('category_id')
    if cat_id is None and d.get('participant_id') is not None:
        prow = conn.execute('SELECT category_id FROM participants WHERE id = ?',
                            (d['participant_id'],)).fetchone()
        cat_id = prow['category_id'] if prow else None
        d['category_id'] = cat_id
    heat_meta = None
    if d.get('heat_id') is not None:
        heat_meta = conn.execute('SELECT format FROM heats WHERE id = ?',
                                 (d['heat_id'],)).fetchone()
    heat_fmt = ((heat_meta['format'] if heat_meta is not None else None) or 'mass')
    laps = d.get('laps') or []
    stages = []
    for sr in rows:
        stage_distance_id = sr['distance_stage_id']
        laps_total = int(sr['laps'] or 1)
        laps_done = sum(1 for l in laps
                        if l.get('distance_stage_id') == stage_distance_id)
        start_iso = sr['start_time']
        finish_iso = sr['finish_time']
        elapsed_seconds = None
        if start_iso and finish_iso:
            try:
                elapsed_seconds = (datetime.fromisoformat(finish_iso)
                                   - datetime.fromisoformat(start_iso)).total_seconds()
            except (TypeError, ValueError):
                elapsed_seconds = None
        transit_seconds = None
        if sr['transit_in_time'] and sr['transit_out_time']:
            try:
                transit_seconds = (datetime.fromisoformat(sr['transit_out_time'])
                                   - datetime.fromisoformat(sr['transit_in_time'])).total_seconds()
            except (TypeError, ValueError):
                transit_seconds = None
        stage_ord = int(sr['ord'] or 1)
        stages.append({
            'id': stage_distance_id,
            'distance_stage_id': stage_distance_id,
            'race_stage_id': sr['race_stage_id'],
            'ord': stage_ord,
            'sport': sr['sport'],
            'label': sr['lap_name'] or '',
            'sport_label': triathlon.stage_sport_label(sr['sport'], sr['lap_name']),
            'lap_name': sr['lap_name'] or '',
            'length_km': sr['lap_length'],
            'laps_default': laps_total,
            'laps_total': laps_total,
            'laps_done': laps_done,
            'status': sr['status'],
            'start_mode': ('individual' if stage_ord >= 2
                           else ('mass' if heat_fmt == 'mass' else 'individual')),
            'transit_after': bool(sr['transit_after']),
            'start_time': start_iso,
            'finish_time': finish_iso,
            'transit_in_time': sr['transit_in_time'],
            'transit_out_time': sr['transit_out_time'],
            'start_display': (start_iso or '')[11:19],
            'finish_display': (finish_iso or '')[11:19],
            'transit_in_display': (sr['transit_in_time'] or '')[11:19],
            'transit_out_display': (sr['transit_out_time'] or '')[11:19],
            'elapsed_seconds': elapsed_seconds,
            'elapsed_display': (format_secs(elapsed_seconds)
                                if elapsed_seconds is not None else None),
            'transit_seconds': transit_seconds,
            'transit_display': (format_secs(transit_seconds)
                                if transit_seconds is not None else None),
        })
    d['stages'] = stages
    d['stage_count'] = len(stages)
    running = next((s for s in stages if s['status'] == 'running'), None)
    pending = next((s for s in stages if s['status'] == 'pending'), None)
    transit_stage = None
    for s in stages:
        if s['status'] == 'finished' and s['transit_in_time'] and not s['transit_out_time']:
            transit_stage = s
    current = running or pending or (stages[-1] if stages else None)
    d['running_stage'] = running
    d['pending_stage'] = pending
    d['current_stage'] = current
    d['transit_stage'] = transit_stage
    d['in_transit'] = bool(transit_stage is not None)
    d['stage_ord'] = current['ord'] if current else None
    d['stage_laps_done'] = current['laps_done'] if current else 0
    d['stage_laps_total'] = current['laps_total'] if current else 1
    if d.get('transit_mode') is None or d.get('auto_next_start') is None:
        heat = conn.execute('SELECT transit_mode, auto_next_start FROM heats WHERE id = ?',
                            (d.get('heat_id'),)).fetchone()
        if heat:
            if d.get('transit_mode') is None:
                d['transit_mode'] = heat['transit_mode'] or 'skip'
            if d.get('auto_next_start') is None:
                d['auto_next_start'] = heat['auto_next_start'] or 0
    if d.get('transit_mode') is None:
        d['transit_mode'] = 'skip'
    if d.get('auto_next_start') is None:
        d['auto_next_start'] = 0

    # Ф3: итог триатлона = Σ этапов + Σ зафиксированных транзитов (record).
    # При skip транзит не входит. Места/отставания считаются по этому total.
    stage_seconds = sum(s['elapsed_seconds'] for s in stages
                        if s.get('elapsed_seconds') is not None)
    transit_seconds = 0.0
    if d.get('transit_mode') == 'record':
        transit_seconds = sum(s['transit_seconds'] for s in stages
                              if s.get('transit_after') and s.get('transit_seconds') is not None)
    partial = stage_seconds + transit_seconds
    d['triathlon_stage_seconds'] = stage_seconds
    d['triathlon_transit_seconds'] = transit_seconds
    d['triathlon_total_seconds'] = partial
    d['triathlon_partial_seconds'] = partial
    d['triathlon_partial_display'] = format_secs(partial)
    if d.get('status') == 'ok' and any(s.get('elapsed_seconds') is not None for s in stages):
        total = partial + (d.get('penalty_seconds') or 0)
        d['triathlon_total_seconds'] = total
        d['sort_time'] = total
        d['total_display'] = format_secs(total)
        d['result_display'] = d['total_display']


def _triathlon_stage_columns(races, conn=None, distance_id=None, transit_mode=None):
    """Колонки триатлонной таблицы результатов: Э1, T1, Э2, T2, …, ЭN.

    Если передана дистанция категории (conn + distance_id), состав колонок
    берётся из её этапов, а не из строк заездов.
    """
    tri_races = [r for r in (races or []) if r.get('is_triathlon')]
    defs = []
    if conn is not None and distance_id:
        try:
            defs = conn.execute(
                'SELECT ord, transit_after FROM distance_stages '
                'WHERE distance_id = ? ORDER BY ord, id', (distance_id,)).fetchall()
        except Exception:
            defs = []
    if not tri_races:
        return []
    max_ord = 0
    transit_ords = set()
    if defs:
        if transit_mode is None:
            transit_mode = ('record' if any(
                (r.get('transit_mode') or 'skip') == 'record' for r in tri_races)
                else 'skip')
        for d in defs:
            try:
                ord_ = int(d['ord'] or 0)
            except (TypeError, ValueError):
                continue
            max_ord = max(max_ord, ord_)
            if transit_mode == 'record' and d['transit_after']:
                transit_ords.add(ord_)
    else:
        for r in tri_races:
            for st in r.get('stages') or []:
                try:
                    ord_ = int(st.get('ord') or 0)
                except (TypeError, ValueError):
                    continue
                max_ord = max(max_ord, ord_)
                if ((r.get('transit_mode') or 'skip') == 'record'
                        and st.get('transit_after')):
                    transit_ords.add(ord_)
    columns = []
    for ord_ in range(1, max_ord + 1):
        columns.append({'key': f's{ord_}', 'kind': 'stage', 'ord': ord_,
                        'label': f'Э{ord_}'})
        if ord_ in transit_ords:
            columns.append({'key': f't{ord_}', 'kind': 'transit', 'ord': ord_,
                            'label': f'T{ord_}'})
    return columns


def _triathlon_cell_seconds(race, columns):
    """Значения ячеек этапов/транзитов: секунды, 'DNF'/'DNS' или None."""
    stages = {}
    for st in race.get('stages') or []:
        try:
            stages[int(st.get('ord') or 0)] = st
        except (TypeError, ValueError):
            continue
    out = []
    for col in columns or []:
        st = stages.get(int(col.get('ord') or 0))
        if not st:
            out.append(None)
            continue
        if col.get('kind') == 'stage':
            sec = st.get('elapsed_seconds')
            if sec is not None:
                out.append(float(sec))
            elif (st.get('status') or '') in ('dnf', 'dns'):
                out.append(str(st.get('status')).upper())
            else:
                out.append(None)
        else:
            sec = st.get('transit_seconds')
            out.append(float(sec) if sec is not None else None)
    return out


def _predict_race(race, now=None, fallback_lap_secs=None):
    if now is None: now = datetime.now()
    start_dt = datetime.fromisoformat(race['start_time'])
    laps = race.get('laps') or []
    laps_done = len(laps)
    remaining = max(0, race['laps_total'] - laps_done)
    last_lap_dt = datetime.fromisoformat(laps[-1]['lap_time']) if laps else start_dt

    if laps:
        splits = [l['split_seconds'] for l in laps]
        predicted = splits[-1] * 0.6 + (sum(splits) / len(splits)) * 0.4
        predicted_source = 'own'
    elif fallback_lap_secs:
        predicted = fallback_lap_secs
        predicted_source = 'heat'
    else:
        predicted = None
        predicted_source = None

    race['predicted_lap_secs'] = predicted
    race['predicted_source'] = predicted_source

    if predicted is None or remaining == 0:
        race.update({'eta_next_event_secs': None, 'eta_next_display': None, 'overdue_next': False,
                     'eta_finish_secs': None, 'eta_finish_display': None, 'next_event_label': None, 'is_finishing': False})
        return race

    elapsed = (now - last_lap_dt).total_seconds()
    eta_next = predicted - elapsed
    race['eta_next_event_secs'] = eta_next
    race['overdue_next'] = (eta_next <= 0)
    race['is_finishing'] = (remaining == 1)

    if remaining == 1:
        race['next_event_label'] = 'финиш'
        race['eta_finish_secs'] = eta_next
    else:
        race['next_event_label'] = f'круг {laps_done + 1}'
        race['eta_finish_secs'] = eta_next + predicted * (remaining - 1)

    race['eta_next_display'] = _fmt_eta_short(eta_next)
    race['eta_finish_display'] = _fmt_eta_short(race['eta_finish_secs'])
    return race

def maybe_finish_heat(conn, hid):
    if not hid: return
    h = conn.execute('SELECT status, format FROM heats WHERE id = ?', (hid,)).fetchone()
    if not h or h['status'] != 'running': return
    if conn.execute("SELECT COUNT(*) FROM races WHERE heat_id = ? AND status = 'running'", (hid,)).fetchone()[0] == 0:
        # разделка: пока есть не стартовавшие, старт не закрываем
        if _heat_format(h) == 'itt':
            waiting = conn.execute(
                "SELECT COUNT(*) FROM heat_participants hp WHERE hp.heat_id = ? AND hp.status = 'active' "
                "AND NOT EXISTS (SELECT 1 FROM races r WHERE r.heat_id = hp.heat_id "
                "                AND r.participant_id = hp.participant_id)", (hid,)).fetchone()[0]
            if waiting:
                return
        conn.execute("UPDATE heats SET status = 'finished', finished_at = ? WHERE id = ?", (datetime.now().isoformat(), hid))

def _process_race_finish(conn, race, now_iso, force=False):
    h = conn.execute('SELECT min_lap_time FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()
    min_lap = h['min_lap_time'] if h and h['min_lap_time'] is not None else 0
    merged = _build_merged_laps(conn, race['id'], min_lap)
    laps_done = len(merged)

    if force or not merged:
        finish_time = now_iso
    else:
        finish_time = merged[-1]['time']

    cat_id = conn.execute("SELECT category_id FROM participants WHERE id = ?", (race['participant_id'],)).fetchone()['category_id']
    leader_row = conn.execute(
        "SELECT MAX(laps_count) FROM (SELECT COUNT(*) as laps_count FROM laps JOIN races ON races.id = laps.race_id "
        "WHERE races.heat_id = ? AND races.status = 'ok' AND races.participant_id IN (SELECT id FROM participants WHERE category_id = ?) GROUP BY races.id)",
        (race['heat_id'], cat_id)
    ).fetchone()
    laps_behind = max(0, (leader_row[0] if leader_row and leader_row[0] else laps_done) - laps_done)
    conn.execute("UPDATE races SET finish_time = ?, status = 'ok', laps_behind = ? WHERE id = ?", (finish_time, laps_behind, race['id']))

    finished_count = conn.execute(
        "SELECT COUNT(*) FROM races WHERE heat_id = ? AND status = 'ok' AND participant_id IN (SELECT id FROM participants WHERE category_id = ?)",
        (race['heat_id'], cat_id)
    ).fetchone()[0]

    h2 = conn.execute('SELECT finish_on_leader FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()
    if h2 and h2['finish_on_leader'] and finished_count == 1:
        others = conn.execute("SELECT id FROM races WHERE heat_id = ? AND status = 'running' AND participant_id IN (SELECT id FROM participants WHERE category_id = ?)", (race['heat_id'], cat_id)).fetchall()
        for o in others:
            o_laps = len(_build_merged_laps(conn, o['id'], min_lap))
            conn.execute("UPDATE races SET laps_total = ? WHERE id = ?", (o_laps + 1, o['id']))
    maybe_finish_heat(conn, race['heat_id'])

def _force_finish_heat(conn, hid, dnf_ids=None, dns_ids=None):
    h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
    if not h or h['status'] != 'running': return False
    dnf_ids = set(dnf_ids or [])
    dns_ids = set(dns_ids or [])
    races = conn.execute('SELECT r.*, p.category_id FROM races r JOIN participants p ON p.id = r.participant_id WHERE r.heat_id = ?', (hid,)).fetchall()
    lap_counts = _race_lap_counts(conn, [r['id'] for r in races])
    mark_counts = _race_mark_counts(conn, [r['id'] for r in races])
    cat_max_laps = {}
    for r in races:
        if r['category_id'] not in cat_max_laps or lap_counts[r['id']] > cat_max_laps[r['category_id']]:
            cat_max_laps[r['category_id']] = lap_counts[r['id']]
    for r in races:
        if r['status'] != 'running': continue
        if r['id'] in dnf_ids:
            conn.execute("UPDATE races SET status = 'dnf', laps_behind = 0 WHERE id = ?", (r['id'],))
            continue
        if r['id'] in dns_ids:
            if mark_counts.get(r['id'], 0):
                # участник уже отметился — DNS неверен, это DNF
                conn.execute("UPDATE races SET status = 'dnf', laps_behind = 0 WHERE id = ?", (r['id'],))
            else:
                conn.execute("UPDATE races SET status = 'dns', finish_time = NULL, laps_behind = 0 WHERE id = ?", (r['id'],))
                conn.execute("UPDATE heat_participants SET status = 'dns' WHERE heat_id = ? AND participant_id = ?",
                             (hid, r['participant_id']))
            continue
        laps = lap_counts[r['id']]
        cat_max = cat_max_laps.get(r['category_id'], 0)
        if cat_max == 0:
            conn.execute("UPDATE races SET status = 'dnf', laps_behind = 0 WHERE id = ?", (r['id'],))
            continue
        conn.execute("UPDATE races SET laps_total = ? WHERE id = ?", (cat_max, r['id']))
        if laps >= cat_max:
            last_lap = conn.execute('SELECT lap_time FROM laps WHERE race_id = ? ORDER BY lap_number DESC LIMIT 1', (r['id'],)).fetchone()
            conn.execute("UPDATE races SET status = 'ok', finish_time = ?, laps_behind = 0 WHERE id = ?", (last_lap['lap_time'] if last_lap else r['start_time'], r['id']))
        else:
            conn.execute("UPDATE races SET status = 'lapped', laps_behind = ? WHERE id = ?", (cat_max - laps, r['id']))
    conn.execute("UPDATE heats SET status = 'finished', finished_at = ? WHERE id = ?", (datetime.now().isoformat(), hid))
    return True

def _count_races(races):
    """Счётчики статусов заездов: total, running, ok, dnf, lapped."""
    counts = {'total': len(races), 'running': 0, 'ok': 0, 'dnf': 0, 'lapped': 0}
    for r in races:
        status = r.get('status')
        if status in counts:
            counts[status] += 1
    return counts

def _assign_category_gaps(races):
    """Проставляет gap_display/gap_kind внутри одной категории.

    Для финишировавших сравниваем итоговое время, для едущих — время
    прохождения последнего общего круга. DNF/DNS и участники без кругов
    отставание не получают.
    """
    def has_time(r):
        st = r.get('sort_time')
        return st is not None and math.isfinite(st)

    def finished(r):
        return r.get('status') == 'ok' and has_time(r)

    def elapsed_at(r, lap_no):
        """Накопленное время на общем круге (1-based)."""
        laps = r.get('laps') or []
        if lap_no < 1 or lap_no > len(laps):
            return None
        value = laps[lap_no - 1].get('elapsed_seconds')
        return value if value is not None and math.isfinite(value) else None

    leader = None
    for r in races:
        if not r['laps']:
            continue
        if leader is None:
            leader = r
            continue
        better = False
        if len(r['laps']) > len(leader['laps']):
            better = True
        elif len(r['laps']) == len(leader['laps']):
            if finished(r) and not finished(leader):
                better = True
            elif finished(r) and finished(leader) and r['sort_time'] < leader['sort_time']:
                better = True
            elif (not finished(r) and not finished(leader)
                  and has_time(r) and has_time(leader)
                  and r['sort_time'] < leader['sort_time']):
                better = True
        if better:
            leader = r

    leader_ok = bool(leader and finished(leader))
    for r in races:
        gap, kind = '', ''
        status = r.get('status')
        if leader and r['laps'] and status in ('ok', 'running', 'lapped'):
            if r['id'] == leader['id']:
                if leader_ok:
                    gap, kind = 'лидер', 'leader'
                else:
                    gap, kind = 'лидер', 'leader-running'
            else:
                if status == 'running' and not finished(r):
                    # Для едущих сравниваем последний общий круг, а не
                    # количество кругов: иначе отставший на круг получает
                    # бессмысленное «+1 кр.» вместо реального времени.
                    common_laps = min(len(leader['laps']), len(r['laps']))
                    leader_elapsed = elapsed_at(leader, common_laps)
                    r_elapsed = elapsed_at(r, common_laps)
                    if leader_elapsed is not None and r_elapsed is not None:
                        diff = r_elapsed - leader_elapsed
                        if diff >= 0.05:
                            gap = f'+{diff:.1f}' if diff < 60 else '+' + format_secs_short(diff)
                            kind = 'time'
                elif leader_ok and finished(r):
                    diff = r['sort_time'] - leader['sort_time']
                    if diff >= 0.05:
                        gap = f'+{diff:.1f}' if diff < 60 else '+' + format_secs_short(diff)
                        kind = 'time'
                else:
                    lap_diff = len(leader['laps']) - len(r['laps'])
                    if lap_diff > 0:
                        gap, kind = f'+{lap_diff} кр.', 'laps'
        r['gap_display'] = gap
        r['gap_kind'] = kind
    return races

def _race_lap_counts(conn, race_ids):
    result = {rid: 0 for rid in race_ids}
    if not race_ids: return result
    placeholders = ','.join('?' * len(race_ids))
    for r in conn.execute(f'SELECT race_id, COUNT(*) as c FROM laps WHERE race_id IN ({placeholders}) GROUP BY race_id', race_ids).fetchall():
        result[r['race_id']] = r['c']
    return result

def _race_mark_counts(conn, race_ids):
    """Все отметки участника: круги и отметки отсечек.

    Используется для проверки «участник без отметок» перед DNS: у того, кто
    успел отметиться, DNS уже неверен — это DNF.
    """
    result = {rid: 0 for rid in race_ids}
    if not race_ids: return result
    placeholders = ','.join('?' * len(race_ids))
    # race_splits может отсутствовать в очень старой базе — не роняем проверку
    for table in ('laps', 'race_splits'):
        try:
            rows = conn.execute(
                f'SELECT race_id, COUNT(*) AS c FROM {table} '
                f'WHERE race_id IN ({placeholders}) GROUP BY race_id', race_ids).fetchall()
        except sqlite3.OperationalError:
            continue
        for r in rows:
            result[r['race_id']] = result.get(r['race_id'], 0) + r['c']
    return result

def _running_itt_heat(conn, cid):
    """Активный старт разделки (последний запущенный)."""
    return conn.execute(
        "SELECT * FROM heats WHERE competition_id = ? AND status = 'running' "
        "ORDER BY heat_number DESC LIMIT 1", (cid,)).fetchone()

def _manual_start_queue(conn, hid):
    """Участники старта, которые ещё не стартовали.

    Порядок: ручная расстановка (sort_order), затем — по спецификации сортировки
    старта (см. _heat_sort_spec): ключи слева направо, каждый со своим направлением.
    """
    heat = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
    spec = _heat_sort_spec(heat) if heat is not None else _parse_sort_spec('')
    parts = ['COALESCE(hp.sort_order, 1000000)']
    for mode, direction in spec:
        desc = ' DESC' if direction == 'desc' else ''
        if mode == 'category':
            parts += ['(c.id IS NULL)', f'COALESCE(c.sort_order, c.id){desc}', f'p.number{desc}']
        elif mode == 'name':
            parts.append(f'p.full_name COLLATE NOCASE{desc}')
        elif mode == 'rating':
            parts.append(f'COALESCE(hp.rating, 0){desc}')
        else:
            parts.append(f'p.number{desc}')
    order_by = ', '.join(parts)
    rows = conn.execute(
        'SELECT hp.participant_id, hp.sort_order, p.number, p.full_name, '
        '       p.category_id, c.name AS category_name, COALESCE(c.laps_total, 1) AS laps_total '
        'FROM heat_participants hp '
        'JOIN participants p ON p.id = hp.participant_id '
        'LEFT JOIN categories c ON c.id = p.category_id '
        "WHERE hp.heat_id = ? AND hp.status = 'active' AND p.number IS NOT NULL "
        '  AND NOT EXISTS (SELECT 1 FROM races r WHERE r.heat_id = hp.heat_id '
        '                  AND r.participant_id = hp.participant_id) '
        f'ORDER BY {order_by} LIMIT ?', (hid, 50)).fetchall()
    if heat is not None and (heat['kind'] if 'kind' in heat.keys() else 'single') == 'triathlon':
        comp_id = heat['competition_id'] if 'competition_id' in heat.keys() else None
        out = []
        for r in rows:
            d = dict(r)
            d['laps_total'] = triathlon.first_stage_laps_for_category(
                conn, comp_id, r['category_id'])
            out.append(d)
        rows = out
    return rows

def _manual_start_state(conn, cid):
    """Состояние табло раздельного старта."""
    comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
    interval = _itt_interval()
    state = {
        'ok': True,
        'format': _comp_format(comp),
        'interval': interval,
        'sound': get_cached_setting('itt_countdown_sound', '1') == '1',
        'now_ts': time.time(),
        'heat': None,
        'queue': [],
        'next': None,
        'last': [],
        'planned_ts': None,
        'total': 0, 'started': 0, 'finished': 0, 'dns': 0, 'waiting': 0,
        'mode': 'none', 'undo_target': None,
        'triathlon': False, 'stages': [], 'current_stage': None,
    }
    if comp is None:
        return state
    heat = _running_itt_heat(conn, cid)
    state['mode'] = 'running' if heat else 'none'
    if not heat:
        # до запуска старта табло показывает очередь следующего старта — можно переставить порядок
        heat = conn.execute(
            "SELECT * FROM heats WHERE competition_id = ? AND status = 'pending' AND format = 'itt' "
            'ORDER BY heat_number ASC LIMIT 1', (cid,)).fetchone()
        if heat:
            state['mode'] = 'preview'
    if not heat:
        return state
    hid = heat['id']
    state['heat'] = {'id': hid, 'number': heat['heat_number'], 'status': heat['status'],
                     'name': heat['name'] or '', 'started_at': heat['started_at'],
                     'kind': (heat['kind'] if 'kind' in heat.keys() else 'single') or 'single',
                     'start_order': (heat['start_order'] if 'start_order' in heat.keys() else 'number') or 'number'}

    rows = conn.execute(
        'SELECT hp.participant_id, hp.status AS hp_status, p.number, p.full_name, c.name AS category_name, '
        '       (SELECT r.id FROM races r WHERE r.heat_id = hp.heat_id AND r.participant_id = hp.participant_id) AS race_id, '
        '       (SELECT r.start_time FROM races r WHERE r.heat_id = hp.heat_id AND r.participant_id = hp.participant_id) AS start_time, '
        '       (SELECT r.status FROM races r WHERE r.heat_id = hp.heat_id AND r.participant_id = hp.participant_id) AS race_status '
        'FROM heat_participants hp '
        'JOIN participants p ON p.id = hp.participant_id '
        'LEFT JOIN categories c ON c.id = p.category_id '
        'WHERE hp.heat_id = ? AND p.number IS NOT NULL ORDER BY p.number', (hid,)).fetchall()

    waiting_rows = _manual_start_queue(conn, hid)
    waiting = waiting_rows
    started = [r for r in rows if r['race_id'] is not None and (r['race_status'] or '') != 'dns']
    dns = [r for r in rows if (r['hp_status'] == 'dns') or (r['race_status'] or '') == 'dns']
    finished = [r for r in started if (r['race_status'] or '') == 'ok']

    state['total'] = len(rows)
    state['waiting'] = len(waiting)
    state['started'] = len(started)
    state['finished'] = len(finished)
    state['dns'] = len(dns)
    state['queue'] = [{'pid': r['participant_id'], 'number': r['number'], 'name': r['full_name'],
                       'category': r['category_name'] or '',
                       'laps': r['laps_total'] or 1} for r in waiting[:8]]
    state['next'] = state['queue'][0] if state['queue'] else None

    last_rows = conn.execute(
        'SELECT r.start_time, r.status, p.number, p.full_name FROM races r '
        'JOIN participants p ON p.id = r.participant_id '
        "WHERE r.heat_id = ? AND r.status != 'dns' "
        'ORDER BY r.start_time DESC LIMIT 8', (hid,)).fetchall()
    state['last'] = [{'number': r['number'], 'name': r['full_name'],
                      'time': (r['start_time'] or '')[11:19],
                      'finished': r['status'] == 'ok'} for r in last_rows]

    # кто будет отменён кнопкой «↶» — последний стартовавший и ещё едущий
    undo_row = conn.execute(
        'SELECT p.number, p.full_name FROM races r JOIN participants p ON p.id = r.participant_id '
        "WHERE r.heat_id = ? AND r.status = 'running' ORDER BY r.start_time DESC LIMIT 1", (hid,)).fetchone()
    state['undo_target'] = ({'number': undo_row['number'], 'name': undo_row['full_name']}
                            if undo_row else None)

    if started and waiting:
        times = []
        for r in started:
            try:
                times.append(datetime.fromisoformat(r['start_time']).timestamp())
            except (TypeError, ValueError):
                pass
        if times:
            state['planned_ts'] = max(times) + interval
    heat_kind = heat['kind'] if 'kind' in heat.keys() else 'single'
    if (heat_kind or 'single') == 'triathlon':
        _fill_triathlon_start_state(conn, heat, state)
    return state


def _fill_triathlon_start_state(conn, heat, state):
    """Этапы триатлонного старта для табло: подписи, статусы, массовые старты."""
    hid = heat['id']
    stage_rows = triathlon.distance_stages_of_heat(conn, hid)
    rs_rows = conn.execute(
        'SELECT rs.*, ds.ord, ds.distance_id FROM race_stages rs '
        'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
        'JOIN races r ON r.id = rs.race_id '
        'WHERE r.heat_id = ? ORDER BY ds.ord, rs.race_id', (hid,)).fetchall()
    by_race = {}
    by_stage = {}
    for r in rs_rows:
        by_race.setdefault(r['race_id'], {})[r['ord']] = r['status']
        by_stage.setdefault(r['distance_stage_id'], []).append(r)
    heat_fmt = (heat['format'] if 'format' in heat.keys() else 'mass') or 'mass'
    stages = []
    for s in stage_rows:
        rows = by_stage.get(s['id'], [])
        pending = sum(1 for r in rows if r['status'] == 'pending')
        running = sum(1 for r in rows if r['status'] == 'running')
        finished = sum(1 for r in rows if r['status'] == 'finished')
        eligible = 0
        for r in rows:
            if r['status'] != 'pending':
                continue
            if s['ord'] == 1 or by_race.get(r['race_id'], {}).get(s['ord'] - 1) == 'finished':
                eligible += 1
        stage_mode = ('individual' if int(s['ord']) >= 2
                      else ('mass' if heat_fmt == 'mass' else 'individual'))
        stages.append({
            'id': s['id'], 'ord': s['ord'],
            'sport_label': triathlon.stage_sport_label(s['sport'], s['lap_name']),
            'start_mode': stage_mode,
            'start_mode_label': triathlon.START_MODE_LABELS.get(stage_mode, ''),
            'pending': pending, 'running': running, 'finished': finished,
            'eligible': eligible,
            'status': ('running' if running else
                       ('finished' if rows and finished == len(rows) else 'pending')),
        })
    state['triathlon'] = True
    state['stages'] = stages
    cur = None
    for s in stages:
        if s['status'] == 'running' or s['eligible']:
            cur = s
            break
    state['current_stage'] = cur or (stages[0] if stages else None)

def _heat_start_rows(conn, heat):
    """Участники старта в порядке старта: позиция, план/факт время, статус."""
    hid = heat['id']
    try:
        spec = _heat_sort_spec(heat)
    except Exception:
        spec = _parse_sort_spec('')
    rows = conn.execute(
        'SELECT hp.participant_id, hp.status AS hp_status, hp.sort_order, hp.rating, '
        '       p.number, p.full_name, p.birth_year, p.city, p.team, '
        "       COALESCE(c.name, '') AS category_name, COALESCE(c.laps_total, 1) AS category_laps, "
        '       c.sort_order AS cat_sort, '
        '       r.id AS race_id, r.status AS race_status, r.start_time, r.finish_time '
        'FROM heat_participants hp '
        'JOIN participants p ON p.id = hp.participant_id '
        'LEFT JOIN categories c ON c.id = p.category_id '
        'LEFT JOIN races r ON r.heat_id = hp.heat_id AND r.participant_id = hp.participant_id '
        'WHERE hp.heat_id = ?', (hid,)).fetchall()
    mark_counts = _race_mark_counts(
        conn, [r['race_id'] for r in rows if r['race_id'] is not None])

    def auto_key(mode):
        if mode == 'category':
            return lambda r: (r['cat_sort'] if r['cat_sort'] is not None else 1000000)
        if mode == 'name':
            return lambda r: (r['full_name'] or '').lower()
        if mode == 'rating':
            return lambda r: (r['rating'] or 0)
        return lambda r: (r['number'] or 0)

    started, manual, auto, dns = [], [], [], []
    for r in rows:
        is_dns = (r['hp_status'] == 'dns') or ((r['race_status'] or '') == 'dns')
        if is_dns:
            dns.append(r)
        elif r['race_id'] is not None:
            started.append(r)
        elif r['sort_order'] is not None:
            manual.append(r)
        else:
            auto.append(r)
    started.sort(key=lambda r: r['start_time'] or '')
    manual.sort(key=lambda r: int(r['sort_order'] or 0))
    for mode, direction in reversed(spec):
        auto.sort(key=auto_key(mode), reverse=(direction == 'desc'))
    dns.sort(key=lambda r: r['number'] or 0)
    rows = started + manual + auto + dns
    interval = _itt_interval()
    is_itt = _heat_format(heat) == 'itt'
    start_at = None
    try:
        if heat['start_at']:
            start_at = datetime.fromisoformat(heat['start_at'])
    except (KeyError, IndexError, TypeError, ValueError):
        start_at = None

    out, position = [], 0
    for r in rows:
        is_dns = (r['hp_status'] == 'dns') or ((r['race_status'] or '') == 'dns')
        race_status = (r['race_status'] or '') if r['race_id'] is not None else ''
        if is_dns:
            status = 'dns'
        elif race_status in ('ok', 'dnf', 'lapped'):
            status = 'finished'
        elif race_status == 'running':
            status = 'running'
        else:
            status = 'waiting'
        planned = ''
        if not is_dns:
            position += 1
            if start_at is not None:
                if is_itt:
                    planned = (start_at + timedelta(seconds=interval * (position - 1))).strftime('%H:%M:%S')
                else:
                    planned = start_at.strftime('%H:%M:%S')
        actual = (r['start_time'] or '')[11:19] if r['race_id'] is not None and not is_dns else ''
        try:
            rating_value = int(float(r['rating'] or 0))
        except (TypeError, ValueError):
            rating_value = 0
        out.append({
            'participant_id': r['participant_id'],
            'position': position if not is_dns else None,
            'number': r['number'],
            'rating': rating_value,
            'rating_display': str(rating_value) if rating_value else '—',
            'full_name': r['full_name'],
            'birth_year': r['birth_year'],
            'category': r['category_name'] or '',
            'laps': r['category_laps'] or 1,
            'city': r['city'] or '',
            'team': r['team'] or '',
            'status': status,
            'manual': (r['sort_order'] is not None) and status == 'waiting',
            'planned_display': planned,
            'actual_display': actual,
            'has_marks': bool(mark_counts.get(r['race_id'], 0)) if r['race_id'] is not None else False,
            'finish_display': (r['finish_time'] or '')[11:19] if status == 'finished' else '',
        })
    return out

def _heat_startlist_data(conn, heat, comp):
    """Данные стартового протокола."""
    rows = _heat_start_rows(conn, heat)
    total = sum(1 for r in rows if r['status'] != 'dns')
    started = sum(1 for r in rows if r['status'] in ('running', 'finished'))
    finished = sum(1 for r in rows if r['status'] == 'finished')
    groups, order = {}, []
    for r in rows:
        name = r['category'] or 'Без категории'
        if name not in groups:
            groups[name] = []
            order.append(name)
        groups[name].append(r)
    return {
        'category_groups': [{'name': name, 'rows': groups[name]} for name in order],
        'heat': {
            'id': heat['id'],
            'number': heat['heat_number'],
            'name': heat['name'] or '',
            'status': heat['status'],
            'format': _heat_format(heat),
            'interval': _itt_interval(),
            'start_at': _fmt_start_at(heat['start_at'] if 'start_at' in heat.keys() else None),
            'started_display': (heat['started_at'] or '')[11:19] if heat['started_at'] else '',
        },
        'competition': comp['name'] if comp else '',
        'rows': rows,
        'total': total,
        'started': started,
        'finished': finished,
        'date_display': datetime.now().strftime('%d.%m.%Y'),
    }

def _find_heat_by_token(token):
    """Ищет старт по токену во всех базах соревнований."""
    if not token:
        return None
    try:
        reg = _registry_load()
    except Exception:
        return None
    for entry in reg.get('competitions', []):
        path = _comp_db_path(entry)
        if not os.path.exists(path):
            continue
        conn = None
        try:
            conn = _connect(path)
            h = conn.execute('SELECT * FROM heats WHERE startlist_token = ?', (token,)).fetchone()
            if h:
                comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (h['competition_id'],)).fetchone()
                if comp:
                    return conn, h, comp
        except sqlite3.Error:
            pass
        if conn is not None:
            conn.close()
    return None

def _build_results_detail(conn, hid, cat_filter_id=None, heat_row=None,
                          penalties_map=None):
    # hid может быть списком: после разделения группы (C9) одна категория может
    # жить в нескольких стартах — тогда объединяем их результаты в один протокол.
    hids = list(hid) if isinstance(hid, (list, tuple)) else [hid]
    if heat_row is None:
        heat_row = conn.execute('SELECT * FROM heats WHERE id = ?', (hids[0],)).fetchone()
    heat_fmt = _heat_format(heat_row)
    if penalties_map is None and heat_row is not None:
        penalties_map, _ = _load_penalties_by_comp(conn, heat_row['competition_id'])
    penalties_map = penalties_map or {}
    ph = ','.join('?' * len(hids))
    q = f'''SELECT r.*, p.number, p.full_name, p.birth_year, p.gender, c.id AS category_id, c.name AS category_name, c.laps_total AS category_laps, c.distance_id AS category_distance_id, c.sort_order AS category_sort,
                   h.kind AS kind, h.transit_mode AS transit_mode, h.auto_next_start AS auto_next_start
           FROM races r JOIN participants p ON p.id = r.participant_id LEFT JOIN categories c ON c.id = p.category_id LEFT JOIN heats h ON h.id = r.heat_id WHERE r.heat_id IN ({ph})'''
    params = list(hids)
    if cat_filter_id is not None:
        q += ' AND p.category_id = ?'; params.append(cat_filter_id)
    q += ' ORDER BY p.number'
    rows = conn.execute(q, params).fetchall()
    laps_map = _load_laps_by_race(conn, [row['id'] for row in rows])

    grouped = {}
    for row in rows:
        prepared = prepare_race(row, conn, laps_map.get(row['id'], []),
                                penalties_map.get(row['id'], []))
        cat_id = row['category_id']; cat_name = row['category_name'] or 'Без категории'; cat_laps = row['category_laps'] or prepared['laps_total'] or 1
        key = cat_id if cat_id is not None else 0
        if key not in grouped:
            grouped[key] = {'id': cat_id, 'name': cat_name, 'laps_total': cat_laps,
                            'distance_id': row['category_distance_id'],
                            'sort': row['category_sort'], 'races': []}
        grouped[key]['races'].append(prepared)

    blocks = []
    for cat in sorted(grouped.values(),
                      key=lambda g: (g['id'] is None, g['sort'] if g['sort'] is not None else 0,
                                     (g['name'] or '').lower())):
        races = cat['races']
        def _rank(r):
            return {'ok': 0, 'running': 0, 'lapped': 0, 'dnf': 1, 'dns': 2, 'dsq': 3}.get(r['status'], 3)
        races.sort(key=lambda r: (_rank(r), -len(r['laps']), r.get('sort_time', float('inf')), r['number']))
        leader = next((r for r in races if r['status'] == 'ok'), None)
        max_laps = max(cat['laps_total'], max(len(r['laps']) for r in races))
        cat['laps_total'] = max_laps

        tri_columns = _triathlon_stage_columns(
            races, conn=conn, distance_id=cat.get('distance_id'))
        rows_data = []
        for r in races:
            tri_cells = []
            if tri_columns and r.get('is_triathlon'):
                for value in _triathlon_cell_seconds(r, tri_columns):
                    if isinstance(value, (int, float)):
                        tri_cells.append(format_secs_short(value))
                    elif value:
                        tri_cells.append(str(value))
                    else:
                        tri_cells.append('')
            lap_cells = [{
                'cumulative': format_secs_short(l['elapsed_seconds']),
                'split': format_secs_short(l['split_seconds']),
                'source': l.get('source', 'M'),
                'user': l.get('user'),
            } for l in r['laps']]
            while len(lap_cells) < max_laps: lap_cells.append(None)

            if r['status'] == 'ok':
                total_short = format_secs_short(r['sort_time']) if r['sort_time'] != float('inf') else '—'
                total_display = total_short
                if leader and r['id'] == leader['id']: gap = '—'
                elif leader and leader['sort_time'] is not None:
                    gap = f"+{r['laps_behind']} кр." if r['laps_behind'] > 0 else ('+' + format_secs_short(r['sort_time'] - leader['sort_time']) if r['sort_time'] - leader['sort_time'] > 0.0005 else '—')
                else: gap = ''
            elif r['status'] == 'lapped':
                total_display = '—'; gap = f"+{r['laps_behind']} кр."
            elif r['status'] in ('dnf', 'dns', 'dsq'):
                total_display = r['status'].upper(); gap = ''
            else:
                total_display = '—'; gap = ''
            row_data = {'race': r, 'laps': lap_cells, 'total_display': total_display, 'gap_display': gap,
                        'start_display': (r['start_time'] or '')[11:19],
                        'finish_display': ((r.get('finish_time') or '')[11:19] if r['status'] == 'ok' else ''),
                        'laps_done': len(r['laps']),
                        'laps_total': r.get('planned_laps') or r['laps_total'] or 1,
                        'place': sum(1 for x in rows_data if x['race']['status'] == 'ok') + (1 if r['status'] == 'ok' else 0)}
            if tri_columns:
                row_data['triathlon_cells'] = tri_cells
            rows_data.append(row_data)

        # «Место (сейчас)»: внутри категории, по возрастанию времени —
        # финишировавшие по итоговому, едущие по «в пути»
        now_dt = datetime.now()
        for x in rows_data:
            race = x['race']
            secs = None
            if race['status'] == 'ok':
                st = race.get('sort_time')
                if st is not None and st != float('inf'):
                    secs = st
                elif race.get('finish_time') and race.get('start_time'):
                    try:
                        secs = (datetime.fromisoformat(race['finish_time'])
                                - datetime.fromisoformat(race['start_time'])).total_seconds()
                    except (TypeError, ValueError):
                        secs = None
            elif race['status'] == 'running' and race.get('start_time'):
                # оценка по факту последнего пройденного круга: темп × план
                laps = race.get('laps') or []
                if laps:
                    done = len(laps)
                    total = race.get('planned_laps') or race['laps_total'] or done
                    secs = laps[-1]['elapsed_seconds'] * total / done
            x['live_seconds'] = secs
        ranked = sorted([x for x in rows_data if x['live_seconds'] is not None],
                        key=lambda x: (x['live_seconds'], x['race']['number'] or 0))
        for i, x in enumerate(ranked, start=1):
            x['place_now'] = i
        for x in rows_data:
            x.setdefault('place_now', None)

        block_data = {'category': cat, 'laps_total': max_laps, 'rows': rows_data,
                      'format': heat_fmt}
        if tri_columns:
            block_data['is_triathlon'] = True
            block_data['triathlon_columns'] = tri_columns
        blocks.append(block_data)
    # Ф3: общие места (внутри старта, среди всех категорий) по итогу триатлона.
    if any(b.get('is_triathlon') for b in blocks):
        overall_map = None
        if cat_filter_id is not None:
            # В режиме категории строки отфильтрованы — для общего места
            # независимо пересчитываем все заезды этих стартов.
            q_all = f'''SELECT r.*, p.number, p.full_name, p.birth_year, p.gender, c.id AS category_id, c.name AS category_name, c.laps_total AS category_laps, c.sort_order AS category_sort,
                   h.kind AS kind, h.transit_mode AS transit_mode, h.auto_next_start AS auto_next_start
                   FROM races r JOIN participants p ON p.id = r.participant_id LEFT JOIN categories c ON c.id = p.category_id LEFT JOIN heats h ON h.id = r.heat_id WHERE r.heat_id IN ({ph}) ORDER BY p.number'''
            all_rows = conn.execute(q_all, list(hids)).fetchall()
            laps_all = _load_laps_by_race(conn, [row['id'] for row in all_rows])
            by_heat_all = {}
            for row in all_rows:
                pr = prepare_race(row, conn, laps_all.get(row['id'], []),
                                  penalties_map.get(row['id'], []))
                if pr.get('is_triathlon'):
                    by_heat_all.setdefault(pr.get('heat_id'), []).append(pr)
            overall_map = {}
            for races_all in by_heat_all.values():
                finished = sorted(
                    [r for r in races_all if r.get('status') == 'ok'],
                    key=lambda r: (r.get('sort_time', float('inf')), r.get('number') or 0))
                for i, r in enumerate(finished, start=1):
                    overall_map[r['id']] = i
        if overall_map is not None:
            for block in blocks:
                for x in block['rows']:
                    race = x['race']
                    if race.get('is_triathlon'):
                        race['place_overall'] = overall_map.get(race['id'])
        else:
            by_heat = {}
            for block in blocks:
                for x in block['rows']:
                    race = x['race']
                    if race.get('is_triathlon'):
                        by_heat.setdefault(race.get('heat_id'), []).append(race)
            for races_all in by_heat.values():
                finished = sorted(
                    [r for r in races_all if r.get('status') == 'ok'],
                    key=lambda r: (r.get('sort_time', float('inf')), r.get('number') or 0))
                for i, r in enumerate(finished, start=1):
                    r['place_overall'] = i
    # порядок категорий задан categories.sort_order (см. сортировку grouped выше)
    return blocks

def _build_races_heats(conn, cid):
    """Старты со всеми заездами — для страницы «Старт» и её автообновления."""
    # штрафы всего соревнования — один запрос на страницу вместо запроса на заезд
    penalties_map, _ = _load_penalties_by_comp(conn, cid)
    heats_data = []
    for h in conn.execute('SELECT * FROM heats WHERE competition_id = ? ORDER BY heat_number', (cid,)).fetchall():
        hd = dict(h)
        heat_cats = [dict(c) for c in conn.execute('SELECT c.* FROM categories c JOIN heat_categories hc ON hc.category_id = c.id WHERE hc.heat_id = ? ORDER BY COALESCE(c.sort_order, c.id), c.name', (h['id'],)).fetchall()]
        has_uncategorized = conn.execute(
            'SELECT 1 FROM heat_participants hp JOIN participants p ON p.id = hp.participant_id '
            'WHERE hp.heat_id = ? AND p.category_id IS NULL LIMIT 1', (h['id'],)).fetchone()
        if has_uncategorized:
            heat_cats.append({'id': 0, 'name': 'Без категории', 'laps_total': 1})
        hd['categories'] = heat_cats
        hd['checkpoints'] = [dict(r) for r in heat_checkpoint_rows(conn, h['id'])]
        hd['scheduled_participants'] = conn.execute(
            "SELECT p.id, p.number, p.full_name, COALESCE(c.name, 'Без категории') AS category_name, hp.status "
            'FROM participants p JOIN heat_participants hp ON hp.participant_id = p.id '
            'LEFT JOIN categories c ON c.id = p.category_id '
            'WHERE hp.heat_id = ? ORDER BY hp.status, p.number', (h['id'],)).fetchall()
        hd['available_participants'] = conn.execute(
            "SELECT p.id, p.number, p.full_name, p.category_id, "
            "COALESCE(c.name, 'Без категории') AS category_name "
            'FROM participants p LEFT JOIN categories c ON c.id = p.category_id '
            'WHERE p.competition_id = ? AND p.number IS NOT NULL AND p.category_id IS NOT NULL '
            'AND p.id NOT IN ('
            '  SELECT hp.participant_id FROM heat_participants hp '
            '  JOIN heats h2 ON h2.id = hp.heat_id '
            "  WHERE hp.status = 'active' AND h2.status IN ('pending', 'running') "
            '  AND h2.id != ?'
            ') '
            "AND p.id NOT IN (SELECT participant_id FROM heat_participants "
            "                 WHERE heat_id = ? AND status = 'active') "
            'ORDER BY COALESCE(c.sort_order, c.id), p.number',
            (cid, h['id'], h['id'])).fetchall()
        race_rows = conn.execute(
            "SELECT r.*, p.number, p.full_name, p.birth_year, p.gender, p.category_id AS category_id, "
            "COALESCE(c.name, 'Без категории') AS category_name, c.sort_order AS category_sort, "
            "h.kind AS kind, h.transit_mode AS transit_mode, h.auto_next_start AS auto_next_start "
            'FROM races r JOIN participants p ON p.id = r.participant_id '
            'LEFT JOIN categories c ON c.id = p.category_id '
            'LEFT JOIN heats h ON h.id = r.heat_id WHERE r.heat_id = ? ORDER BY p.number', (h['id'],)).fetchall()

        laps_map = _load_laps_by_race(conn, [r['id'] for r in race_rows])
        hd['races'] = [prepare_race(r, conn, laps_map.get(r['id'], []),
                                    penalties_map.get(r['id'], []))
                       for r in race_rows]

        hd['category_groups'] = []
        if h['status'] == 'finished':
            multi_cat = len(hd['categories']) > 1
            hd['races'].sort(key=lambda r: (
                ((r['category_sort'] if r['category_sort'] is not None else 10 ** 9,
                  r['category_name'] or '') if multi_cat else ())
                + (2 if r['status'] == 'dnf' else (3 if r['status'] == 'dns' else (4 if r['status'] == 'dsq' else 0)),
                   -len(r['laps']), r.get('sort_time', float('inf')), r['number'])))
            if multi_cat:
                for r in hd['races']:
                    name = r.get('category_name') or 'Без категории'
                    key = (r.get('category_sort') if r.get('category_sort') is not None else 10 ** 9,
                           name)
                    if not hd['category_groups'] or hd['category_groups'][-1]['key'] != key:
                        hd['category_groups'].append({'key': key, 'name': name, 'races': []})
                    hd['category_groups'][-1]['races'].append(r)
        hd['races_total'] = sum(1 for r in hd['races'] if r['status'] != 'dns')
        hd['races_finished'] = sum(1 for r in hd['races'] if r['status'] in ('ok', 'dnf', 'lapped'))
        if h['started_at']:
            st = datetime.fromisoformat(h['started_at'])
            hd['started_display'] = st.strftime('%H:%M:%S')
            hd['started_dt_local'] = st.strftime('%Y-%m-%dT%H:%M:%S')
            hd['started_epoch_ms'] = int(st.timestamp() * 1000)
        else:
            hd['started_display'] = None
            hd['started_dt_local'] = None
            hd['started_epoch_ms'] = None
        hd['running_list'] = [{'id': r['id'], 'number': r['number'], 'name': r['full_name'],
                               'laps': len(r['laps']), 'total': r['laps_total']}
                              for r in hd['races'] if r['status'] == 'running']

        hd['is_itt'] = _heat_format(h) == 'itt'
        hd['start_order'] = (hd.get('start_order') or 'number')
        hd['start_dir'] = (hd.get('start_dir') or 'asc')
        hd['sort_spec'] = _sort_spec_view(_heat_sort_spec(h))
        hd['start_at_local'] = (hd.get('start_at') or '')[:16]
        hd['start_at_display'] = _fmt_start_at(hd.get('start_at'))
        # Плановая метка в unix-секундах: клиент считает обратный отсчёт от
        # серверного времени и не парсит datetime-local (таймзона неоднозначна).
        hd['start_at_ts'] = None
        hd['start_at_time'] = ''
        hd['start_delay_secs'] = None
        hd['start_delay_display'] = ''
        hd['start_delay_kind'] = ''
        if hd.get('start_at'):
            try:
                _start_at_dt = datetime.fromisoformat(hd['start_at'])
                hd['start_at_ts'] = _start_at_dt.timestamp()
                hd['start_at_time'] = _start_at_dt.strftime('%H:%M:%S')
            except (TypeError, ValueError):
                hd['start_at_ts'] = None
        # План/факт: насколько фактический старт разошёлся с плановым.
        if hd['start_at_ts'] is not None and hd.get('started_at'):
            try:
                _delay = int(round(datetime.fromisoformat(hd['started_at']).timestamp()
                                   - hd['start_at_ts']))
            except (TypeError, ValueError):
                _delay = None
            if _delay is not None:
                hd['start_delay_secs'] = _delay
                if _delay > 0:
                    hd['start_delay_display'] = '+%d:%02d' % (_delay // 60, _delay % 60)
                    hd['start_delay_kind'] = 'late'
                elif _delay < 0:
                    _abs_delay = abs(_delay)
                    hd['start_delay_display'] = '−%d:%02d' % (_abs_delay // 60, _abs_delay % 60)
                    hd['start_delay_kind'] = 'early'
                else:
                    hd['start_delay_display'] = '0:00'
                    hd['start_delay_kind'] = 'exact'
        hd['interval'] = _itt_interval()
        hd['start_rows'] = _heat_start_rows(conn, h)
        hd['order_manual'] = any(r['manual'] for r in hd['start_rows'])
        heats_data.append(hd)
    return heats_data

def _start_heat(conn, h):
    """Создаёт заезды старта и переводит его в running.

    Возвращает число активных участников или None, если запускать некого.
    """
    hid, cid = h['id'], h['competition_id']
    participants = conn.execute(
        'SELECT hp.participant_id, hp.status, COALESCE(c.laps_total, 1) AS laps_total FROM heat_participants hp '
        'JOIN participants p ON p.id = hp.participant_id '
        'LEFT JOIN categories c ON c.id = p.category_id '
        'WHERE hp.heat_id = ? AND p.number IS NOT NULL '
        'AND p.id NOT IN (SELECT participant_id FROM races WHERE competition_id = ?)',
        (hid, cid)).fetchall()
    if not participants: return None
    now_iso = datetime.now().isoformat(); active_count = 0
    is_itt = _heat_format(h) == 'itt'
    is_triathlon = triathlon.heat_kind(conn, hid) == 'triathlon'
    with conn:
        for p in participants:
            race_status = 'running' if p['status'] == 'active' else 'dns'
            if race_status == 'running': active_count += 1
            # разделка: заезд создаётся в момент старта участника, здесь — только DNS
            if is_itt and race_status == 'running':
                continue
            laps = p['laps_total'] or 1
            cur = conn.execute('INSERT INTO races (participant_id, competition_id, heat_id, laps_total, planned_laps, start_time, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
                               (p['participant_id'], cid, hid, laps, laps, now_iso, race_status))
            if is_triathlon:
                race_row = conn.execute('SELECT * FROM races WHERE id = ?',
                                        (cur.lastrowid,)).fetchone()
                triathlon.ensure_race_stages(conn, race_row, h)
        if active_count == 0:
            conn.execute("UPDATE heats SET status = 'finished', started_at = ?, finished_at = ? WHERE id = ?", (now_iso, now_iso, hid))
        else:
            conn.execute("UPDATE heats SET status = 'running', started_at = ? WHERE id = ?", (now_iso, hid))
    return active_count

def _build_heat_view(conn, h):
    """Готовит заезды старта: разбивка по категориям, отставание внутри группы, счётчики.

    Используется и страницей «Сейчас идёт», и публичным табло.
    """
    hd = dict(h)
    races = conn.execute('SELECT r.*, p.number, p.full_name, p.category_id, '
                         'c.name AS category_name, c.sort_order AS category_sort, '
                         'h.kind AS kind, h.transit_mode AS transit_mode, '
                         'h.auto_next_start AS auto_next_start '
                         'FROM races r JOIN participants p ON p.id = r.participant_id '
                         'LEFT JOIN categories c ON c.id = p.category_id '
                         'LEFT JOIN heats h ON h.id = r.heat_id '
                         'WHERE r.heat_id = ? ORDER BY p.number', (h['id'],)).fetchall()

    race_ids = [r['id'] for r in races]
    laps_map = _load_laps_by_race(conn, race_ids)
    penalties_map, _ = _load_penalties_by_comp(conn, h['competition_id'])
    prepared = []
    for r in races:
        if r['status'] == 'dns': continue
        pr = prepare_race(r, conn, laps_map.get(r['id'], []),
                          penalties_map.get(r['id'], []))
        pr['laps_count'] = len(pr['laps'])
        prepared.append(pr)

    # группируем по категориям: отставание считаем внутри своей группы
    groups = {}
    for r in prepared:
        key = r.get('category_id') or 0
        if key not in groups:
            groups[key] = {'id': key, 'name': r.get('category_name') or 'Без категории',
                           'sort': r.get('category_sort'), 'races': []}
        groups[key]['races'].append(r)

    for g in groups.values():
        _assign_category_gaps(g['races'])
        counts = _count_races(g['races'])
        g.update(total=counts['total'], running_count=counts['running'],
                 finished_count=counts['ok'], dnf_count=counts['dnf'], lapped_count=counts['lapped'])

    hd['races'] = prepared
    counts = _count_races(prepared)
    hd.update(total=counts['total'], running_count=counts['running'],
              finished_count=counts['ok'], dnf_count=counts['dnf'], lapped_count=counts['lapped'])
    hd['categories'] = sorted(
        groups.values(),
        key=lambda x: (x['id'] is None, x['sort'] if x['sort'] is not None else 0,
                       (x['name'] or '').lower()))
    hd['running_list'] = [{'id': r['id'], 'number': r['number'], 'name': r['full_name'],
                           'laps': len(r['laps']), 'total': r['laps_total']}
                          for r in prepared if r['status'] == 'running']
    hd['started_epoch_ms'] = None
    hd['race_elapsed_ms'] = None
    hd['race_elapsed_display'] = None
    if hd.get('started_at'):
        try:
            started = datetime.fromisoformat(hd['started_at'])
            hd['started_epoch_ms'] = int(started.timestamp() * 1000)
            finished_at = hd.get('finished_at')
            if hd.get('status') == 'finished':
                # Берём финиш последнего участника, а не момент, когда
                # система закрыла старт: он может быть на секунду позже.
                finish_times = []
                for x in prepared:
                    if x.get('status') == 'ok' and x.get('finish_time'):
                        try:
                            finish_times.append(datetime.fromisoformat(x['finish_time']))
                        except (TypeError, ValueError):
                            pass
                if finish_times:
                    end = max(finish_times)
                elif finished_at:
                    end = datetime.fromisoformat(finished_at)
                else:
                    end = datetime.now()
            else:
                end = datetime.now()
            # Округляем так же, как format_secs() в результатах участников,
            # иначе итог гонки может быть на секунду меньше последнего финиша.
            elapsed_secs = max(0, int(round((end - started).total_seconds())))
            hd['race_elapsed_ms'] = elapsed_secs * 1000
            hd['race_elapsed_display'] = (
                f'{elapsed_secs // 3600:02d}:'
                f'{(elapsed_secs % 3600) // 60:02d}:'
                f'{elapsed_secs % 60:02d}'
            )
        except (TypeError, ValueError):
            pass
    return hd