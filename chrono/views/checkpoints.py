# -*- coding: utf-8 -*-
"""Страница «Отсечки» и выбор отсечек для старта."""

from flask import flash, redirect, render_template, request, url_for

from chrono.auth import _require_admin
from chrono.checkpoints import (CheckpointError, delete_checkpoint, list_checkpoints,
                                reorder_checkpoints, save_checkpoint, set_heat_checkpoints)
from chrono.db import get_db


def checkpoints_page():
    if not _require_admin():
        return redirect(url_for('competitions_list'))
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        rows = list_checkpoints(conn, comp['id']) if comp else []
        next_order = (max([int(r['sort_order'] or 0) for r in rows]) + 1) if rows else 1
        return render_template('checkpoints.html', competition=comp, checkpoints=rows, next_order=next_order)
    finally:
        conn.close()


def checkpoint_save():
    if not _require_admin():
        return redirect(url_for('competitions_list'))
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not comp:
            flash('Соревнование не найдено', 'error')
            return redirect(url_for('competitions_list'))
        try:
            if conn.execute("SELECT 1 FROM heats WHERE competition_id = ? AND status = 'running' LIMIT 1",
                            (comp['id'],)).fetchone():
                raise CheckpointError('Нельзя менять отсечки во время старта')
            with conn:
                save_checkpoint(
                    conn, comp['id'],
                    request.form.get('name'),
                    request.form.get('sort_order'),
                    request.form.get('relative_pct'),
                    active=1 if request.form.get('active') else 0,
                    checkpoint_id=request.form.get('checkpoint_id', type=int),
                )
            flash('Отсечка сохранена', 'success')
        except CheckpointError as exc:
            flash(str(exc), 'error')
        return redirect(url_for('checkpoints_page'))
    finally:
        conn.close()


def checkpoint_row_save():
    if not _require_admin():
        return {'ok': False, 'error': 'Доступ только для администратора'}, 403
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        cid = request.form.get('checkpoint_id', type=int)
        if not comp or not cid:
            return {'ok': False, 'error': 'Отсечка не найдена'}, 400
        if conn.execute("SELECT 1 FROM heats WHERE competition_id = ? AND status = 'running' LIMIT 1",
                        (comp['id'],)).fetchone():
            return {'ok': False, 'error': 'Нельзя менять отсечки во время старта'}, 400
        try:
            with conn:
                save_checkpoint(conn, comp['id'], request.form.get('name'), request.form.get('sort_order'),
                                request.form.get('relative_pct'), active=1 if request.form.get('active') else 0,
                                checkpoint_id=cid)
            return {'ok': True}
        except CheckpointError as exc:
            return {'ok': False, 'error': str(exc)}, 400
    finally:
        conn.close()


def checkpoints_reorder():
    if not _require_admin():
        return {'ok': False, 'error': 'Доступ только для администратора'}, 403
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        if not comp:
            return {'ok': False, 'error': 'Соревнование не найдено'}, 400
        if conn.execute("SELECT 1 FROM heats WHERE competition_id = ? AND status = 'running' LIMIT 1",
                        (comp['id'],)).fetchone():
            return {'ok': False, 'error': 'Нельзя менять порядок во время старта'}, 400
        try:
            with conn:
                reorder_checkpoints(conn, comp['id'], (request.form.get('order') or '').split(','))
            return {'ok': True}
        except CheckpointError as exc:
            return {'ok': False, 'error': str(exc)}, 400
    finally:
        conn.close()


def checkpoint_delete():
    if not _require_admin():
        return redirect(url_for('competitions_list'))
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions LIMIT 1').fetchone()
        cid = request.form.get('checkpoint_id', type=int)
        if not comp or not cid:
            flash('Отсечка не найдена', 'error')
        else:
            try:
                if conn.execute("SELECT 1 FROM heats WHERE competition_id = ? AND status = 'running' LIMIT 1",
                                (comp['id'],)).fetchone():
                    raise CheckpointError('Нельзя менять отсечки во время старта')
                with conn:
                    delete_checkpoint(conn, comp['id'], cid)
                flash('Отсечка удалена', 'success')
            except CheckpointError as exc:
                flash(str(exc), 'error')
        return redirect(url_for('checkpoints_page'))
    finally:
        conn.close()


def heat_checkpoints_save(hid):
    if not _require_admin():
        return redirect(url_for('competitions_list'))
    conn = get_db()
    try:
        heat = conn.execute('SELECT * FROM heats WHERE id = ?', (hid,)).fetchone()
        if not heat:
            flash('Старт не найден', 'error')
            return redirect(url_for('races_page'))
        ids = request.form.getlist('checkpoint_id')
        try:
            if heat['status'] != 'pending':
                raise CheckpointError('Состав отсечек можно менять только до старта')
            with conn:
                set_heat_checkpoints(conn, hid, ids)
            flash('Отсечки старта сохранены', 'success')
        except CheckpointError as exc:
            flash(str(exc), 'error')
        return redirect(url_for('races_page'))
    finally:
        conn.close()


RULES = [
    ('/checkpoints', 'checkpoints_page', checkpoints_page, ['GET']),
    ('/checkpoints/save', 'checkpoint_save', checkpoint_save, ['POST']),
    ('/checkpoints/row', 'checkpoint_row_save', checkpoint_row_save, ['POST']),
    ('/checkpoints/reorder', 'checkpoints_reorder', checkpoints_reorder, ['POST']),
    ('/checkpoints/delete', 'checkpoint_delete', checkpoint_delete, ['POST']),
    ('/heats/<int:hid>/checkpoints', 'heat_checkpoints_save', heat_checkpoints_save, ['POST']),
]
