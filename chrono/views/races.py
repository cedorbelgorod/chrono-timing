# -*- coding: utf-8 -*-
"""Маршруты стартов, заездов, кругов и стартового протокола."""

import hashlib
import io
import json
import re
from datetime import datetime, timedelta

from flask import (Response, flash, jsonify, redirect, render_template, request, send_file,
                   session, url_for)
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from chrono.db import (_comp_db_path, _connect, _db_key, _get_competition, get_db)
from chrono.pdf import (_render_startlist_pdf)
from chrono.settings import (
    _comp_format, _heat_format, _itt_interval, get_cached_setting, set_cached_setting,
)
from chrono.timing import (
    DEFAULT_START_ORDER, _build_races_heats, _default_dir, _find_heat_by_token, _force_finish_heat, _format_sort_spec,
    _heat_sort_spec, _heat_startlist_data, _parse_sort_spec, _race_lap_counts, _race_mark_counts, _start_heat,
    maybe_finish_heat, SORT_MODES,
)
from chrono.utils import (_fmt_start_at, _new_startlist_token, format_secs)
from chrono.ratings import (_active_rating_column, _rating_for, _ratings_index)
from chrono.catalog import (_category_participants, _parse_duration)
from chrono.manual_helpers import (_log_timing)
from chrono.auth import PUBLIC_ENDPOINTS as _PUBLIC_ENDPOINTS
from chrono.checkpoints import list_checkpoints, set_heat_checkpoints
from chrono.results_helpers import (_base_url, _public_competition)
from chrono import triathlon

# Фрагменты публичного протокола — автообновление без перезагрузки страницы.
# Они должны открываться без входа, а список публичных эндпоинтов живёт в
# chrono/auth.py (вне изоляции этой задачи). Регистрируем имена здесь; сами
# маршруты проверяют токен старта или публичность соревнования.
_PUBLIC_ENDPOINTS.update({'startlist_public_fragment', 'public_startlist_fragment'})


def races_page():
    conn = get_db()
    try:
        competition = _get_competition(conn)
        selected_cid = competition['id']
        categories_data, heat_data, heats_data, next_heat_number = [], None, [], 1
        split_heats = []
        comp_kind, comp_distances = 'single', []
        has_available_categories = False
        try: _min_lap_default = float(get_cached_setting('heat_min_lap_time', '5') or 5)
        except (TypeError, ValueError): _min_lap_default = 5.0
        if _min_lap_default == int(_min_lap_default): _min_lap_default = int(_min_lap_default)
        heat_defaults = {
            'finish_on_leader': get_cached_setting('heat_finish_on_leader', '1') == '1',
            'min_lap_time': _min_lap_default,
            'start_order': 'default',
        }
        if competition:
            comp_key = session.get('comp') or _db_key(conn)
            if session.get('last_comp_key') != comp_key:
                session.pop('last_action', None)
                session['last_comp_key'] = comp_key
            session.pop('last_cid', None)
            used_map = {r['category_id']: r['heat_number'] for r in conn.execute(
                'SELECT hc.category_id, h.heat_number FROM heat_categories hc JOIN heats h ON h.id = hc.heat_id WHERE h.competition_id = ?',
                (selected_cid,)).fetchall()}
            lap_names = {r['id']: r['name'] for r in conn.execute(
                'SELECT id, name FROM lap_types WHERE competition_id = ?', (selected_cid,)).fetchall()}
            for c in conn.execute('SELECT * FROM categories WHERE competition_id = ? ORDER BY COALESCE(sort_order, id), name', (selected_cid,)).fetchall():
                cd = dict(c)
                cd['heat_number'] = used_map.get(c['id'])
                # в старт попадают только участники с выданным номером
                cd['participants'] = [] if cd['heat_number'] else [
                    p for p in _category_participants(conn, c['id']) if p['number']]
                categories_data.append(cd)
            without_number = conn.execute(
                'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND number IS NULL',
                (selected_cid,)).fetchone()[0]
            # C9: «потеряшки» — без категории и без членства ни в одном старте.
            # Считаем теми же условиями, что и фильтры списка участников
            # (cat=0 / noheat=1), чтобы ссылка вела ровно в тот же список.
            # Важно: учитываем ЛЮБОЙ старт (включая finished) и любой статус
            # участия — иначе после финиша все участники ложно попадали в «без старта».
            without_category = conn.execute(
                'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND category_id IS NULL',
                (selected_cid,)).fetchone()[0]
            not_in_heats = conn.execute(
                "SELECT COUNT(*) FROM participants p WHERE p.competition_id = ? "
                "AND NOT EXISTS (SELECT 1 FROM heat_participants hp "
                "                JOIN heats h ON h.id = hp.heat_id "
                "                WHERE hp.participant_id = p.id "
                "                AND h.competition_id = p.competition_id)",
                (selected_cid,)).fetchone()[0]
            # участники без группы в стартах не показываются — сначала назначьте им группу
            next_heat_number = conn.execute('SELECT COALESCE(MAX(heat_number), 0) FROM heats WHERE competition_id = ?', (selected_cid,)).fetchone()[0] + 1
            has_available_categories = any(not c['heat_number'] and c['participants'] for c in categories_data)
            rating_column = _active_rating_column()
            rating_index = _ratings_index() if rating_column else None
            heat_data = {
                'next_number': next_heat_number,
                'rating_column': rating_column,
                'categories': [{
                    'id': cd['id'], 'name': cd['name'], 'laps': cd['laps_total'],
                    'lap_type_id': cd['lap_type_id'],
                    'lap_name': lap_names.get(cd['lap_type_id'], 'Круг не задан'),
                    'heat_number': cd['heat_number'],
                    'people': [{'id': p['id'], 'number': p['number'], 'name': p['full_name'],
                                'year': p['birth_year'],
                                'gender': {'M': 'М', 'F': 'Ж'}.get((p['gender'] or '').upper(), ''),
                                'rating': _rating_for(rating_index, p['full_name'],
                                                      p['birth_year'], rating_column)}
                               for p in cd['participants']],
                } for cd in categories_data],
            }
            heats_data = _build_races_heats(conn, selected_cid)
            split_heats = _split_candidates(heats_data)
            # Дистанции триатлона задаются на соревновании; старт получает
            # этапы из дистанции категории участника.
            comp_kind = triathlon.comp_kind(conn, selected_cid)
            comp_distances = []
            for d in triathlon.distances_of_comp(conn, selected_cid):
                item = dict(d)
                stages = []
                for s in triathlon.distance_stages_of(conn, d['id']):
                    si = dict(s)
                    si['sport_label'] = triathlon.SPORT_LABELS.get(
                        s['sport'], triathlon.stage_sport_label(s['sport'], s['lap_name']))
                    si['length_km'] = s['lap_length']
                    stages.append(si)
                item['stages'] = stages
                comp_distances.append(item)
        return render_template('races.html', competition=competition,
                               categories_data=categories_data, heat_data=heat_data,
                               next_heat_number=next_heat_number, heat_defaults=heat_defaults,
                               has_available_categories=has_available_categories,
                               without_number=without_number if competition else 0,
                               without_category=without_category if competition else 0,
                               not_in_heats=not_in_heats if competition else 0,
                               split_heats=split_heats,
                               comp_kind=comp_kind,
                               comp_distances=comp_distances,
                               itt_interval=_itt_interval(),
                               race_format=_comp_format(competition),
                               checkpoints=list_checkpoints(conn, selected_cid, active_only=True) if competition else [],
                               heats=heats_data,
                               now_ts=datetime.now().timestamp())
    finally: conn.close()


def races_data():
    """Автообновление списка стартов на странице «Старт».

    По умолчанию отдаёт HTML-фрагмент (его вставляет refresh() на странице).
    С ``?format=json`` — JSON ``{ok, now_ts, html}``: серверное время нужно
    для обратного отсчёта до планового старта (см. static/timers.js).
    """
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = request.args.get('cid', type=int) or comp['id']
        heats = _build_races_heats(conn, cid)
        checkpoints = list_checkpoints(conn, cid, active_only=True) if comp else []
        now_ts = datetime.now().timestamp()
        # embed пробрасываем во фрагмент: иначе ссылки внутри карточек приходят
        # с target="_blank" и в APK (WebView) не открываются
        if request.args.get('format') == 'json':
            html = render_template('_heats_list.html', heats=heats, competition=comp,
                                   checkpoints=checkpoints, embed=request.args.get('embed'),
                                   now_ts=now_ts)
            return jsonify({'ok': True, 'now_ts': now_ts, 'html': html})
        return render_template('_heats_list.html', heats=heats, competition=comp,
                               checkpoints=checkpoints, embed=request.args.get('embed'),
                               now_ts=now_ts)
    finally:
        conn.close()


def heat_rename(hid):
    """Название старта. Для fetch-запроса (автосохранение) отвечает JSON."""
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        name = (request.form.get('name', '').strip()[:120]) or None
        with conn:
            conn.execute('UPDATE heats SET name = ? WHERE id = ?', (name, hid))
        if request.headers.get('X-Requested-With') == 'fetch':
            return jsonify({'ok': True, 'name': name or ''})
        flash('Название обновлено', 'success')
        return redirect(url_for('races_page', cid=h['competition_id']))
    finally: conn.close()


def _heat_label(h):
    """Название старта, а если не задано — «Старт №N»."""
    try:
        name = (h['name'] or '').strip()
    except (KeyError, IndexError, TypeError):
        name = ''
    try:
        number = h['heat_number']
    except (KeyError, IndexError, TypeError):
        number = ''
    return name or f'Старт №{number}'


def _split_candidates(heats_data):
    """C9: старты, из которых можно выделить второй заезд.

    Разделять можно только ещё не запущенный старт: у pending-старта нет заездов,
    поэтому перенос участников не затрагивает ничьи отметки и времена. Кандидаты
    с одним активным участником не показываем — делить нечего.
    """
    candidates = []
    for hd in heats_data or []:
        if (hd.get('status') or '') != 'pending':
            continue
        members = [{'id': r['id'], 'number': r['number'], 'name': r['full_name'],
                    'category': r['category_name'] or 'Без категории'}
                   for r in (hd.get('scheduled_participants') or [])
                   if r['status'] == 'active' and r['number'] is not None]
        if len(members) < 2:
            continue
        cat_names = [c.get('name') or '' for c in (hd.get('categories') or [])
                     if c.get('id')]
        candidates.append({
            'id': hd['id'],
            'number': hd['heat_number'],
            'label': _heat_label(hd),
            'category_names': ', '.join(n for n in cat_names if n) or 'Без категории',
            'members': members,
        })
    return candidates


def heat_create():
    cid = request.form.get('competition_id', type=int); participant_ids = request.form.getlist('participant_ids', type=int)
    finish_on_leader = 1 if request.form.get('finish_on_leader') else 0
    min_lap_time = request.form.get('min_lap_time', type=float)
    if min_lap_time is None or min_lap_time < 0: min_lap_time = 5.0
    heat_name = (request.form.get('name') or '').strip()[:120] or None
    checkpoint_ids = request.form.getlist('checkpoint_id', type=int)
    start_now = request.form.get('start_now') == '1'
    if not cid or not participant_ids: flash('Выберите хотя бы одного участника', 'error'); return redirect(url_for('races_page', cid=cid))
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        heat_fmt = _comp_format(comp)
        # Вид старта и параметры транзита — снимок с соревнования.
        kind = triathlon.comp_kind(conn, cid)
        if kind == 'triathlon':
            if not triathlon.distances_of_comp(conn, cid):
                flash('У соревнования не заданы дистанции триатлона — заполните страницу «Дистанции»', 'error')
                return redirect(url_for('races_page', cid=cid))
            transit_mode = (comp['transit_mode'] if 'transit_mode' in comp.keys() else '') or 'skip'
            if transit_mode not in triathlon.TRANSIT_MODES:
                transit_mode = 'skip'
            auto_next_start = 1 if (comp['auto_next_start'] if 'auto_next_start' in comp.keys() else 0) else 0
        else:
            transit_mode, auto_next_start = 'skip', 0
        if heat_fmt == 'itt':
            finish_on_leader = 0
        placeholders = ','.join('?' * len(participant_ids))
        rows = conn.execute(f'SELECT id, category_id, number, full_name FROM participants WHERE id IN ({placeholders}) AND competition_id = ?',
                            participant_ids + [cid]).fetchall()
        if not rows: flash('Участники не найдены', 'error'); return redirect(url_for('races_page', cid=cid))
        # без стартового номера участник не может ехать — номер выдаётся на старте
        no_number = [r for r in rows if not r['number']]
        if no_number:
            rows = [r for r in rows if r['number']]
            names = ', '.join(r['full_name'] for r in no_number[:3])
            tail = ' и ещё' if len(no_number) > 3 else ''
            flash(f'Без стартового номера: {len(no_number)}{tail} — {names}. '
                  f'Выдайте номер на странице «Выдать номера».', 'error')
            participant_ids = [r['id'] for r in rows]
            if not rows:
                return redirect(url_for('races_page', cid=cid))
        category_ids = sorted({r['category_id'] for r in rows if r['category_id']})
        has_no_category = any(r['category_id'] is None for r in rows)
        if category_ids:
            cat_ph = ','.join('?' * len(category_ids))
            valid_cats = conn.execute(f'SELECT id FROM categories WHERE id IN ({cat_ph}) AND competition_id = ? AND id NOT IN (SELECT hc.category_id FROM heat_categories hc JOIN heats h ON h.id = hc.heat_id WHERE h.competition_id = ?)', category_ids + [cid, cid]).fetchall()
            if len(valid_cats) != len(category_ids): flash('Некоторые категории уже в стартах', 'error'); return redirect(url_for('races_page', cid=cid))
        new_num = conn.execute('SELECT COALESCE(MAX(heat_number), 0) FROM heats WHERE competition_id = ?', (cid,)).fetchone()[0] + 1
        if len(set(checkpoint_ids)) > 3:
            flash('На старт можно выбрать не больше трёх отсечек', 'error')
            return redirect(url_for('races_page', cid=cid))
        if checkpoint_ids:
            cps = conn.execute(
                f'SELECT id FROM checkpoints WHERE competition_id = ? AND active = 1 AND id IN '
                f'({",".join("?" for _ in checkpoint_ids)})', (cid, *checkpoint_ids)).fetchall()
            if len(cps) != len(set(checkpoint_ids)):
                flash('Отсечка не найдена или отключена', 'error')
                return redirect(url_for('races_page', cid=cid))
        active_count, dns_count, selected_set = 0, 0, set(participant_ids)
        with conn:
            spec = _parse_sort_spec(get_cached_setting('default_start_order', DEFAULT_START_ORDER))
            hid = conn.execute('INSERT INTO heats (competition_id, heat_number, name, status, finish_on_leader, min_lap_time, format, start_order, start_dir, kind, transit_mode, auto_next_start) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (cid, new_num, heat_name, 'pending', finish_on_leader, min_lap_time, heat_fmt, _format_sort_spec(spec), 'asc', kind, transit_mode, auto_next_start)).lastrowid
            if checkpoint_ids:
                set_heat_checkpoints(conn, hid, checkpoint_ids)
            for cat_id in category_ids: conn.execute('INSERT INTO heat_categories (heat_id, category_id) VALUES (?, ?)', (hid, cat_id))
            group_ids = list(category_ids) + ([0] if has_no_category else [])
            rating_column = _active_rating_column()
            rating_index = _ratings_index() if rating_column else None
            for cat_id in group_ids:
                for p in _category_participants(conn, cat_id):
                    st = 'active' if p['id'] in selected_set else 'dns'
                    rating = _rating_for(rating_index, p['full_name'], p['birth_year'],
                                         rating_column)
                    conn.execute(
                        'INSERT INTO heat_participants (heat_id, participant_id, status, rating) '
                        'VALUES (?, ?, ?, ?)', (hid, p['id'], st, rating))
                    if st == 'active': active_count += 1
                    else: dns_count += 1
            # запоминаем параметры для следующего старта
            set_cached_setting(conn, 'heat_finish_on_leader', finish_on_leader)
            set_cached_setting(conn, 'heat_min_lap_time', min_lap_time)
        new_label = heat_name or f'Старт №{new_num}'
        if start_now:
            heat_row = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
            if _start_heat(conn, heat_row) is None:
                flash(f'«{new_label}» создан, но запускать некого', 'error')
            else:
                if kind == 'triathlon':
                    with conn: triathlon.apply_race_laps_for_heat(conn, hid)
                flash(f'«{new_label}» создан и запущен: активных {active_count}, DNS {dns_count}', 'success')
        else:
            flash(f'«{new_label}»: активных {active_count}, DNS {dns_count}', 'success')
        return redirect(url_for('races_page', cid=cid))
    finally: conn.close()


def heat_split():
    """C9: выделить часть участников pending-старта в новый старт той же категории.

    Участники *переносятся*, а не копируются: строка heat_participants удаляется
    из исходного старта. Поэтому один участник по-прежнему может быть активен
    только в одном незавершённом старте, и защита от двойного участия
    (heat_create/heat_add_participant/запуск) остаётся в силе.
    """
    hid = request.form.get('heat_id', type=int)
    if not hid:
        flash('Старт не выбран', 'error')
        return redirect(url_for('races_page'))
    conn = get_db()
    try:
        src = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not src:
            flash('Старт не найден', 'error')
            return redirect(url_for('races_page'))
        cid = src['competition_id']
        if src['status'] != 'pending':
            flash('Разделить можно только старт, который ещё не запущен', 'error')
            return redirect(url_for('races_page', cid=cid))
        # страховка: у pending-старта заездов быть не должно, но данные могли
        # остаться от ручных правок — переносить стартовавших нельзя
        if conn.execute('SELECT 1 FROM races WHERE heat_id = ? LIMIT 1', (hid,)).fetchone():
            flash('В старте уже есть заезды — разделить нельзя', 'error')
            return redirect(url_for('races_page', cid=cid))
        source_rows = conn.execute(
            'SELECT participant_id, sort_order, rating FROM heat_participants '
            "WHERE heat_id = ? AND status = 'active'", (hid,)).fetchall()
        active = {r['participant_id']: r for r in source_rows}
        requested = list(dict.fromkeys(request.form.getlist('participant_ids', type=int)))
        if not requested:
            flash('Выберите участников для нового старта', 'error')
            return redirect(url_for('races_page', cid=cid))
        if not set(requested) <= set(active):
            flash('Некоторые участники не из этого старта', 'error')
            return redirect(url_for('races_page', cid=cid))
        if len(requested) >= len(active):
            flash('Оставьте хотя бы одного участника в исходном старте', 'error')
            return redirect(url_for('races_page', cid=cid))
        placeholders = ','.join('?' * len(requested))
        # Та же защита, что и при добавлении участника: активный в другом
        # незавершённом старте не может попасть ещё и в новый.
        overlap = conn.execute(
            'SELECT h.heat_number, h.name FROM heat_participants hp '
            'JOIN heats h ON h.id = hp.heat_id '
            'WHERE hp.participant_id IN (%s) AND hp.status = \'active\' '
            "AND h.status IN ('pending', 'running') AND h.id != ?" % placeholders,
            (*requested, hid)).fetchone()
        if overlap:
            label = overlap['name'] or f'Старт №{overlap["heat_number"]}'
            flash(f'Нельзя разделить: участник уже активен в старте «{label}»', 'error')
            return redirect(url_for('races_page', cid=cid))
        heat_name = (request.form.get('name') or '').strip()[:120] or None
        new_num = conn.execute(
            'SELECT COALESCE(MAX(heat_number), 0) FROM heats WHERE competition_id = ?',
            (cid,)).fetchone()[0] + 1
        src_kind = (src['kind'] if 'kind' in src.keys() else 'single') or 'single'
        src_transit = (src['transit_mode'] if 'transit_mode' in src.keys() else 'skip') or 'skip'
        src_auto = (src['auto_next_start'] if 'auto_next_start' in src.keys() else 0) or 0
        with conn:
            new_id = conn.execute(
                'INSERT INTO heats (competition_id, heat_number, name, status, finish_on_leader, '
                'min_lap_time, format, start_order, start_dir, kind, transit_mode, auto_next_start) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (cid, new_num, heat_name, 'pending', src['finish_on_leader'],
                 src['min_lap_time'] if src['min_lap_time'] is not None else 5.0,
                 src['format'] or 'mass',
                 src['start_order'] or 'number', src['start_dir'] or 'asc',
                 src_kind, src_transit, src_auto)).lastrowid
            # Категории — по фактическим категориям перенесённых участников:
            # в новый старт не попадают категории, которых в нём нет.
            conn.execute(
                'INSERT OR IGNORE INTO heat_categories (heat_id, category_id) '
                'SELECT ?, p.category_id FROM heat_participants hp '
                'JOIN participants p ON p.id = hp.participant_id '
                'WHERE hp.heat_id = ? AND hp.participant_id IN (%s) '
                'AND p.category_id IS NOT NULL' % placeholders,
                (new_id, hid, *requested))
            conn.execute(
                'INSERT OR IGNORE INTO heat_checkpoints (heat_id, checkpoint_id) '
                'SELECT ?, checkpoint_id FROM heat_checkpoints WHERE heat_id = ?',
                (new_id, hid))
            for pid in requested:
                row = active[pid]
                conn.execute(
                    'INSERT INTO heat_participants (heat_id, participant_id, status, sort_order, rating) '
                    "VALUES (?, ?, 'active', ?, ?)",
                    (new_id, pid, row['sort_order'], row['rating'] or 0))
                conn.execute(
                    'DELETE FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
                    (hid, pid))
            _log_timing(conn, 'races', 'heat_split', True, competition_id=cid, heat_id=hid,
                        user_login=session.get('user'),
                        detail=(f'выделен старт №{new_num}: участников {len(requested)}, '
                                f'в исходном осталось {len(active) - len(requested)}'))
        new_label = heat_name or f'Старт №{new_num}'
        flash(f'«{_heat_label(src)}» разделён: «{new_label}» — {len(requested)} уч., '
              f'в исходном осталось {len(active) - len(requested)}', 'success')
        return redirect(url_for('races_page', cid=cid))
    finally:
        conn.close()


def heat_start(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h or h['status'] != 'pending': flash('Старт уже запущен', 'error'); return redirect(url_for('races_page', cid=h['competition_id'] if h else None))
        if _start_heat(conn, h) is None: flash('Нет участников', 'error'); return redirect(url_for('races_page', cid=h['competition_id']))
        with conn: triathlon.apply_race_laps_for_heat(conn, hid)
        flash(f'«{_heat_label(h)}» запущен', 'success'); return redirect(url_for('races_page', cid=h['competition_id']))
    finally: conn.close()


def heat_force_finish(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if h and h['status'] == 'running':
            dnf_ids = request.form.getlist('dnf_race_ids', type=int)
            dns_ids = request.form.getlist('dns_race_ids', type=int)
            with conn: _force_finish_heat(conn, hid, dnf_ids, dns_ids)
            msg = f'«{_heat_label(h)}» завершён'
            if dnf_ids: msg += f', DNF: {len(dnf_ids)}'
            if dns_ids:
                applied = _dns_applied_count(conn, hid, dns_ids)
                msg += f', DNS: {applied}'
                if applied < len(dns_ids):
                    msg += ' (у остальных были отметки — записан DNF)'
            flash(msg, 'success')
        return redirect(url_for('races_page', cid=h['competition_id']))
    finally: conn.close()


def heat_force_finish_and_next(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if h and h['status'] == 'running':
            dnf_ids = request.form.getlist('dnf_race_ids', type=int)
            dns_ids = request.form.getlist('dns_race_ids', type=int)
            with conn: _force_finish_heat(conn, hid, dnf_ids, dns_ids)
            msg = 'Старт завершён. Выберите следующих.'
            if dnf_ids or dns_ids:
                parts = []
                if dnf_ids: parts.append(f'DNF: {len(dnf_ids)}')
                if dns_ids:
                    applied = _dns_applied_count(conn, hid, dns_ids)
                    parts.append(f'DNS: {applied}')
                    if applied < len(dns_ids):
                        parts.append('у части DNS были отметки — записан DNF')
                msg = 'Старт завершён (' + ', '.join(parts) + '). Выберите следующих.'
            flash(msg, 'success')
        return redirect(url_for('races_page', cid=h['competition_id']) + '#create-heat')
    finally: conn.close()


def _dns_applied_count(conn, hid, dns_ids):
    """Сколько из запрошенных DNS реально встало (без отметок)."""
    ids = list({int(x) for x in dns_ids})
    if not ids:
        return 0
    placeholders = ','.join('?' * len(ids))
    return conn.execute(
        f"SELECT COUNT(*) FROM races WHERE heat_id = ? AND id IN ({placeholders}) AND status = 'dns'",
        (hid, *ids)).fetchone()[0]


def heat_set_dns(hid):
    """Отметить участника DNS: до старта или во время идущего группового старта."""
    pid = request.form.get('pid', type=int)
    if not pid:
        return jsonify({'ok': False, 'message': 'Не выбран участник'}), 400
    conn = get_db()
    try:
        heat = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        running_mass = heat['status'] == 'running' and _heat_format(heat) == 'mass'
        if heat['status'] != 'pending' and not running_mass:
            if heat['status'] == 'finished':
                return jsonify({'ok': False,
                                'message': 'Старт завершён — статус правится в протоколе старта'}), 400
            return jsonify({'ok': False, 'message': 'Старт уже запущен — отметку не поставить'}), 400
        row = conn.execute(
            'SELECT status FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid, pid)).fetchone()
        if not row:
            return jsonify({'ok': False, 'message': 'Участник не в этом старте'}), 404
        person = conn.execute('SELECT full_name, number FROM participants WHERE id = ?',
                              (pid,)).fetchone()
        if running_mass:
            # старт уже шёл: заезд существует, start_time сохраняем для аудита
            race = conn.execute(
                'SELECT id, status FROM races WHERE heat_id = ? AND participant_id = ? '
                'ORDER BY id DESC LIMIT 1', (hid, pid)).fetchone()
            if not race or race['status'] != 'running':
                return jsonify({'ok': False,
                                'message': 'У участника уже нет активного заезда — DNS не поставить'}), 400
            marks = _race_mark_counts(conn, [race['id']])[race['id']]
            if marks:
                return jsonify({
                    'ok': False,
                    'message': f'У №{person["number"]} уже есть отметки ({marks}) — '
                               'это DNF (сошёл), а не DNS'}), 400
            with conn:
                conn.execute(
                    "UPDATE races SET status = 'dns', finish_time = NULL, laps_behind = 0 "
                    'WHERE id = ?', (race['id'],))
                conn.execute(
                    "UPDATE heat_participants SET status = 'dns' "
                    'WHERE heat_id = ? AND participant_id = ?', (hid, pid))
                _log_timing(conn, 'races', 'dns', True, competition_id=heat['competition_id'],
                            heat_id=hid, participant_id=pid, user_login=session.get('user'),
                            detail='DNS во время старта (старт уже шёл, отметок не было)')
                # если активных не осталось — старт завершается
                maybe_finish_heat(conn, hid)
            return jsonify({'ok': True,
                            'message': f'Отмечен DNS: №{person["number"]} {person["full_name"]}'})
        with conn:
            conn.execute(
                "UPDATE heat_participants SET status = 'dns' "
                'WHERE heat_id = ? AND participant_id = ?', (hid, pid))
            conn.execute(
                'DELETE FROM races WHERE heat_id = ? AND participant_id = ?', (hid, pid))
        with conn:
            _log_timing(conn, 'races', 'dns', True, competition_id=heat['competition_id'], heat_id=hid,
                        participant_id=pid, user_login=session.get('user'),
                        detail='DNS до старта (старт не запущен)')
        return jsonify({'ok': True,
                        'message': f'Отмечен DNS: №{person["number"]} {person["full_name"]}'})
    finally: conn.close()


def heat_undns(hid):
    """Вернуть участника: до старта или в идущий групповой старт (был DNS, но успел)."""
    pid = request.form.get('pid', type=int)
    if not pid:
        return jsonify({'ok': False, 'message': 'Не выбран участник'}), 400
    conn = get_db()
    try:
        heat = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not heat:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        running_mass = heat['status'] == 'running' and _heat_format(heat) == 'mass'
        if heat['status'] != 'pending' and not running_mass:
            return jsonify({'ok': False, 'message': 'Старт уже запущен — вернуть нельзя'}), 400
        row = conn.execute(
            'SELECT status FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid, pid)).fetchone()
        if not row:
            return jsonify({'ok': False, 'message': 'Участник не в этом старте'}), 404
        if row['status'] == 'active':
            return jsonify({'ok': True, 'message': 'Участник уже в старте'})
        person = conn.execute('SELECT full_name, number FROM participants WHERE id = ?',
                              (pid,)).fetchone()
        if running_mass:
            race = conn.execute(
                'SELECT * FROM races WHERE heat_id = ? AND participant_id = ? '
                'ORDER BY id DESC LIMIT 1', (hid, pid)).fetchone()
            # прежнее время старта сохраняем: группа стартовала по общему времени
            start_iso = ((race['start_time'] if race else None)
                         or heat['started_at'] or datetime.now().isoformat())
            laps_row = conn.execute(
                'SELECT p.category_id FROM participants p WHERE p.id = ?', (pid,)).fetchone()
            laps_total = triathlon.race_laps_total(
                conn, hid, laps_row['category_id'] if laps_row else None)
            with conn:
                if race:
                    conn.execute(
                        "UPDATE races SET status = 'running', finish_time = NULL, laps_behind = 0, "
                        'start_time = ?, laps_total = ?, planned_laps = ? WHERE id = ?',
                        (start_iso, laps_total, laps_total, race['id']))
                else:
                    conn.execute(
                        'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
                        'planned_laps, start_time, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (pid, heat['competition_id'], hid, laps_total, laps_total,
                         start_iso, 'running'))
                conn.execute(
                    "UPDATE heat_participants SET status = 'active' "
                    'WHERE heat_id = ? AND participant_id = ?', (hid, pid))
                if triathlon.heat_kind(conn, hid) == 'triathlon':
                    race_row = conn.execute(
                        'SELECT * FROM races WHERE heat_id = ? AND participant_id = ? '
                        'ORDER BY id DESC LIMIT 1', (hid, pid)).fetchone()
                    if race_row:
                        triathlon.ensure_race_stages(conn, race_row, heat)
                _log_timing(conn, 'races', 'undns', True, competition_id=heat['competition_id'],
                            heat_id=hid, participant_id=pid, user_login=session.get('user'),
                            detail='DNS снят: участник возвращён в идущий старт')
            return jsonify({'ok': True,
                            'message': f'В старт возвращён: №{person["number"]} {person["full_name"]}'})
        with conn:
            conn.execute(
                "UPDATE heat_participants SET status = 'active' "
                'WHERE heat_id = ? AND participant_id = ?', (hid, pid))
            conn.execute(
                "DELETE FROM races WHERE heat_id = ? AND participant_id = ? AND status = 'dns'",
                (hid, pid))
        with conn:
            _log_timing(conn, 'races', 'undns', True, competition_id=heat['competition_id'], heat_id=hid,
                        participant_id=pid, user_login=session.get('user'),
                        detail='DNS снят: участник вернулся до старта')
        return jsonify({'ok': True,
                        'message': f'В старт возвращён: №{person["number"]} {person["full_name"]}'})
    finally: conn.close()


def heat_add_participant(hid):
    """Добавить участника в созданный или идущий старт."""
    pid = request.form.get('participant_id', type=int)
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            flash('Старт не найден', 'error')
            return redirect(url_for('races_page'))
        cid = h['competition_id']
        if h['status'] not in ('pending', 'running'):
            flash('В завершённый старт добавлять участников нельзя', 'error')
            return redirect(url_for('races_page', cid=cid))
        if not pid:
            flash('Выберите участника', 'error')
            return redirect(url_for('races_page', cid=cid))

        person = conn.execute(
            'SELECT p.*, c.laps_total AS category_laps '
            'FROM participants p LEFT JOIN categories c ON c.id = p.category_id '
            'WHERE p.id = ? AND p.competition_id = ?', (pid, cid)).fetchone()
        if not person:
            flash('Участник не найден', 'error')
            return redirect(url_for('races_page', cid=cid))
        if not person['number']:
            flash('Участнику сначала нужно выдать стартовый номер', 'error')
            return redirect(url_for('races_page', cid=cid))
        if not person['category_id']:
            flash('Участнику сначала нужно назначить категорию', 'error')
            return redirect(url_for('races_page', cid=cid))

        other = conn.execute(
            'SELECT h.heat_number, h.name FROM heat_participants hp '
            'JOIN heats h ON h.id = hp.heat_id '
            "WHERE hp.participant_id = ? AND hp.status = 'active' "
            "AND h.status IN ('pending', 'running') AND h.id != ?",
            (pid, hid)).fetchone()
        if other:
            label = other['name'] or f'Старт №{other["heat_number"]}'
            flash(f'Участник уже активен в старте «{label}»', 'error')
            return redirect(url_for('races_page', cid=cid))

        member = conn.execute(
            'SELECT status FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid, pid)).fetchone()
        if member and member['status'] == 'active':
            flash('Участник уже в этом старте', 'error')
            return redirect(url_for('races_page', cid=cid))

        now_iso = datetime.now().isoformat()
        start_iso = h['started_at'] or now_iso
        if h['status'] == 'running' and _heat_format(h) == 'itt':
            # В разделке поздний участник стартует с момента добавления.
            start_iso = now_iso
        race_laps = triathlon.race_laps_total(conn, hid, person['category_id'])

        with conn:
            conn.execute(
                'INSERT INTO heat_categories (heat_id, category_id) '
                'SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM heat_categories '
                'WHERE heat_id = ? AND category_id = ?)',
                (hid, person['category_id'], hid, person['category_id']))
            if member:
                conn.execute(
                    "UPDATE heat_participants SET status = 'active', sort_order = NULL "
                    'WHERE heat_id = ? AND participant_id = ?', (hid, pid))
            else:
                conn.execute(
                    'INSERT INTO heat_participants (heat_id, participant_id, status, sort_order) '
                    "VALUES (?, ?, 'active', NULL)", (hid, pid))

            if h['status'] == 'running':
                existing = conn.execute(
                    'SELECT id, status FROM races WHERE heat_id = ? AND participant_id = ?',
                    (hid, pid)).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE races SET status = 'running', start_time = ?, "
                        'laps_total = ?, planned_laps = ?, finish_time = NULL '
                        'WHERE id = ?',
                        (start_iso, race_laps, race_laps, existing['id']))
                else:
                    conn.execute(
                        'INSERT INTO races (participant_id, competition_id, heat_id, '
                        'laps_total, planned_laps, start_time, status) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (pid, cid, hid, race_laps, race_laps, start_iso, 'running'))
            else:
                conn.execute(
                    "DELETE FROM races WHERE heat_id = ? AND participant_id = ? AND status = 'dns'",
                    (hid, pid))
            if h['status'] == 'running' and triathlon.heat_kind(conn, hid) == 'triathlon':
                race_row = conn.execute(
                    'SELECT * FROM races WHERE heat_id = ? AND participant_id = ? '
                    'ORDER BY id DESC LIMIT 1', (hid, pid)).fetchone()
                if race_row:
                    triathlon.ensure_race_stages(conn, race_row, h)
            _log_timing(conn, 'races', 'participant_add', True, competition_id=cid,
                        heat_id=hid, participant_id=pid,
                        user_login=session.get('user'),
                        detail='Добавлен в старт' if h['status'] == 'pending'
                        else f'Добавлен в идущий старт с {start_iso}')

        flash(f'В старт добавлен: №{person["number"]} {person["full_name"]}', 'success')
        return redirect(url_for('races_page', cid=cid))
    finally:
        conn.close()


def heat_mark_dnf(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if h and h['status'] == 'finished':
            dnf_rids = set(int(x) for x in request.form.getlist('dnf_race_ids', type=int))
            dns_rids = set(int(x) for x in request.form.getlist('dns_race_ids', type=int))
            races = conn.execute('SELECT * FROM races WHERE heat_id = ?', (hid,)).fetchall()
            lap_counts = _race_lap_counts(conn, [r['id'] for r in races])
            mark_counts = _race_mark_counts(conn, [r['id'] for r in races])
            with conn:
                for r in races:
                    if r['status'] == 'dns': continue
                    if r['id'] in dnf_rids:
                        conn.execute("UPDATE races SET status = 'dnf', laps_behind = 0 WHERE id = ?", (r['id'],))
                    elif r['id'] in dns_rids:
                        # DNS без finish_time и без кругов; с отметками это DNF
                        if mark_counts[r['id']]:
                            conn.execute("UPDATE races SET status = 'dnf', laps_behind = 0 WHERE id = ?", (r['id'],))
                        else:
                            conn.execute("UPDATE races SET status = 'dns', finish_time = NULL, laps_behind = 0 WHERE id = ?", (r['id'],))
                            conn.execute("UPDATE heat_participants SET status = 'dns' WHERE heat_id = ? AND participant_id = ?",
                                         (hid, r['participant_id']))
                    elif r['status'] == 'dnf':
                        laps = lap_counts[r['id']]
                        if laps >= r['laps_total']: conn.execute("UPDATE races SET status = 'ok', finish_time = ?, laps_behind = 0 WHERE id = ?", (r['finish_time'] or datetime.now().isoformat(), r['id']))
                        else: conn.execute("UPDATE races SET status = 'lapped', laps_behind = ? WHERE id = ?", (r['laps_total'] - laps, r['id']))
            msg = 'DNF обновлены'
            if dns_rids:
                applied = conn.execute(
                    "SELECT COUNT(*) FROM races WHERE heat_id = ? AND id IN (%s) AND status = 'dns'"
                    % ','.join('?' * len(dns_rids)), (hid, *dns_rids)).fetchone()[0]
                msg += f', DNS: {applied}'
            flash(msg, 'success')
        return redirect(url_for('races_page', cid=h['competition_id']))
    finally: conn.close()


def race_undnf(rid):
    """Вернуть участника после DNF (со страницы «Старты»)."""
    conn = get_db()
    try:
        r = conn.execute('SELECT * FROM races WHERE id = ?', (rid,)).fetchone()
        if not r: return 'Заезд не найден', 404
        cid = r['competition_id']
        if r['status'] != 'dnf':
            flash('Участник не в DNF', 'error'); return redirect(url_for('races_page', cid=cid))
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (r['heat_id'],)).fetchone()
        person = conn.execute('SELECT number, full_name FROM participants WHERE id = ?',
                              (r['participant_id'],)).fetchone()
        editor = session.get('user')
        with conn:
            if h and h['status'] == 'finished':
                laps = _race_lap_counts(conn, [rid]).get(rid, 0)
                if laps >= r['laps_total']:
                    conn.execute("UPDATE races SET status = 'ok', finish_time = ?, laps_behind = 0 WHERE id = ?",
                                 (r['finish_time'] or datetime.now().isoformat(), rid))
                else:
                    conn.execute("UPDATE races SET status = 'lapped', finish_time = NULL, laps_behind = ? WHERE id = ?",
                                 (r['laps_total'] - laps, rid))
            else:
                conn.execute("UPDATE races SET status = 'running', finish_time = NULL, laps_behind = 0 WHERE id = ?",
                             (rid,))
            _log_timing(conn, 'manual', 'undnf', True, competition_id=cid,
                        heat_id=r['heat_id'], race_id=rid,
                        participant_id=r['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=editor, detail='Возврат после DNF')
        flash('Участник возвращён в хронометраж', 'success')
        return redirect(url_for('races_page', cid=cid))
    finally: conn.close()


def heat_delete(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if h:
            with conn:
                conn.execute('DELETE FROM laps WHERE race_id IN (SELECT id FROM races WHERE heat_id = ?)', (hid,))
                conn.execute('DELETE FROM races WHERE heat_id = ?', (hid,))
                conn.execute('DELETE FROM heat_participants WHERE heat_id = ?', (hid,))
                conn.execute('DELETE FROM heat_categories WHERE heat_id = ?', (hid,))
                conn.execute('DELETE FROM heats WHERE id = ?', (hid,))
            flash('Старт удалён', 'success'); return redirect(url_for('races_page', cid=h['competition_id']))
        return redirect(url_for('races_page'))
    finally: conn.close()


def heat_edit_start(hid):
    """Правка фактического времени старта (автосохранение, отвечает JSON)."""
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        raw = (request.form.get('start_time') or '').strip()
        try:
            dt = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return jsonify({'ok': False, 'message': 'Неверный формат даты и времени'}), 400
        with conn:
            conn.execute('UPDATE heats SET started_at = ? WHERE id = ?', (dt.isoformat(), hid))
            conn.execute("UPDATE races SET start_time = ? WHERE heat_id = ? AND status != 'dns'",
                         (dt.isoformat(), hid))
        return jsonify({'ok': True, 'display': dt.strftime('%H:%M:%S')})
    finally: conn.close()


def heat_order_save(hid):
    """Порядок участников старта (перетаскивание в карточке старта).

    Работает и для разделки, и для группового старта: в групповом это порядок
    вызова участников на старт.
    """
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        raw = request.form.get('order')
        if raw is None:
            raw = (request.get_json(silent=True) or {}).get('order')
        if isinstance(raw, (list, tuple)):
            ids = [int(x) for x in raw if str(x).strip().isdigit()]
        else:
            ids = [int(x) for x in re.split(r'[,\s]+', str(raw or '')) if x.strip().isdigit()]
        ids = list(dict.fromkeys(ids))
        if not ids:
            return jsonify({'ok': False, 'message': 'Пустой порядок'}), 400
        members = {r['participant_id'] for r in conn.execute(
            'SELECT participant_id FROM heat_participants WHERE heat_id = ?', (hid,)).fetchall()}
        if not set(ids) <= members:
            return jsonify({'ok': False, 'message': 'Участник не из этого старта'}), 400
        started = {r['participant_id'] for r in conn.execute(
            'SELECT participant_id FROM races WHERE heat_id = ?', (hid,)).fetchall()}
        if started & set(ids):
            return jsonify({'ok': False, 'message': 'Участник уже стартовал'}), 400
        with conn:
            for pos, pid in enumerate(ids, start=1):
                conn.execute('UPDATE heat_participants SET sort_order = ? '
                             'WHERE heat_id = ? AND participant_id = ?', (pos, hid, pid))
        return jsonify({'ok': True, 'saved': len(ids)})
    finally:
        conn.close()


def heat_order_reset(hid):
    """Сортировка по ключу: выбранный ключ становится главным (по возрастанию).

    Остальные ключи остаются в прежнем порядке как уточняющие.
    """
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        mode = (request.form.get('mode') or 'number').strip()
        if mode not in SORT_MODES:
            mode = 'number'
        spec = _heat_sort_spec(h)
        new_spec = [(mode, 'asc')] + [(m, d) for m, d in spec if m != mode]
        with conn:
            conn.execute('UPDATE heat_participants SET sort_order = NULL WHERE heat_id = ?', (hid,))
            conn.execute('UPDATE heats SET start_order = ?, start_dir = ? WHERE id = ?',
                         (_format_sort_spec(new_spec), 'asc', hid))
        return jsonify({'ok': True, 'mode': mode, 'spec': _format_sort_spec(new_spec)})
    finally:
        conn.close()


def heat_sort_save(hid):
    """Ключи сортировки старта: порядок чипов и направления (автосохранение)."""
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        raw = request.form.get('spec')
        if raw is None:
            raw = (request.get_json(silent=True) or {}).get('spec')
        spec = _parse_sort_spec(raw)
        with conn:
            conn.execute('UPDATE heat_participants SET sort_order = NULL WHERE heat_id = ?', (hid,))
            conn.execute('UPDATE heats SET start_order = ? WHERE id = ?',
                         (_format_sort_spec(spec), hid))
        return jsonify({'ok': True, 'spec': _format_sort_spec(spec)})
    finally:
        conn.close()


def heat_start_at_save(hid):
    """Плановое время старта первого участника."""
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        raw = (request.form.get('start_at') or '').strip()
        value = None
        if raw:
            try:
                value = datetime.fromisoformat(raw).replace(second=0, microsecond=0).isoformat()
            except ValueError:
                return jsonify({'ok': False, 'message': 'Неверный формат даты и времени'}), 400
        with conn:
            conn.execute('UPDATE heats SET start_at = ? WHERE id = ?', (value, hid))
        return jsonify({'ok': True, 'start_at': (value or '')[:16], 'display': _fmt_start_at(value)})
    finally:
        conn.close()


def startlist_page(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return 'Старт не найден', 404
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (h['competition_id'],)).fetchone()
        data = _heat_startlist_data(conn, h, comp)
        token = h['startlist_token'] if 'startlist_token' in h.keys() else None
        public_url = ''
        if token:
            public_url = _base_url() + url_for('startlist_public', token=token)
        return render_template('startlist.html', competition=comp, data=data, heat=h,
                               public_url=public_url)
    finally:
        conn.close()


def startlist_pdf(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return 'Старт не найден', 404
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (h['competition_id'],)).fetchone()
        data = _heat_startlist_data(conn, h, comp)
        pdf = _render_startlist_pdf(comp, data)
        name = f'стартовый_протокол_старт_{data["heat"]["number"]}.pdf'
        return send_file(io.BytesIO(pdf), as_attachment=True, download_name=name, mimetype='application/pdf')
    finally:
        conn.close()


def startlist_xlsx(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return 'Старт не найден', 404
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (h['competition_id'],)).fetchone()
        data = _heat_startlist_data(conn, h, comp)
        wb = Workbook()
        ws = wb.active
        ws.title = f'Старт {data["heat"]["number"]}'
        ws.append([comp['name'] if comp else ''])
        ws['A1'].font = Font(bold=True, size=13)
        ws.append([f'Стартовый протокол · {data["heat"]["name"] or ("старт №" + str(data["heat"]["number"]))}'])
        ws['A2'].font = Font(bold=True, size=11)
        meta = []
        if data['heat']['format'] == 'itt':
            meta.append(f'раздельный старт, интервал {data["heat"]["interval"]} с')
            if data['heat']['start_at']:
                meta.append(f'первый старт {data["heat"]["start_at"]}')
        else:
            meta.append('групповой старт')
            if data['heat']['start_at']:
                meta.append(f'старт {data["heat"]["start_at"]}')
            meta.append('№ — порядок вызова')
        meta.append(f'участников {data["total"]}')
        ws.append([' · '.join(meta)])
        ws.append([])
        headers = ['№ п/п', 'Номер', 'ФИО', 'Год', 'Категория', 'Рейтинг', 'Круги',
                   'Город', 'Команда', 'Время старта', 'Прим.']
        ws.append(headers)
        head_row = ws.max_row
        for c in range(1, len(headers) + 1):
            ws.cell(row=head_row, column=c).font = Font(bold=True)
        for group in data.get('category_groups') or [{'name': '', 'rows': data['rows']}]:
            if group['name']:
                ws.append([group['name']])
                ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=11)
            for r in group['rows']:
                note = ''
                if r['status'] == 'dns':
                    note = 'DNS'
                elif r['status'] == 'running':
                    note = 'на дистанции'
                elif r['status'] == 'finished':
                    note = 'финиш ' + (r['finish_display'] or '')
                ws.append([
                    r['position'] or '',
                    r['number'] if r['number'] is not None else '',
                    r['full_name'],
                    r['birth_year'] or '',
                    r['category'],
                    r.get('rating_display') if r.get('rating_display') != '—' else '',
                    r.get('laps') or 1,
                    r['city'],
                    r['team'],
                    r['actual_display'] or r['planned_display'] or '',
                    note,
                ])
        widths = [7, 8, 30, 7, 20, 9, 7, 16, 18, 13, 14]
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        name = f'стартовый_протокол_старт_{data["heat"]["number"]}.xlsx'
        return send_file(buf, as_attachment=True, download_name=name,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    finally:
        conn.close()


def startlist_link(hid):
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        token = h['startlist_token'] if 'startlist_token' in h.keys() else None
        rotate = request.form.get('rotate') == '1'
        if not token or rotate:
            token = _new_startlist_token(conn)
            with conn:
                conn.execute('UPDATE heats SET startlist_token = ? WHERE id = ?', (token, hid))
        url = _base_url() + url_for('startlist_public', token=token)
        return jsonify({'ok': True, 'token': token, 'url': url})
    finally:
        conn.close()


def startlist_public(token):
    found = _find_heat_by_token((token or '').strip())
    if not found:
        return render_template('startlist_public.html', data={
            'competition': 'Стартовый протокол', 'heat': {'number': '', 'name': '', 'format': 'mass',
            'interval': 0, 'start_at': ''}, 'rows': [], 'total': 0, 'started': 0, 'finished': 0,
        }), 404
    conn, h, comp = found
    try:
        data = _heat_startlist_data(conn, h, comp)
        return render_template('startlist_public.html', data=data)
    finally:
        conn.close()


def _startlist_fragment(conn, h, comp):
    """JSON-фрагмент протокола для автообновления без перезагрузки страницы.

    Отдаёт только таблицы категорий (общий `_startlist_table.html`), счётчики
    и `revision` — клиент подменяет контент лишь при реальном изменении.
    """
    data = _heat_startlist_data(conn, h, comp)
    groups, revision_parts = [], [f'{data["total"]}/{data["started"]}/{data["finished"]}']
    style_block = ''
    for group in data.get('category_groups') or []:
        html = render_template('_startlist_table.html', rows=group['rows'], data=data)
        # Стили карточек одинаковы для всех групп: отдаём их один раз,
        # чтобы фрагмент не разрастался при многих категориях.
        match = re.search(r'<style>.*?</style>', html, re.S)
        if match and not style_block:
            style_block = match.group(0)
        html = re.sub(r'<style>.*?</style>', '', html, flags=re.S)
        groups.append({
            'name': group['name'],
            'count': len(group['rows']),
            'html': html,
        })
        revision_parts.append('#' + group['name'])
        for r in group['rows']:
            revision_parts.append('%s:%s:%s:%s:%s:%s' % (
                r.get('number'), r.get('full_name'), r.get('position'), r.get('status'),
                r.get('actual_display'), r.get('finish_display')))
    if style_block and groups:
        groups[0]['html'] = style_block + groups[0]['html']
    revision = hashlib.sha1('\n'.join(revision_parts).encode('utf-8')).hexdigest()[:16]
    # ensure_ascii=False: кириллица в ФИО не раздувает фрагмент в 6 раз.
    body = json.dumps({
        'ok': True,
        'revision': revision,
        'updated': datetime.now().strftime('%H:%M:%S'),
        'total': data['total'],
        'started': data['started'],
        'finished': data['finished'],
        'groups': groups,
    }, ensure_ascii=False, separators=(',', ':'))
    resp = Response(body, mimetype='application/json')
    resp.headers['Cache-Control'] = 'no-store, max-age=0'
    return resp


def startlist_fragment(hid):
    """Фрагмент внутреннего протокола (тот же маршрут-родитель + /fragment)."""
    conn = get_db()
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not h:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (h['competition_id'],)).fetchone()
        return _startlist_fragment(conn, h, comp)
    finally:
        conn.close()


def startlist_public_fragment(token):
    """Фрагмент публичного протокола по короткой ссылке (без входа)."""
    found = _find_heat_by_token((token or '').strip())
    if not found:
        return jsonify({'ok': False, 'message': 'Протокол не найден'}), 404
    conn, h, comp = found
    try:
        return _startlist_fragment(conn, h, comp)
    finally:
        conn.close()


def public_startlist_fragment(slug, hid):
    """Фрагмент публичного протокола из хаба соревнования (без входа)."""
    entry = _public_competition(slug)
    if not entry:
        return jsonify({'ok': False, 'message': 'Соревнование не найдено'}), 404
    conn = _connect(_comp_db_path(entry))
    try:
        h = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not h or not comp or h['competition_id'] != comp['id']:
            return jsonify({'ok': False, 'message': 'Старт не найден'}), 404
        return _startlist_fragment(conn, h, comp)
    finally:
        conn.close()


def lap_edit(lid):
    """Правка круга: можно ввести время круга или время прохождения.

    Все изменения пишутся в журнал с прежним и новым значением.
    """
    conn = get_db()
    try:
        lap = conn.execute('SELECT * FROM laps WHERE id = ?', (lid,)).fetchone()
        if not lap: return 'Круг не найден', 404
        race = conn.execute('SELECT * FROM races WHERE id = ?', (lap['race_id'],)).fetchone()
        cid = race['competition_id']
        person = conn.execute(
            'SELECT p.number, p.full_name FROM participants p WHERE p.id = ?',
            (race['participant_id'],)).fetchone()
        start_dt = datetime.fromisoformat(race['start_time'])
        prev = conn.execute(
            'SELECT lap_time FROM laps WHERE race_id = ? AND lap_number < ? '
            'ORDER BY lap_number DESC LIMIT 1', (race['id'], lap['lap_number'])).fetchone()
        prev_dt = datetime.fromisoformat(prev['lap_time']) if prev else start_dt
        old_dt = datetime.fromisoformat(lap['lap_time'])

        elapsed_str = (request.form.get('elapsed') or '').strip()
        if elapsed_str:
            seconds = _parse_duration(elapsed_str)
            if seconds is None or seconds <= 0:
                flash('Неверный формат времени прохождения', 'error')
                return redirect(url_for('races_page', cid=cid))
            new_dt = prev_dt + timedelta(seconds=seconds)
        else:
            new_str = (request.form.get('lap_time') or '').strip()
            try:
                new_dt = datetime.fromisoformat(new_str)
            except ValueError:
                flash('Неверный формат времени', 'error')
                return redirect(url_for('races_page', cid=cid))

        if new_dt <= start_dt:
            flash('Время круга должно быть позже старта', 'error')
            return redirect(url_for('races_page', cid=cid))
        if prev and new_dt <= prev_dt:
            flash('Время круга должно быть позже предыдущего', 'error')
            return redirect(url_for('races_page', cid=cid))

        nxt = conn.execute('SELECT lap_time FROM laps WHERE race_id = ? AND lap_number = ?',
                           (race['id'], lap['lap_number'] + 1)).fetchone()
        if nxt and new_dt >= datetime.fromisoformat(nxt['lap_time']):
            flash('Время круга должно быть раньше следующего', 'error')
            return redirect(url_for('races_page', cid=cid))

        max_lap = conn.execute('SELECT MAX(lap_number) FROM laps WHERE race_id = ?',
                               (race['id'],)).fetchone()[0]
        is_last = lap['lap_number'] == max_lap
        if not is_last and race['finish_time'] and new_dt >= datetime.fromisoformat(race['finish_time']):
            flash('Время круга должно быть раньше финиша', 'error')
            return redirect(url_for('races_page', cid=cid))

        editor = session.get('user')
        editor_id = session.get('user_id')
        old_split = (old_dt - prev_dt).total_seconds()
        new_split = (new_dt - prev_dt).total_seconds()
        finish_note = ''
        with conn:
            conn.execute('UPDATE laps SET lap_time = ?, user_id = ?, user_login = ? WHERE id = ?',
                         (new_dt.isoformat(), editor_id, editor, lid))
            # последний круг — это и есть финиш: держим финиш в согласии с правкой
            if is_last and race['finish_time'] and race['status'] == 'ok':
                old_finish = datetime.fromisoformat(race['finish_time'])
                conn.execute('UPDATE races SET finish_time = ? WHERE id = ?',
                             (new_dt.isoformat(), race['id']))
                finish_note = (f'; финиш {old_finish.strftime("%H:%M:%S")} → '
                               f'{new_dt.strftime("%H:%M:%S")}')
            detail = (f'К{lap["lap_number"]}: {old_dt.strftime("%H:%M:%S")} → '
                      f'{new_dt.strftime("%H:%M:%S")} (прохождение '
                      f'{format_secs(old_split)} → {format_secs(new_split)}){finish_note}')
            _log_timing(conn, 'manual', 'lap_edit', True, competition_id=cid,
                        heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=editor, detail=detail)
        flash(f'Круг К{lap["lap_number"]} обновлён (правил: {editor})', 'success')
        return redirect(url_for('races_page', cid=cid))
    finally: conn.close()


def lap_delete(lid):
    """Удалить круг (любой). Последующие круги перенумеровываются.

    Удаление последнего круга завершённого заезда снимает финиш (заезд снова идёт).
    Действие фиксируется в журнале с прежним временем круга.
    """
    conn = get_db()
    try:
        lap = conn.execute('SELECT * FROM laps WHERE id = ?', (lid,)).fetchone()
        if not lap: return 'Круг не найден', 404
        race = conn.execute('SELECT * FROM races WHERE id = ?', (lap['race_id'],)).fetchone()
        cid = race['competition_id']
        person = conn.execute(
            'SELECT p.number, p.full_name FROM participants p WHERE p.id = ?',
            (race['participant_id'],)).fetchone()
        start_dt = datetime.fromisoformat(race['start_time'])
        prev = conn.execute(
            'SELECT lap_time FROM laps WHERE race_id = ? AND lap_number < ? '
            'ORDER BY lap_number DESC LIMIT 1', (race['id'], lap['lap_number'])).fetchone()
        prev_dt = datetime.fromisoformat(prev['lap_time']) if prev else start_dt
        old_dt = datetime.fromisoformat(lap['lap_time'])
        split = (old_dt - prev_dt).total_seconds()

        max_lap = conn.execute('SELECT MAX(lap_number) FROM laps WHERE race_id = ?', (race['id'],)).fetchone()[0]
        is_last = lap['lap_number'] == max_lap
        had_finish = bool(race['finish_time'])
        editor = session.get('user')
        with conn:
            conn.execute('DELETE FROM laps WHERE id = ?', (lid,))
            conn.execute('UPDATE laps SET lap_number = lap_number - 1 '
                         'WHERE race_id = ? AND lap_number > ?', (race['id'], lap['lap_number']))
            finish_synced = is_last and had_finish
            if finish_synced:
                conn.execute("UPDATE races SET finish_time = NULL, status = 'running', laps_behind = 0 WHERE id = ?", (race['id'],))
                h = conn.execute('SELECT status FROM heats WHERE id = ?', (race['heat_id'],)).fetchone()
                if h and h['status'] == 'finished':
                    conn.execute("UPDATE heats SET status = 'running', finished_at = NULL WHERE id = ?", (race['heat_id'],))
            detail = (f'удалён К{lap["lap_number"]}: {old_dt.strftime("%H:%M:%S")} '
                      f'(прохождение {format_secs(split)})' + ('; финиш снят' if finish_synced else ''))
            _log_timing(conn, 'manual', 'lap_delete', True, competition_id=cid,
                        heat_id=race['heat_id'], race_id=race['id'],
                        participant_id=race['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=editor, detail=detail)

        flash('Круг удалён' + (' (финиш снят)' if is_last and had_finish else ''), 'success')
        return redirect(url_for('races_page', cid=cid))
    finally: conn.close()


def race_edit_finish(rid):
    """Правка финиша заезда: можно скорректировать и время последнего круга."""
    conn = get_db()
    try:
        r = conn.execute('SELECT * FROM races WHERE id = ?', (rid,)).fetchone()
        if not r: return 'Заезд не найден', 404
        cid = r['competition_id']
        if r['status'] != 'ok': flash('Финиш можно править только у завершённого заезда', 'error'); return redirect(url_for('races_page', cid=cid))
        person = conn.execute(
            'SELECT p.number, p.full_name FROM participants p WHERE p.id = ?',
            (r['participant_id'],)).fetchone()

        new_str = (request.form.get('finish_time') or '').strip()
        elapsed_str = (request.form.get('elapsed') or '').strip()
        start_dt = datetime.fromisoformat(r['start_time'])
        if elapsed_str:
            seconds = _parse_duration(elapsed_str)
            if seconds is None or seconds <= 0:
                flash('Неверный формат времени на дистанции', 'error'); return redirect(url_for('races_page', cid=cid))
            new_dt = start_dt + timedelta(seconds=seconds)
        else:
            try: new_dt = datetime.fromisoformat(new_str)
            except ValueError: flash('Неверный формат времени', 'error'); return redirect(url_for('races_page', cid=cid))

        if new_dt <= start_dt: flash('Финиш должен быть позже старта', 'error'); return redirect(url_for('races_page', cid=cid))

        laps = conn.execute('SELECT * FROM laps WHERE race_id = ? ORDER BY lap_number', (rid,)).fetchall()
        last_lap = laps[-1] if laps else None
        prev_lap = laps[-2] if len(laps) > 1 else None
        prev_dt = datetime.fromisoformat(prev_lap['lap_time']) if prev_lap else start_dt
        adjust_raw = request.form.get('adjust_last_lap')
        adjust = adjust_raw is None or adjust_raw in ('1', 'on', 'true')

        if adjust and last_lap:
            if new_dt <= prev_dt:
                flash('Финиш должен быть позже предыдущего круга', 'error'); return redirect(url_for('races_page', cid=cid))
        elif last_lap and new_dt <= datetime.fromisoformat(last_lap['lap_time']):
            flash('Финиш должен быть позже последнего круга', 'error'); return redirect(url_for('races_page', cid=cid))

        editor = session.get('user')
        editor_id = session.get('user_id')
        old_finish = datetime.fromisoformat(r['finish_time']) if r['finish_time'] else None
        lap_note = ''
        with conn:
            if adjust and last_lap:
                conn.execute('UPDATE laps SET lap_time = ?, user_id = ?, user_login = ? WHERE id = ?',
                             (new_dt.isoformat(), editor_id, editor, last_lap['id']))
                old_lap = datetime.fromisoformat(last_lap['lap_time'])
                lap_note = (f'; последний круг К{last_lap["lap_number"]}: '
                            f'{old_lap.strftime("%H:%M:%S")} → {new_dt.strftime("%H:%M:%S")}')
            conn.execute('UPDATE races SET finish_time = ? WHERE id = ?', (new_dt.isoformat(), rid))
            total = (new_dt - start_dt).total_seconds()
            old_total = ((old_finish - start_dt).total_seconds() if old_finish else None)
            detail = (f'финиш {old_finish.strftime("%H:%M:%S") if old_finish else "—"} → '
                      f'{new_dt.strftime("%H:%M:%S")} (дистанция '
                      f'{format_secs(old_total) if old_total is not None else "—"} → '
                      f'{format_secs(total)}){lap_note}')
            _log_timing(conn, 'manual', 'finish_edit', True, competition_id=cid,
                        heat_id=r['heat_id'], race_id=rid,
                        participant_id=r['participant_id'],
                        number=person['number'] if person else None,
                        full_name=person['full_name'] if person else None,
                        user_login=editor, detail=detail)

        flash(f'Время финиша обновлено: {new_dt.strftime("%H:%M:%S")} (дистанция {format_secs(total)})'
              + (', последний круг скорректирован' if adjust and last_lap else ''), 'success')
        return redirect(url_for('races_page', cid=cid))
    finally: conn.close()


RULES = [
    ('/races', 'races_page', races_page, ['GET']),
    ('/races/data', 'races_data', races_data, ['GET']),
    ('/heats/<int:hid>/rename', 'heat_rename', heat_rename, ['POST']),
    ('/races/create_heat', 'heat_create', heat_create, ['POST']),
    ('/races/split_heat', 'heat_split', heat_split, ['POST']),
    ('/heats/<int:hid>/start', 'heat_start', heat_start, ['POST']),
    ('/heats/<int:hid>/force_finish', 'heat_force_finish', heat_force_finish, ['POST']),
    ('/heats/<int:hid>/force_finish_and_next', 'heat_force_finish_and_next', heat_force_finish_and_next, ['POST']),
    ('/heats/<int:hid>/set_dns', 'heat_set_dns', heat_set_dns, ['POST']),
    ('/heats/<int:hid>/undns', 'heat_undns', heat_undns, ['POST']),
    ('/heats/<int:hid>/participants/add', 'heat_add_participant', heat_add_participant, ['POST']),
    ('/heats/<int:hid>/mark_dnf', 'heat_mark_dnf', heat_mark_dnf, ['POST']),
    ('/heats/<int:hid>/delete', 'heat_delete', heat_delete, ['POST']),
    ('/races/<int:rid>/undnf', 'race_undnf', race_undnf, ['POST']),
    ('/heats/<int:hid>/edit_start', 'heat_edit_start', heat_edit_start, ['POST']),
    ('/heats/<int:hid>/order', 'heat_order_save', heat_order_save, ['POST']),
    ('/heats/<int:hid>/reset_order', 'heat_order_reset', heat_order_reset, ['POST']),
    ('/heats/<int:hid>/sort', 'heat_sort_save', heat_sort_save, ['POST']),
    ('/heats/<int:hid>/start_at', 'heat_start_at_save', heat_start_at_save, ['POST']),
    ('/heats/<int:hid>/startlist', 'startlist_page', startlist_page, ['GET']),
    ('/heats/<int:hid>/startlist/fragment', 'startlist_fragment', startlist_fragment, ['GET']),
    ('/heats/<int:hid>/startlist.pdf', 'startlist_pdf', startlist_pdf, ['GET']),
    ('/heats/<int:hid>/startlist.xlsx', 'startlist_xlsx', startlist_xlsx, ['GET']),
    ('/heats/<int:hid>/startlist_link', 'startlist_link', startlist_link, ['POST']),
    ('/sl/<token>', 'startlist_public', startlist_public, ['GET']),
    ('/sl/<token>/fragment', 'startlist_public_fragment', startlist_public_fragment, ['GET']),
    ('/p/<slug>/sl/<int:hid>/fragment', 'public_startlist_fragment', public_startlist_fragment, ['GET']),
    ('/laps/<int:lid>/edit', 'lap_edit', lap_edit, ['POST']),
    ('/laps/<int:lid>/delete', 'lap_delete', lap_delete, ['POST']),
    ('/races/<int:rid>/edit_finish', 'race_edit_finish', race_edit_finish, ['POST']),
]
