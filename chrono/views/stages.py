# -*- coding: utf-8 -*-
"""Этапы соревнования: конструктор из кругов + матрица «категория×этап».

Круг — справочник (вид(ы) спорта + длина), этап — круг × число кругов +
транзит + порядок. Дистанция категории — круги категории на каждом этапе.
"""
from flask import flash, redirect, render_template, request, url_for

from chrono import triathlon
from chrono.db import get_db


def _comp_laps(conn, cid):
    return conn.execute(
        'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY sort_order, id',
        (cid,)).fetchall()


def _comp_categories(conn, cid):
    return conn.execute(
        'SELECT id, name FROM categories WHERE competition_id = ? '
        'ORDER BY COALESCE(sort_order, id), name', (cid,)).fetchall()


def _default_sport(lap, current=None):
    """Вид по умолчанию: существующий, иначе первый допустимый у круга."""
    allowed = triathlon.lap_sports(lap)
    if current and (not allowed or current in allowed):
        return current
    if allowed:
        return allowed[0]
    return current or 'run'


def _stage_rows(conn, cid, laps, stages, matrix):
    """Строки конструктора 1–5: значения из шаблона либо значения по умолчанию."""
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
        current_sport = existing['sport'] if existing is not None else None
        rows.append({
            'n': n,
            'lap_type_id': lap_id,
            'sport': _default_sport(lap, current_sport),
            'laps_default': (existing['laps_default'] if existing is not None else 1),
            'transit_after': (bool(existing['transit_after'])
                              if existing is not None else n < 5),
            'order': n,
        })
    return rows


def stages_page(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        laps = _comp_laps(conn, cid)
        categories = _comp_categories(conn, cid)
        if request.method == 'POST':
            count = request.form.get('stage_count', type=int) or 0
            if count < triathlon.MIN_STAGES or count > triathlon.MAX_STAGES:
                flash('Нужно от %d до %d этапов'
                      % (triathlon.MIN_STAGES, triathlon.MAX_STAGES), 'error')
                return redirect(url_for('stages_page', cid=cid))
            if not laps:
                flash('Сначала добавьте круг на странице «Круги»', 'error')
                return redirect(url_for('stages_page', cid=cid))
            raw = []
            for i in range(1, count + 1):
                order = request.form.get('stage%d_order' % i, type=int)
                raw.append({
                    'key': i,
                    'order': order if order is not None else i,
                    'lap_type_id': (request.form.get('stage%d_lap_type_id' % i) or '').strip(),
                    'sport': (request.form.get('stage%d_sport' % i) or '').strip(),
                    'laps_default': (request.form.get('stage%d_laps_default' % i) or '1').strip(),
                    'transit_after': 1 if request.form.get('stage%d_transit_after' % i) else 0,
                    'label': (request.form.get('stage%d_label' % i) or '').strip(),
                    'length_km': (request.form.get('stage%d_length_km' % i) or '').strip(),
                })
            ordered = sorted(raw, key=lambda s: (s['order'], s['key']))
            key_to_ord = {s['key']: idx for idx, s in enumerate(ordered, start=1)}
            stages = []
            for s in ordered:
                item = dict(s)
                item['ord'] = key_to_ord[s['key']]
                stages.append(item)
            matrix = {}
            for i in range(1, count + 1):
                ord_ = key_to_ord[i]
                row = {}
                for cat in categories:
                    val = request.form.get('matrix_%d_%d' % (i, cat['id']))
                    if val is not None and str(val).strip() != '':
                        row[str(cat['id'])] = str(val).strip()
                if row:
                    matrix[str(ord_)] = row
            try:
                with conn:
                    triathlon.save_comp_stages(conn, cid, stages, matrix)
            except triathlon.TriathlonError as exc:
                flash(str(exc), 'error')
                return redirect(url_for('stages_page', cid=cid))
            flash('Этапы сохранены', 'success')
            return redirect(url_for('stages_page', cid=cid))
        stages = [dict(s) for s in triathlon.stages_of_comp(conn, cid)]
        matrix = triathlon.comp_matrix_by_ord(conn, cid)
        stage_count = len(stages)
        if stage_count < triathlon.MIN_STAGES or stage_count > triathlon.MAX_STAGES:
            stage_count = 3
        rows = _stage_rows(conn, cid, laps, stages, matrix)
        return render_template(
            'stages.html', competition=comp, laps=laps, categories=categories,
            stage_rows=rows, stage_count=stage_count,
            stage_matrix=matrix, has_stages=bool(stages),
            sport_options=[{'value': sp, 'label': triathlon.SPORT_LABELS[sp]}
                           for sp in triathlon.SPORTS],
            min_stages=triathlon.MIN_STAGES, max_stages=triathlon.MAX_STAGES)
    finally:
        conn.close()


RULES = [
    ('/competitions/<int:cid>/stages', 'stages_page', stages_page, ['GET', 'POST']),
]
