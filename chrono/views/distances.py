# -*- coding: utf-8 -*-
"""Дистанции соревнования: именованные варианты этапов (круг×кругов+транзит)."""
from flask import flash, redirect, render_template, request, url_for

from chrono import triathlon
from chrono.db import get_db


def _distances_view(conn, cid):
    """Дистанции соревнования вместе с их этапами (для шаблона)."""
    result = []
    for d in triathlon.distances_of_comp(conn, cid):
        item = dict(d)
        stages = []
        for s in triathlon.distance_stages_of(conn, d['id']):
            si = dict(s)
            si['sport_label'] = triathlon.SPORT_LABELS.get(
                s['sport'], triathlon.stage_sport_label(s['sport'], s['lap_name']))
            stages.append(si)
        item['stages'] = stages
        result.append(item)
    return result


def _editor_rows(laps, stages):
    """Строки конструктора 1–5: значения дистанции либо значения по умолчанию."""
    by_ord = {int(s['ord']): s for s in stages}
    default_lap = laps[0] if laps else None
    rows = []
    for n in range(1, 6):
        existing = by_ord.get(n)
        if existing is not None:
            lap_id = existing['lap_type_id'] or (default_lap['id'] if default_lap else '')
        else:
            lap_id = default_lap['id'] if default_lap else ''
        lap = next((l for l in laps if str(l['id']) == str(lap_id)), default_lap)
        allowed = triathlon.lap_sports(lap)
        current_sport = existing['sport'] if existing is not None else None
        if current_sport and (not allowed or current_sport in allowed):
            sport = current_sport
        elif allowed:
            sport = allowed[0]
        else:
            sport = current_sport or 'run'
        rows.append({
            'n': n,
            'lap_type_id': lap_id,
            'sport': sport,
            'laps': existing['laps'] if existing is not None else 1,
            'transit_after': (bool(existing['transit_after'])
                              if existing is not None else n < 5),
            'order': n,
        })
    return rows


def distances_page(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        laps = conn.execute(
            'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY sort_order, id',
            (cid,)).fetchall()
        if request.method == 'POST':
            action = (request.form.get('action') or '').strip()
            if not action and request.form.get('stage_count') is not None:
                action = 'save_stages'
            distance_id = request.form.get('distance_id', type=int)

            def back(did=None):
                return redirect(url_for('distances_page', cid=cid, distance=did) if did
                                else url_for('distances_page', cid=cid))

            if action in ('create', 'add'):
                name = (request.form.get('name') or '').strip()
                try:
                    with conn:
                        new_id = triathlon.create_distance(conn, cid, name)
                except triathlon.TriathlonError as exc:
                    flash(str(exc), 'error')
                    return back()
                flash('Дистанция добавлена. Настройте её этапы.', 'success')
                return back(new_id)

            if action in ('delete', 'remove'):
                try:
                    with conn:
                        triathlon.delete_distance(conn, cid, distance_id)
                except triathlon.TriathlonError as exc:
                    flash(str(exc), 'error')
                    return back(distance_id)
                flash('Дистанция удалена', 'success')
                return back()

            if action in ('update', 'rename', 'move_up', 'move_down'):
                try:
                    with conn:
                        if action in ('update', 'rename'):
                            triathlon.update_distance(
                                conn, cid, distance_id,
                                name=(request.form.get('name') or '').strip() or None,
                                sort_order=request.form.get('sort_order') or None)
                        elif action == 'move_up':
                            triathlon.move_distance(conn, cid, distance_id, -1)
                        else:
                            triathlon.move_distance(conn, cid, distance_id, 1)
                except triathlon.TriathlonError as exc:
                    flash(str(exc), 'error')
                    return back(distance_id)
                flash('Дистанция сохранена', 'success')
                return back(distance_id)

            if action == 'save_stages':
                count = request.form.get('stage_count', type=int) or 0
                if count < triathlon.MIN_STAGES or count > triathlon.MAX_STAGES:
                    flash('Нужно от %d до %d этапов'
                          % (triathlon.MIN_STAGES, triathlon.MAX_STAGES), 'error')
                    return back(distance_id)
                if not laps:
                    flash('Сначала добавьте круг на странице «Круги»', 'error')
                    return back(distance_id)
                raw = []
                for i in range(1, count + 1):
                    order = request.form.get('stage%d_order' % i, type=int)
                    raw.append({
                        'key': i,
                        'order': order if order is not None else i,
                        'lap_type_id': (request.form.get('stage%d_lap_type_id' % i) or '').strip(),
                        'sport': (request.form.get('stage%d_sport' % i) or '').strip(),
                        'laps': (request.form.get('stage%d_laps' % i)
                                 or request.form.get('stage%d_laps_default' % i) or '1').strip(),
                        'transit_after': 1 if request.form.get('stage%d_transit_after' % i) else 0,
                    })
                ordered = sorted(raw, key=lambda s: (s['order'], s['key']))
                stages = []
                for idx, s in enumerate(ordered, start=1):
                    item = dict(s)
                    item['ord'] = idx
                    stages.append(item)
                try:
                    with conn:
                        triathlon.save_distance_stages(conn, cid, distance_id, stages)
                except triathlon.TriathlonError as exc:
                    flash(str(exc), 'error')
                    return back(distance_id)
                flash('Этапы дистанции сохранены', 'success')
                return back(distance_id)

            flash('Неизвестное действие', 'error')
            return back()

        distances = _distances_view(conn, cid)
        selected_id = request.args.get('distance', type=int)
        selected = next((d for d in distances if d['id'] == selected_id), None)
        if selected is None and distances:
            selected = distances[0]
        stage_rows = _editor_rows(laps, selected['stages'] if selected else [])
        stage_count = len(selected['stages']) if selected else 3
        if stage_count < triathlon.MIN_STAGES or stage_count > triathlon.MAX_STAGES:
            stage_count = 3
        return render_template(
            'distances.html', competition=comp, laps=laps, distances=distances,
            selected=selected, stage_rows=stage_rows, stage_count=stage_count,
            sport_options=[{'value': sp, 'label': triathlon.SPORT_LABELS[sp]}
                           for sp in triathlon.SPORTS],
            min_stages=triathlon.MIN_STAGES, max_stages=triathlon.MAX_STAGES)
    finally:
        conn.close()


RULES = [
    ('/competitions/<int:cid>/distances', 'distances_page', distances_page, ['GET', 'POST']),
]
