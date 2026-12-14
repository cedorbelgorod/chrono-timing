# -*- coding: utf-8 -*-
"""Маршруты участников, категорий и номеров."""

import io
import re
import sqlite3
from datetime import datetime

from flask import flash, jsonify, redirect, render_template, request, send_file, session, url_for
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from chrono.db import (_get_competition, _registry_find, get_db)
from chrono.settings import (
    PROTOCOL_DEFAULTS, RACE_FORMATS, _comp_format, _competition_start_year,
    _reload_settings_cache_from_db, get_cached_setting, set_cached_setting,
)
from chrono.timing import (DEFAULT_START_ORDER, _format_sort_spec, _heat_participant_counts,
                           _parse_sort_spec, _sort_spec_view)
from chrono.utils import (_age_range_hint, _age_range_years, _format_age_range,
                          _normalize_gender, _parse_age_range, _parse_year, _slugify)
from chrono.catalog import (
    CATEGORY_HEADER_ALIASES, HEADER_ALIASES, PARTICIPANT_SORTS,
    _apply_age_range, _auto_category, _category_age_hint,
    _cat_genders, _category_mismatch, _category_mismatch_reason, _category_overlaps,
    _cell_text, _find_header_col, _find_number_col,
    _invalidate_competition_meta, _issue_number, _issue_numbers_bulk, _join_genders,
    _next_number, _norm_header, _norm_name, _numbers_rows, _parse_gender_cell,
    _participants_redirect, _plabel, _scalar,
    _merge_participants, _without_number_count,
)
from chrono.logging_setup import (_app_logger)
from chrono.ratings import (
    DEFAULT_RATING_COLUMN, _active_rating_column, _column_label, _rating_column_id, _rating_for,
    _ratings_columns, _ratings_index, _ratings_refresh, _ratings_stats,
)
from chrono.registration_helpers import (_next_reg_number)
from chrono.results_helpers import (_base_url)
from chrono import triathlon



def _readiness_stats(conn, cid):
    """Качественные счётчики «Готовности к старту».

    Каждый счётчик — проблема, которую видно в отфильтрованном списке:
    ноль означает «готово».
    """
    def count(sql, params=()):
        return conn.execute(sql, params).fetchone()[0]

    mismatch = 0
    for row in conn.execute(
            'SELECT p.gender, p.birth_year, c.gender AS cat_gender, '
            'c.year_from AS cat_year_from, c.year_to AS cat_year_to '
            'FROM participants p JOIN categories c ON c.id = p.category_id '
            'WHERE p.competition_id = ?', (cid,)).fetchall():
        reason = _category_mismatch_reason(
            {'gender': row['cat_gender'], 'year_from': row['cat_year_from'],
             'year_to': row['cat_year_to']},
            row['gender'], row['birth_year'])
        if reason:
            mismatch += 1
    return {
        'laps': count('SELECT COUNT(*) FROM lap_types WHERE competition_id = ?', (cid,)),
        'laps_ready': count(
            "SELECT COUNT(*) FROM lap_types WHERE competition_id = ? "
            "AND COALESCE(TRIM(length_km), '') <> ''", (cid,)),
        'categories': count('SELECT COUNT(*) FROM categories WHERE competition_id = ?', (cid,)),
        'participants': count('SELECT COUNT(*) FROM participants WHERE competition_id = ?', (cid,)),
        'numbers': count(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND number IS NOT NULL',
            (cid,)),
        'heats': count('SELECT COUNT(*) FROM heats WHERE competition_id = ?', (cid,)),
        'no_category': count(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND category_id IS NULL',
            (cid,)),
        'no_number': count(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND number IS NULL',
            (cid,)),
        'not_in_heats': count(
            "SELECT COUNT(*) FROM participants p WHERE p.competition_id = ? "
            "AND NOT EXISTS (SELECT 1 FROM heat_participants hp "
            "                JOIN heats h ON h.id = hp.heat_id "
            "                WHERE hp.participant_id = p.id "
            "                AND h.competition_id = p.competition_id)", (cid,)),
        'mismatch': mismatch,
        'empty_heats': count(
            "SELECT COUNT(*) FROM heats h WHERE h.competition_id = ? "
            "AND h.status IN ('pending', 'running') "
            "AND NOT EXISTS (SELECT 1 FROM heat_participants hp "
            "                WHERE hp.heat_id = h.id AND hp.status = 'active')", (cid,)),
        'no_start_at': count(
            "SELECT COUNT(*) FROM heats WHERE competition_id = ? "
            "AND status IN ('pending', 'running') "
            "AND COALESCE(TRIM(start_at), '') = ''", (cid,)),
    }


def competitions_list():
    """Дашборд подготовки соревнования: настройки, чеклист готовности, ссылки."""
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        stats = _readiness_stats(conn, cid)
        settings = {k: get_cached_setting(k, '') for k in PROTOCOL_DEFAULTS}
        settings['itt_start_interval'] = get_cached_setting('itt_start_interval', '30')
        settings['itt_countdown_sound'] = get_cached_setting('itt_countdown_sound', '1')
        settings['start_date'] = get_cached_setting('start_date', '')
        settings['rating_column'] = _active_rating_column()
        settings['board_page_seconds'] = get_cached_setting('board_page_seconds', '10')
        settings['default_start_order'] = get_cached_setting('default_start_order', DEFAULT_START_ORDER)
        default_sort_spec = _sort_spec_view(_parse_sort_spec(settings['default_start_order']))
        protocol_filled = bool((settings.get('proto_title') or '').strip())
        rating_count, rating_updated, _raw_columns = _ratings_stats()
        rating_columns = _ratings_columns()
        rating_ids = {c['id'] for c in rating_columns}
        if (not settings['rating_column'] and DEFAULT_RATING_COLUMN in rating_ids):
            with conn:
                set_cached_setting(conn, 'rating_column', DEFAULT_RATING_COLUMN)
            settings['rating_column'] = DEFAULT_RATING_COLUMN
        # Шаблон триатлона живёт на отдельной странице «Этапы»; здесь только вид
        # соревнования и параметры транзита.
        comp_kind = triathlon.comp_kind(conn, cid)
        return render_template('competitions.html', competition=comp, stats=stats,
                               settings=settings, race_format=_comp_format(comp),
                               formats=RACE_FORMATS, protocol_filled=protocol_filled,
                               rating_columns=rating_columns, rating_count=rating_count,
                               rating_updated=rating_updated,
                               default_rating_column=DEFAULT_RATING_COLUMN,
                               default_sort_spec=default_sort_spec,
                               comp_kind=comp_kind,
                               comp_transit_mode=(comp['transit_mode'] or 'skip'),
                               comp_auto_next=1 if comp['auto_next_start'] else 0)
    finally: conn.close()


def competition_format_save():
    """Параметры разделки (интервал, звук). Тип старта задаётся при создании."""
    conn = get_db()
    try:
        _get_competition(conn)
        interval = request.form.get('itt_start_interval', type=int)
        if interval is None:
            try:
                interval = int(float(get_cached_setting('itt_start_interval', '30') or 30))
            except (TypeError, ValueError):
                interval = 30
        interval = max(5, min(600, interval))
        sound = '1' if request.form.get('itt_countdown_sound') else '0'
        with conn:
            conn.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                         ('itt_start_interval', str(interval)))
            conn.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                         ('itt_countdown_sound', sound))
        _reload_settings_cache_from_db(conn)
        _invalidate_competition_meta()
        _app_logger.info('ITT settings: interval=%s sound=%s', interval, sound)
        flash(f'Параметры разделки сохранены: интервал {interval} с', 'success')
    finally:
        conn.close()
    return redirect(url_for('competitions_list'))


def competition_triathlon_save():
    """Вид соревнования и параметры транзита.

    Этапы и матрица категорий редактируются на отдельной странице «Этапы»
    (chrono.views.stages); здесь их нет.
    """
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        kind = (request.form.get('kind') or 'single').strip()
        if kind not in ('single', 'triathlon'):
            kind = 'single'
        transit_mode = (request.form.get('transit_mode') or 'skip').strip()
        if transit_mode not in triathlon.TRANSIT_MODES:
            transit_mode = 'skip'
        auto_raw = (request.form.get('auto_next_start') or '0').strip().lower()
        auto_next_start = 1 if auto_raw in ('1', 'true', 'on', 'yes') else 0
        with conn:
            conn.execute(
                'UPDATE competitions SET kind = ?, transit_mode = ?, auto_next_start = ? '
                'WHERE id = ?', (kind, transit_mode, auto_next_start, cid))
        if kind == 'triathlon':
            flash('Вид соревнования сохранён: триатлон. Дистанции — на странице «Дистанции»', 'success')
        else:
            flash('Вид соревнования сохранён: обычный', 'success')
    finally:
        conn.close()
    return redirect(url_for('competitions_list'))


def competition_rating_save():
    """Какой рейтинг (столбец из ratings-all.csv) использовать для сортировки."""
    conn = get_db()
    try:
        _get_competition(conn)
        column = _rating_column_id((request.form.get('rating_column') or '').strip())
        allowed = {c['id'] for c in _ratings_columns()}
        if column and column not in allowed:
            flash('Такого рейтинга нет в загруженном файле', 'error')
            return redirect(url_for('competitions_list'))
        with conn:
            set_cached_setting(conn, 'rating_column', column)
        flash('Рейтинг для сортировки сохранён: ' + _column_label(column) if column
              else 'Рейтинг отключён', 'success')
    finally:
        conn.close()
    return redirect(url_for('competitions_list'))


def competition_rating_refresh():
    """Обновить кэш рейтингов bike.cedor.ru."""
    count, columns, error = _ratings_refresh()
    if error:
        flash(error, 'error')
    else:
        current = _active_rating_column()
        allowed = {c['id'] for c in columns}
        if (not current or current not in allowed) and DEFAULT_RATING_COLUMN in allowed:
            conn = get_db()
            try:
                with conn:
                    set_cached_setting(conn, 'rating_column', DEFAULT_RATING_COLUMN)
            finally:
                conn.close()
        flash(f'Рейтинги обновлены: {count} спортсменов, столбцов: {len(columns)}', 'success')
    return redirect(url_for('competitions_list'))


def competition_start_date_save():
    """Плановая дата старта. При смене года — вопрос о пересчёте категорий."""
    is_ajax = request.headers.get('X-Requested-With') == 'fetch'
    conn = get_db()
    try:
        comp = _get_competition(conn)
        cid = comp['id']
        raw = (request.form.get('start_date') or '').strip()
        if raw:
            try:
                normalized = datetime.strptime(raw, '%Y-%m-%d').strftime('%Y-%m-%d')
            except ValueError:
                if is_ajax:
                    return jsonify({'ok': False, 'error': 'Дата должна быть в формате ГГГГ-ММ-ДД'}), 400
                flash('Дата должна быть в формате ГГГГ-ММ-ДД', 'error')
                return redirect(url_for('competitions_list'))
        else:
            normalized = ''
        old = (get_cached_setting('start_date', '') or '').strip()
        old_year = int(old[:4]) if old[:4].isdigit() else None
        new_year = int(normalized[:4]) if normalized[:4].isdigit() else None
        year_changed = old_year != new_year
        recalc_raw = request.form.get('recalc')
        if recalc_raw is None:
            recalc_raw = request.form.get('confirm')
        chosen = recalc_raw in ('0', '1')
        need_recalc = recalc_raw == '1'
        participants = conn.execute(
            'SELECT COUNT(*) FROM participants WHERE competition_id = ?', (cid,)).fetchone()[0]
        if year_changed and participants and not chosen:
            if is_ajax:
                return jsonify({'ok': False, 'need_confirm': True, 'old_date': old,
                                'new_date': normalized, 'old_year': old_year,
                                'new_year': new_year, 'participants': participants})
            return render_template('start_date_confirm.html', competition=comp,
                                   start_date=normalized, old_year=old_year,
                                   new_year=new_year, participants=participants)
        with conn:
            conn.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                         ('start_date', normalized))
            _reload_settings_cache_from_db(conn)
            recalc = 0
            if new_year:
                _apply_age_range(conn, cid, new_year)
                if need_recalc:
                    for p in conn.execute(
                            'SELECT id, gender, birth_year, category_id FROM participants '
                            'WHERE competition_id = ?', (cid,)).fetchall():
                        cat = _auto_category(conn, cid, p['gender'], p['birth_year'])
                        if cat and cat != p['category_id']:
                            conn.execute('UPDATE participants SET category_id = ? WHERE id = ?',
                                         (cat, p['id']))
                            recalc += 1
        if is_ajax:
            return jsonify({'ok': True, 'date': normalized, 'recalculated': recalc,
                            'year_changed': year_changed})
        if need_recalc and recalc:
            flash(f'Дата старта сохранена, категории пересчитаны: {recalc}', 'success')
        elif year_changed and participants and chosen and not need_recalc:
            flash('Дата старта сохранена. Категории участников не пересчитывались.', 'success')
        else:
            flash('Дата старта сохранена', 'success')
        return redirect(url_for('competitions_list'))
    finally:
        conn.close()


def competition_edit(cid):
    """Название соревнования. Для fetch (автосохранение) отвечает JSON."""
    name = request.form.get('name', '').strip()
    is_ajax = request.headers.get('X-Requested-With') == 'fetch'
    if not name:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'Название не может быть пустым'}), 400
        flash('Название пустое', 'error')
        return redirect(url_for('competitions_list'))
    conn = get_db()
    try:
        with conn: conn.execute('UPDATE competitions SET name = ? WHERE id = ?', (name, cid))
        _invalidate_competition_meta()
        if is_ajax:
            return jsonify({'ok': True, 'name': name})
        flash('Название сохранено', 'success'); return redirect(url_for('competitions_list'))
    finally: conn.close()


def competition_start_order_save():
    """Сортировка стартов по умолчанию (порядок и направления ключей)."""
    is_ajax = request.headers.get('X-Requested-With') == 'fetch'
    raw = (request.form.get('default_start_order') or '').strip()
    value = _format_sort_spec(_parse_sort_spec(raw))
    conn = get_db()
    try:
        _get_competition(conn)
        with conn:
            set_cached_setting(conn, 'default_start_order', value)
        if is_ajax:
            return jsonify({'ok': True, 'value': value})
        flash('Сортировка стартов сохранена', 'success')
        return redirect(url_for('competitions_list'))
    finally:
        conn.close()


def competition_board_save():
    """Автоперелистывание групп на табло: секунды на страницу."""
    is_ajax = request.headers.get('X-Requested-With') == 'fetch'
    raw = (request.form.get('board_page_seconds') or '').strip()
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        value = 10
    value = max(3, min(120, value))
    conn = get_db()
    try:
        _get_competition(conn)
        with conn:
            set_cached_setting(conn, 'board_page_seconds', str(value))
        if is_ajax:
            return jsonify({'ok': True, 'value': value})
        flash('Настройка табло сохранена', 'success')
        return redirect(url_for('competitions_list'))
    finally:
        conn.close()


def competition_links(cid):
    """Все публичные адреса соревнования и короткие ссылки стартов."""
    conn = get_db()
    try:
        comp = _get_competition(conn)
        if not comp or comp['id'] != cid:
            return 'Соревнование не найдено', 404
        entry = _registry_find(session.get('comp')) or {}
        counts = _heat_participant_counts(conn, cid)
        heats = []
        for h in conn.execute('SELECT * FROM heats WHERE competition_id = ? ORDER BY heat_number', (cid,)).fetchall():
            c = counts.get(h['id'], {'total': 0, 'active': 0})
            token = h['startlist_token'] if 'startlist_token' in h.keys() else None
            heats.append({
                'id': h['id'],
                'number': h['heat_number'],
                'name': h['name'] or '',
                'status': h['status'],
                'total': c['active'],
                'token': token,
                'short_url': (_base_url() + url_for('startlist_public', token=token)) if token else '',
            })
        return render_template('competition_links.html', competition=comp,
                               slug=entry.get('slug') or '', archived=bool(entry.get('archived')),
                               heats=heats, registration=get_cached_setting('reg_enabled', '0') == '1',
                               base_url=_base_url())
    finally:
        conn.close()


def _comp_laps(conn, cid):
    return conn.execute(
        'SELECT * FROM lap_types WHERE competition_id = ? ORDER BY sort_order, id',
        (cid,)).fetchall()


def _pick_lap(conn, cid, raw_id):
    laps = _comp_laps(conn, cid)
    if not laps:
        return None
    try:
        lap_id = int(raw_id)
    except (TypeError, ValueError):
        lap_id = 0
    for lap in laps:
        if lap['id'] == lap_id:
            return lap
    return laps[0]


def _comp_distances(conn, cid):
    return triathlon.distances_of_comp(conn, cid)


def _pick_distance(conn, cid, raw_id):
    """Дистанция соревнования по id; без совпадения — None."""
    distances = _comp_distances(conn, cid)
    if not distances:
        return None
    try:
        distance_id = int(raw_id)
    except (TypeError, ValueError):
        distance_id = 0
    for distance in distances:
        if distance['id'] == distance_id:
            return distance
    return None


def _lap_values(lap):
    if not lap:
        return None, None, None, None
    return lap['length_km'], lap['hd'], lap['ms'], lap['ts']


def categories_list(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        start_year = _competition_start_year()
        is_tri = triathlon.comp_kind(conn, cid) == 'triathlon'
        comp_laps = _comp_laps(conn, cid)
        default_lap = comp_laps[0] if comp_laps else None
        distances = _comp_distances(conn, cid)
        default_distance = distances[0] if distances else None
        form = {'name': '', 'laps_total': '1', 'gender': [], 'age_range': '',
                'lap_type_id': default_lap['id'] if default_lap else '',
                'distance_id': default_distance['id'] if default_distance else ''}
        form_error = None
        error_field = None
        if request.method == 'POST':
            form = {
                'name': (request.form.get('name') or '').strip(),
                'laps_total': (request.form.get('laps_total') or '').strip() or '1',
                'gender': request.form.getlist('gender'),
                'age_range': (request.form.get('age_range') or '').strip(),
                'lap_type_id': request.form.get('lap_type_id') or (default_lap['id'] if default_lap else ''),
                'distance_id': request.form.get('distance_id') or (default_distance['id'] if default_distance else ''),
            }
            name = form['name']
            lap = _pick_lap(conn, cid, form['lap_type_id'])
            distance = _pick_distance(conn, cid, form['distance_id'])
            try:
                laps = int(form['laps_total'])
            except ValueError:
                laps = 0
            gender = _join_genders(form['gender'])
            age_min, age_max, age_err = _parse_age_range(form['age_range'])
            if not name:
                form_error, error_field = 'Введите название категории', 'name'
            elif is_tri and distances and not distance:
                form_error, error_field = 'Выберите дистанцию', 'distance_id'
            elif not is_tri and laps < 1:
                form_error, error_field = 'Кругов должно быть не меньше 1', 'laps_total'
            elif age_err:
                form_error, error_field = age_err, 'age_range'
            else:
                year_from, year_to = _age_range_years(start_year, age_min, age_max)
                try:
                    with conn:
                        if is_tri:
                            # Дистанция категории-триатлона задаётся именованным вариантом;
                            # круг и laps_total категории не используются.
                            cur = conn.execute(
                                'INSERT INTO categories (competition_id, name, gender, age_range, '
                                'year_from, year_to, distance_id) VALUES (?, ?, ?, ?, ?, ?, ?)',
                                (cid, name, gender, form['age_range'], year_from, year_to,
                                 distance['id'] if distance else None))
                        else:
                            lap_length, hd, ms, ts = _lap_values(lap)
                            cur = conn.execute(
                                'INSERT INTO categories (competition_id, name, laps_total, gender, age_range, '
                                'year_from, year_to, lap_type_id, lap_length, hd, ms, ts) '
                                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                                (cid, name, laps, gender, form['age_range'], year_from, year_to,
                                 lap['id'] if lap else None, lap_length, hd, ms, ts))
                        # порядок сортировки по умолчанию = ID категории
                        conn.execute('UPDATE categories SET sort_order = id WHERE id = ?', (cur.lastrowid,))
                    flash('Добавлено', 'success')
                    return redirect(url_for('categories_list', cid=cid))
                except sqlite3.IntegrityError:
                    form_error, error_field = f'«{name}» уже есть', 'name'
            # ошибка: страница рендерится сразу, введённые значения сохраняются
        categories = conn.execute(
            'SELECT c.*, d.name AS distance_name FROM categories c '
            'LEFT JOIN distances d ON d.id = c.distance_id '
            'WHERE c.competition_id = ? '
            'ORDER BY COALESCE(c.sort_order, c.id), c.id', (cid,)).fetchall()
        counts = {row['category_id']: row['n'] for row in conn.execute(
            'SELECT category_id, COUNT(*) AS n FROM participants '
            'WHERE competition_id = ? AND category_id IS NOT NULL '
            'GROUP BY category_id', (cid,))}
        return render_template('categories.html', competition=comp, categories=categories,
                               count_laps=conn.execute(
                                   'SELECT COUNT(*) FROM lap_types WHERE competition_id = ?', (cid,)).fetchone()[0],
                               laps=comp_laps, distances=distances,
                               overlaps=_category_overlaps(categories), counts=counts,
                               open_heats=_open_heat_counts(conn, cid),
                               start_year=start_year,
                               age_hints={c['id']: _category_age_hint(c, start_year) for c in categories},
                               form=form, form_error=form_error, error_field=error_field,
                               submitted={}, row_errors={},
                               triathlon=is_tri)
    finally: conn.close()


def categories_template(cid):
    """Шаблон Excel для импорта категорий."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
    finally:
        conn.close()
    wb = Workbook()
    ws = wb.active
    ws.title = 'Категории'
    ws.append(['Название', 'Кругов', 'Пол', 'Возраст'])
    ws.append(['Мужчины 18+', 5, 'М', '18-'])
    ws.append(['Женщины 18+', 4, 'Ж', '18-'])
    ws.append(['Мальчики 8 лет и младше', 2, 'М', '-8'])
    ws.append(['Юноши 12–14', 3, 'М', '12-14'])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for i, w in enumerate([32, 10, 8, 14], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name='kategorii-shablon.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def categories_import(cid):
    """Импорт категорий из Excel: проверка и предпросмотр."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        upload = request.files.get('file')
        if not upload or not upload.filename:
            flash('Выберите файл Excel (.xlsx)', 'error')
            return redirect(url_for('categories_list', cid=cid))
        try:
            wb = load_workbook(io.BytesIO(upload.read()), read_only=True, data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
        except Exception as ex:
            flash(f'Не удалось прочитать файл: {ex}', 'error')
            return redirect(url_for('categories_list', cid=cid))
        if not rows:
            flash('Файл пуст', 'error')
            return redirect(url_for('categories_list', cid=cid))

        header = [_norm_header(h) for h in rows[0]]
        cols = {k: _find_header_col(header, aliases) for k, aliases in CATEGORY_HEADER_ALIASES.items()}
        if cols['name'] is None:
            flash('В файле нет колонки «Название»', 'error')
            return redirect(url_for('categories_list', cid=cid))
        start_year = _competition_start_year()

        existing = {}
        for c in conn.execute('SELECT name FROM categories WHERE competition_id = ?', (cid,)).fetchall():
            existing[_norm_name(c['name'])] = c['name']

        def cell(idx):
            return rows_i[idx] if idx is not None and idx < len(rows_i) else None

        parsed, seen = [], {}
        ok = 0
        for i, rows_i in enumerate(rows[1:], start=2):
            if rows_i is None:
                continue
            name = _cell_text(cell(cols['name']))
            if not name:
                continue
            laps_raw = cell(cols['laps'])
            try:
                laps = int(float(str(laps_raw).replace(',', '.'))) if laps_raw not in (None, '') else 1
            except (TypeError, ValueError):
                laps = 0
            gender = _parse_gender_cell(cell(cols['gender']))
            age_raw = _cell_text(cell(cols['age'])) if cols.get('age') is not None else ''
            age_min, age_max, age_err = _parse_age_range(age_raw)
            if not age_raw and cols.get('age') is None:
                # старый формат: годы рождения → возраст
                y1 = _parse_year(cell(cols['year_from']))
                y2 = _parse_year(cell(cols['year_to']))
                if y1 is not None or y2 is not None:
                    age_min = (start_year - y2) if y2 is not None else None
                    age_max = (start_year - y1) if y1 is not None else None
                    if age_min is not None:
                        age_min = max(0, age_min)
                    if age_max is not None:
                        age_max = max(0, age_max)
            age_range = _format_age_range(age_min, age_max)

            status, message = 'new', ''
            key = _norm_name(name)
            if key in existing:
                status, message = 'dup', f'Уже есть: «{existing[key]}»'
            elif key in seen:
                status, message = 'dup', f'Повтор строки {seen[key]}'
            elif laps < 1:
                status, message = 'error', 'Кругов должно быть не меньше 1'
            elif age_err:
                status, message = 'error', age_err
            else:
                seen[key] = i
            if status == 'new':
                ok += 1
            year_from, year_to = _age_range_years(start_year, age_min, age_max)
            parsed.append({'row': i, 'name': name, 'laps': laps or 1, 'gender': gender,
                           'age_range': age_range, 'year_from': year_from, 'year_to': year_to,
                           'status': status, 'message': message})

        if not parsed:
            flash('В файле нет строк с категориями', 'error')
            return redirect(url_for('categories_list', cid=cid))
        return render_template('categories_import.html', competition=comp, rows=parsed, ok=ok)
    finally:
        conn.close()


def categories_import_confirm(cid):
    """Записывает проверенные категории из предпросмотра."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        start_year = _competition_start_year()
        indices = {int(m.group(1)) for k in request.form if (m := re.match(r'row_(\d+)_name$', k))}
        added, skipped = 0, 0
        with conn:
            for i in sorted(indices):
                prefix = f'row_{i}_'
                name = (request.form.get(prefix + 'name') or '').strip()
                if not name:
                    continue
                try:
                    laps = int(request.form.get(prefix + 'laps', type=int) or 1)
                except (TypeError, ValueError):
                    laps = 1
                gender = (request.form.get(prefix + 'gender') or '').strip() or None
                age_range = (request.form.get(prefix + 'age_range') or '').strip()
                age_min, age_max, _age_err = _parse_age_range(age_range)
                year_from, year_to = _age_range_years(start_year, age_min, age_max)
                try:
                    lap = _pick_lap(conn, cid, None)
                    lap_length, hd, ms, ts = _lap_values(lap)
                    cur = conn.execute(
                        'INSERT INTO categories (competition_id, name, laps_total, gender, age_range, '
                        'year_from, year_to, lap_type_id, lap_length, hd, ms, ts) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (cid, name, max(1, laps), gender, age_range, year_from, year_to,
                         lap['id'] if lap else None, lap_length, hd, ms, ts))
                    conn.execute('UPDATE categories SET sort_order = id WHERE id = ?', (cur.lastrowid,))
                    added += 1
                except sqlite3.IntegrityError:
                    skipped += 1
        flash(f'Импорт категорий: добавлено {added}' + (f', пропущено {skipped}' if skipped else ''), 'success')
        return redirect(url_for('categories_list', cid=cid))
    finally:
        conn.close()


def _open_heat_counts(conn, cid):
    """Сколько незавершённых стартов использует каждую категорию."""
    return {
        row['category_id']: row['n']
        for row in conn.execute(
            'SELECT hc.category_id, COUNT(DISTINCT h.id) AS n '
            'FROM heat_categories hc JOIN heats h ON h.id = hc.heat_id '
            "WHERE h.competition_id = ? AND h.status IN ('pending', 'running') "
            'GROUP BY hc.category_id', (cid,)).fetchall()
    }


def _refinalize_finished_category_laps(conn, hid, cid, category_id, laps):
    """Пересчитывает результаты ЗАВЕРШЁННОГО старта при правке кругов категории.

    Без этого правка кругов постфактум оставляла рассинхрон: категория менялась,
    а заезды завершённого старта нет — финишировавшие числились «lapped/DNF».
    Явные DNF/DNS сохраняем; для ok/lapped/running пересчитываем по числу отметок.
    """
    races = conn.execute(
        'SELECT r.id, r.status, r.finish_time FROM races r JOIN participants p ON p.id = r.participant_id '
        'WHERE r.heat_id = ? AND r.competition_id = ? AND p.category_id = ?',
        (hid, cid, category_id)).fetchall()
    changed = 0
    for r in races:
        lap_rows = conn.execute(
            'SELECT lap_time FROM laps WHERE race_id = ? ORDER BY lap_number', (r['id'],)).fetchall()
        n = len(lap_rows)
        last = lap_rows[-1]['lap_time'] if lap_rows else None
        if r['status'] in ('dnf', 'dns'):
            conn.execute('UPDATE races SET laps_total = ?, planned_laps = ? WHERE id = ?', (laps, laps, r['id']))
            changed += 1
            continue
        if n >= laps:
            fin = r['finish_time'] or last
            conn.execute("UPDATE races SET laps_total = ?, planned_laps = ?, laps_behind = 0, status = 'ok', finish_time = ? WHERE id = ?",
                         (laps, laps, fin, r['id']))
        elif n == 0:
            conn.execute("UPDATE races SET laps_total = ?, planned_laps = ?, laps_behind = 0, status = 'dnf', finish_time = NULL WHERE id = ?",
                         (laps, laps, r['id']))
        else:
            conn.execute("UPDATE races SET laps_total = ?, planned_laps = ?, laps_behind = ?, status = 'lapped', finish_time = NULL WHERE id = ?",
                         (laps, laps, laps - n, r['id']))
        changed += 1
    return changed


def _apply_category_laps(conn, cid, category_id, laps):
    """Пробрасывает новое число кругов в старты категории.

    У незавершённых стартов обновляем только незавершённые заезды, чтобы не
    переписывать уже показанные результаты. Завершённые старты пересчитываем
    (_refinalize_finished_category_laps), иначе правка кругов постфактум
    оставляла финишировавших в «lapped/DNF».
    """
    heats = conn.execute(
        'SELECT DISTINCT h.id, h.status FROM heats h '
        'JOIN heat_categories hc ON hc.heat_id = h.id '
        'WHERE h.competition_id = ? AND hc.category_id = ?',
        (cid, category_id)).fetchall()
    races_updated = 0
    finished = 0
    for h in heats:
        if h['status'] in ('pending', 'running'):
            cur = conn.execute(
                'UPDATE races SET laps_total = ?, planned_laps = ? '
                'WHERE heat_id = ? AND status = \'running\' '
                'AND participant_id IN (SELECT id FROM participants '
                '                       WHERE competition_id = ? AND category_id = ?)',
                (laps, laps, h['id'], cid, category_id))
            races_updated += cur.rowcount
        elif h['status'] == 'finished':
            races_updated += _refinalize_finished_category_laps(conn, h['id'], cid, category_id, laps)
            finished += 1
    return len(heats), races_updated


def categories_row_save(cid):
    """Автосохранение одной категории (AJAX). Возвращает JSON с подсказкой годов."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
        is_tri = triathlon.comp_kind(conn, cid) == 'triathlon'
        cat_id = request.form.get('cat_id', type=int)
        cat = conn.execute('SELECT * FROM categories WHERE id = ? AND competition_id = ?',
                           (cat_id, cid)).fetchone()
        if not cat:
            return jsonify({'ok': False, 'error': 'Категория не найдена'}), 404
        start_year = _competition_start_year()
        distance = None
        distance_given = 'distance_id' in request.form
        if is_tri:
            lap = None
            lap_length = hd = ms = ts = None
            distances = _comp_distances(conn, cid)
            if distance_given:
                raw_distance = (request.form.get('distance_id') or '').strip()
                distance = _pick_distance(conn, cid, raw_distance)
                if raw_distance and not distance:
                    return jsonify({'ok': False, 'error': 'Дистанция не найдена'})
                if distances and not distance:
                    return jsonify({'ok': False, 'error': 'Выберите дистанцию'})
            else:
                distance = conn.execute('SELECT * FROM distances WHERE id = ?',
                                        (cat['distance_id'],)).fetchone() if cat['distance_id'] else None
        else:
            lap = _pick_lap(conn, cid, request.form.get('lap_type_id') or request.form.get('lap_id'))
            if not lap:
                return jsonify({'ok': False, 'error': 'Сначала создайте круг'}), 400
            lap_length, hd, ms, ts = _lap_values(lap)
        name = (request.form.get('name') or '').strip()
        laps_raw = (request.form.get('laps') or '').strip()
        laps = int(laps_raw) if laps_raw.isdigit() else None
        sort_raw = (request.form.get('sort') or '').strip()
        sort_order = int(sort_raw) if sort_raw.lstrip('-').isdigit() else cat['id']
        gender = _join_genders(request.form.getlist('gender'))
        age_range = (request.form.get('age_range') or '').strip()
        age_min, age_max, age_err = _parse_age_range(age_range)
        if not name:
            return jsonify({'ok': False, 'error': 'Введите название категории'})
        if not is_tri and (laps is None or laps < 1):
            return jsonify({'ok': False, 'error': 'Кругов должно быть не меньше 1'})
        if age_err:
            return jsonify({'ok': False, 'error': age_err})
        year_from, year_to = _age_range_years(start_year, age_min, age_max)
        heats_updated = 0
        races_updated = 0
        apply_to_heats = request.form.get('apply_to_heats') == '1'
        try:
            with conn:
                if is_tri:
                    # Дистанция категории-триатлона — именованный вариант.
                    conn.execute(
                        'UPDATE categories SET name = ?, gender = ?, age_range = ?, '
                        'year_from = ?, year_to = ?, sort_order = ?, distance_id = ? WHERE id = ?',
                        (name, gender, age_range, year_from, year_to, sort_order,
                         distance['id'] if distance else None, cat_id))
                else:
                    conn.execute(
                        'UPDATE categories SET name = ?, laps_total = ?, lap_type_id = ?, '
                        'lap_length = ?, hd = ?, ms = ?, ts = ?, gender = ?, age_range = ?, '
                        'year_from = ?, year_to = ?, sort_order = ? WHERE id = ?',
                        (name, laps, lap['id'], lap_length, hd, ms, ts,
                         gender, age_range, year_from, year_to, sort_order, cat_id))
                    if apply_to_heats and laps != cat['laps_total']:
                        heats_updated, races_updated = _apply_category_laps(
                            conn, cid, cat_id, laps)
        except sqlite3.IntegrityError:
            return jsonify({'ok': False, 'error': f'«{name}» уже есть'})
        hint = _age_range_hint(start_year, age_min, age_max)
        payload = {'ok': True, 'age_range': age_range, 'age_hint': hint,
                   'year_from': year_from, 'year_to': year_to, 'laps': laps,
                   'sort_order': sort_order,
                   'heats_updated': heats_updated, 'races_updated': races_updated}
        if is_tri:
            payload.update({'distance_id': distance['id'] if distance else None,
                            'distance_name': distance['name'] if distance else ''})
        else:
            payload.update({'lap_type_id': lap['id'], 'lap_name': lap['name']})
        return jsonify(payload)
    finally:
        conn.close()


def categories_save_all(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        start_year = _competition_start_year()
        is_tri = triathlon.comp_kind(conn, cid) == 'triathlon'
        ids = sorted({int(m.group(1)) for k in request.form if (m := re.match(r'^cat_(\d+)_name$', k))})
        updated, errors = 0, []
        submitted, row_errors = {}, {}
        with conn:
            for cat_id in ids:
                cat = conn.execute('SELECT * FROM categories WHERE id = ? AND competition_id = ?', (cat_id, cid)).fetchone()
                if not cat: continue
                raw = {
                    'name': (request.form.get(f'cat_{cat_id}_name') or '').strip(),
                    'sort_order': (request.form.get(f'cat_{cat_id}_sort') or '').strip(),
                    'laps': (request.form.get(f'cat_{cat_id}_laps') or '').strip(),
                    'lap_type_id': (request.form.get(f'cat_{cat_id}_lap_id') or '').strip(),
                    'distance_id': (request.form.get(f'cat_{cat_id}_distance_id') or '').strip(),
                    'gender': _join_genders(request.form.getlist(f'cat_{cat_id}_gender')),
                    'age_range': (request.form.get(f'cat_{cat_id}_age_range') or '').strip(),
                }
                submitted[cat_id] = raw
                name = raw['name']
                # порядок сортировки: пусто → как ID категории
                sort_order = int(raw['sort_order']) if raw['sort_order'].lstrip('-').isdigit() else cat['id']
                laps = int(raw['laps']) if raw['laps'].lstrip('-').isdigit() else None
                lap = None if is_tri else _pick_lap(
                    conn, cid, raw['lap_type_id'] or (cat['lap_type_id'] or ''))
                lap_length, hd, ms, ts = _lap_values(lap)
                distance_id = None
                if is_tri:
                    distance_field = f'cat_{cat_id}_distance_id'
                    if distance_field in request.form:
                        raw_distance = raw['distance_id']
                        distance = _pick_distance(conn, cid, raw_distance)
                        if raw_distance and not distance:
                            distance_id = cat['distance_id']
                            row_errors[cat_id] = ('Дистанция не найдена', 'distance_id')
                            errors.append(f'«{name}»: дистанция не найдена')
                            continue
                        distance_id = distance['id'] if distance else None
                    else:
                        distance_id = cat['distance_id']
                gender = raw['gender']
                age_min, age_max, age_err = _parse_age_range(raw['age_range'])
                year_from, year_to = _age_range_years(start_year, age_min, age_max)
                if (name == cat['name'] and sort_order == (cat['sort_order'] if cat['sort_order'] is not None else cat['id'])
                        and (is_tri and distance_id == cat['distance_id'] or
                             (not is_tri and (laps == cat['laps_total']
                                              and (lap['id'] if lap else None) == cat['lap_type_id'])))
                        and gender == cat['gender'] and raw['age_range'] == (cat['age_range'] or '')
                        and year_from == cat['year_from'] and year_to == cat['year_to']): continue

                def _fail(msg, field):
                    errors.append(msg)
                    row_errors[cat_id] = (msg, field)

                if not name:
                    _fail(f'«{cat["name"]}»: пустое название', 'name'); continue
                if not is_tri and (laps is None or laps < 1):
                    _fail(f'«{name}»: кругов должно быть не меньше 1', 'laps'); continue
                if not is_tri and not lap:
                    _fail(f'«{name}»: сначала создайте круг', 'lap_id'); continue
                if age_err:
                    _fail(f'«{name}»: {age_err.lower()}', 'age_range'); continue
                try:
                    if is_tri:
                        # Круг и laps_total категории для триатлона не используются.
                        conn.execute('UPDATE categories SET name = ?, gender = ?, age_range = ?, '
                                     'year_from = ?, year_to = ?, sort_order = ?, distance_id = ? '
                                     'WHERE id = ?',
                                     (name, gender, raw['age_range'],
                                      year_from, year_to, sort_order, distance_id, cat_id))
                    else:
                        conn.execute('UPDATE categories SET name = ?, laps_total = ?, lap_type_id = ?, '
                                     'lap_length = ?, hd = ?, ms = ?, ts = ?, gender = ?, age_range = ?, '
                                     'year_from = ?, year_to = ?, sort_order = ? WHERE id = ?',
                                     (name, laps, lap['id'], lap_length, hd, ms, ts, gender, raw['age_range'],
                                      year_from, year_to, sort_order, cat_id))
                    updated += 1
                except sqlite3.IntegrityError:
                    _fail(f'«{name}» уже есть', 'name')
        if errors:
            # не теряем введённое: показываем страницу с подсвеченными полями
            categories = conn.execute(
                'SELECT c.*, d.name AS distance_name FROM categories c '
                'LEFT JOIN distances d ON d.id = c.distance_id '
                'WHERE c.competition_id = ? ORDER BY COALESCE(c.sort_order, c.id), c.id',
                (cid,)).fetchall()
            for e in errors[:8]: flash(e, 'error')
            if len(errors) > 8: flash(f'… и ещё {len(errors) - 8} ошибок', 'error')
            counts = {row['category_id']: row['n'] for row in conn.execute(
                'SELECT category_id, COUNT(*) AS n FROM participants '
                'WHERE competition_id = ? AND category_id IS NOT NULL '
                'GROUP BY category_id', (cid,))}
            return render_template('categories.html', competition=comp, categories=categories,
                                   laps=_comp_laps(conn, cid), distances=_comp_distances(conn, cid),
                                   overlaps=_category_overlaps(categories), counts=counts,
                                   open_heats=_open_heat_counts(conn, cid),
                                   start_year=start_year,
                                   age_hints={c['id']: _category_age_hint(c, start_year) for c in categories},
                                   form={'name': '', 'laps_total': '1', 'gender': [], 'age_range': ''},
                                   form_error=None, error_field=None,
                                   submitted=submitted, row_errors=row_errors,
                                   triathlon=is_tri)
        if updated: flash(f'Сохранено: {updated}', 'success')
        if not updated and not errors: flash('Изменений нет', 'success')
        return redirect(url_for('categories_list', cid=cid))
    finally: conn.close()


def _merge_error(message, cid, is_ajax, code=400):
    if is_ajax:
        return jsonify({'ok': False, 'error': message}), code
    flash(message, 'error')
    return redirect(url_for('categories_list', cid=cid))


def categories_merge(cid):
    """Объединение категорий: участники переезжают в выбранную целевую.

    Название, круги и порядок целевой не меняются; пол и возраст — объединение
    диапазонов. Категории, участвовавшие в проведённых стартах, не трогаем.
    """
    is_ajax = request.headers.get('X-Requested-With') == 'fetch'
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        raw_ids = [v for v in request.form.getlist('ids') if str(v).strip()]
        raw_target = (request.form.get('target_id') or '').strip()
        delete_sources = request.form.get('delete_sources') in ('1', 'on', 'true')
        try:
            ids = sorted({int(v) for v in raw_ids})
            target = int(raw_target)
        except (TypeError, ValueError):
            return _merge_error('Некорректный выбор категорий', cid, is_ajax)
        if len(ids) < 2:
            return _merge_error('Выберите хотя бы две категории', cid, is_ajax)
        if target not in ids:
            return _merge_error('Выберите категорию, в которую объединять', cid, is_ajax)
        ph = ','.join('?' * len(ids))
        cats = conn.execute(
            f'SELECT * FROM categories WHERE competition_id = ? AND id IN ({ph})',
            (cid, *ids)).fetchall()
        if len(cats) != len(ids):
            return _merge_error('Некоторые категории не найдены', cid, is_ajax)
        by_id = {c['id']: c for c in cats}
        target_cat = by_id[target]
        sources = [i for i in ids if i != target]
        s_ph = ','.join('?' * len(sources))

        used = conn.execute(
            'SELECT DISTINCT c.name FROM categories c '
            'JOIN heat_categories hc ON hc.category_id = c.id '
            'JOIN heats h ON h.id = hc.heat_id '
            'LEFT JOIN races r ON r.heat_id = h.id '
            f'WHERE c.id IN ({s_ph}) '
            "AND h.status = 'running' "
            'ORDER BY c.name', tuple(sources)).fetchall()
        if used:
            names = ', '.join(f'«{r["name"]}»' for r in used)
            return _merge_error(
                f'Нельзя объединять категории, участвовавшие в стартах: {names}. '
                'Сначала завершите эти старты.', cid, is_ajax)

        # условия целевой категории НЕ меняем: участники, которые не подходят,
        # будут подсвечены в списке участников («не по возрасту»)
        moved = conn.execute(
            f'SELECT COUNT(*) FROM participants WHERE competition_id = ? '
            f'AND category_id IN ({s_ph})', (cid, *sources)).fetchone()[0]

        with conn:
            conn.execute(
                f'UPDATE participants SET category_id = ? WHERE competition_id = ? '
                f'AND category_id IN ({s_ph})', (target, cid, *sources))
            conn.execute(
                'INSERT OR IGNORE INTO heat_categories (heat_id, category_id) '
                f'SELECT heat_id, ? FROM heat_categories WHERE category_id IN ({s_ph})',
                (target, *sources))
            conn.execute(f'DELETE FROM heat_categories WHERE category_id IN ({s_ph})',
                         tuple(sources))
            if delete_sources:
                conn.execute(
                    f'DELETE FROM categories WHERE competition_id = ? AND id IN ({s_ph})',
                    (cid, *sources))

        mismatch = 0
        for p in conn.execute(
                'SELECT gender, birth_year FROM participants '
                'WHERE competition_id = ? AND category_id = ?', (cid, target)).fetchall():
            if _category_mismatch(target_cat, p['gender'], p['birth_year']):
                mismatch += 1

        msg = (f'Объединено: {len(sources)} → «{target_cat["name"]}»; '
               f'участников переехало: {moved}'
               + ('' if delete_sources else '; исходные категории сохранены'))
        flash(msg, 'success')
        if mismatch:
            flash(f'Условия целевой категории не менялись: {mismatch} участн. '
                  'не подходят под них и подсвечены в списке участников.', 'error')

        if is_ajax:
            return jsonify({'ok': True, 'merged': len(sources), 'moved': moved,
                            'target': target_cat['name'], 'mismatch': mismatch})
        return redirect(url_for('categories_list', cid=cid))
    finally:
        conn.close()


def categories_export(cid):
    """Экспорт категорий в Excel — формат совместим с импортом категорий."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        rows = conn.execute(
            'SELECT * FROM categories WHERE competition_id = ? '
            'ORDER BY COALESCE(sort_order, id), id', (cid,)).fetchall()
    finally:
        conn.close()
    wb = Workbook()
    ws = wb.active
    ws.title = 'Категории'
    ws.append(['Название', 'Кругов', 'Пол', 'Возраст'])
    for c in rows:
        allowed = _cat_genders(c['gender'])
        gender = 'МЖ' if allowed == {'M', 'F'} else ('М' if 'M' in allowed else 'Ж')
        ws.append([c['name'], c['laps_total'], gender, c['age_range'] or ''])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for i, w in enumerate([32, 10, 8, 14], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True,
        download_name=f'kategorii-{_slugify(comp["name"])}.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def participants_export(cid):
    """Экспорт участников в Excel — формат совместим с импортом участников."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        rows = conn.execute(
            'SELECT p.*, c.name AS category_name FROM participants p '
            'LEFT JOIN categories c ON c.id = p.category_id '
            'WHERE p.competition_id = ? '
            'ORDER BY p.number IS NULL, p.number, p.full_name', (cid,)).fetchall()
    finally:
        conn.close()
    wb = Workbook()
    ws = wb.active
    ws.title = 'Участники'
    ws.append(['Номер', 'ФИО', 'Год рождения', 'Пол', 'Категория', 'Город', 'Команда',
               'Стартовый взнос'])
    for p in rows:
        g = (p['gender'] or '').upper()
        ws.append([
            p['number'] if p['number'] is not None else '',
            p['full_name'],
            p['birth_year'] or '',
            'М' if g == 'M' else ('Ж' if g == 'F' else ''),
            p['category_name'] or '',
            p['city'] or '',
            p['team'] or '',
            'Да' if p['fee_paid'] else 'Нет',
        ])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for i, w in enumerate([8, 34, 14, 6, 28, 18, 22, 18], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True,
        download_name=f'uchastniki-{_slugify(comp["name"])}.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def categories_reorder(cid):
    """Автосохранение порядка категорий после перетаскивания строк (AJAX)."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'message': 'Соревнование не найдено'}), 404
        raw = request.form.get('order')
        if raw is None:
            payload = request.get_json(silent=True) or {}
            raw = payload.get('order')
        if isinstance(raw, (list, tuple)):
            ids = [int(x) for x in raw if str(x).strip().isdigit()]
        else:
            ids = [int(x) for x in re.split(r'[,\s]+', str(raw or '')) if x.strip().isdigit()]
        if not ids:
            return jsonify({'ok': False, 'message': 'Пустой порядок'}), 400
        placeholders = ','.join('?' * len(ids))
        found = {r['id'] for r in conn.execute(
            f'SELECT id FROM categories WHERE competition_id = ? AND id IN ({placeholders})',
            [cid] + ids).fetchall()}
        if len(found) != len(set(ids)):
            return jsonify({'ok': False, 'message': 'Категория не найдена в этом соревновании'}), 400
        with conn:
            for pos, cat_id in enumerate(ids, start=1):
                conn.execute('UPDATE categories SET sort_order = ? WHERE id = ? AND competition_id = ?',
                             (pos, cat_id, cid))
        return jsonify({'ok': True, 'saved': len(ids)})
    finally:
        conn.close()


def category_delete(catid):
    conn = get_db()
    try:
        cat = conn.execute('SELECT * FROM categories WHERE id = ?', (catid,)).fetchone()
        if not cat: return 'Не найдено', 404
        cid = cat['competition_id']
        if conn.execute('SELECT COUNT(*) FROM participants WHERE category_id = ?', (catid,)).fetchone()[0] > 0:
            flash('В категории есть участники', 'error'); return redirect(url_for('categories_list', cid=cid))
        with conn:
            conn.execute('DELETE FROM heat_categories WHERE category_id = ?', (catid,))
            conn.execute('DELETE FROM categories WHERE id = ?', (catid,))
        flash('Удалено', 'success'); return redirect(url_for('categories_list', cid=cid))
    finally: conn.close()


PARTICIPANTS_PER_PAGE = 50
PARTICIPANTS_PER_OPTIONS = (50, 100, 200)


def _sql_like_contains(needle):
    """Шаблон LIKE «содержит» с экранированием % и _ (ESCAPE '\\')."""
    text = str(needle or '')
    for ch in ('\\', '%', '_'):
        text = text.replace(ch, '\\' + ch)
    return '%' + text + '%'


def _participants_per_arg(raw):
    """Размер страницы из запроса: только из разрешённого списка."""
    try:
        per = int(raw)
    except (TypeError, ValueError):
        return PARTICIPANTS_PER_PAGE
    return per if per in PARTICIPANTS_PER_OPTIONS else PARTICIPANTS_PER_PAGE


def _participants_page_arg(raw):
    try:
        page = int(raw)
    except (TypeError, ValueError):
        return 1
    return page if page > 0 else 1


def participants_list(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        categories = conn.execute('SELECT * FROM categories WHERE competition_id = ? ORDER BY COALESCE(sort_order, id), name', (cid,)).fetchall()

        q = request.args.get('q', '').strip()
        cat = request.args.get('cat', '').strip()
        city = request.args.get('city', '').strip()
        team = request.args.get('team', '').strip()
        gender = request.args.get('gender', '').strip()
        year_op = request.args.get('year_op', '').strip()
        year1_raw = request.args.get('year1', '').strip()
        year2_raw = request.args.get('year2', '').strip()
        # Фильтры-ссылки из «Готовности к старту»: без номера / не в стартах / не по категории.
        on = ('1', 'on', 'true')
        nonum = request.args.get('nonum', '').strip().lower() in on
        noheat = request.args.get('noheat', '').strip().lower() in on
        mismatch = request.args.get('mismatch', '').strip().lower() in on
        order = request.args.get('order', 'category').strip()
        if order not in PARTICIPANT_SORTS: order = 'category'
        # C4: страница по N участников — не тянем и не рендерим всех сразу.
        per = _participants_per_arg(request.args.get('per'))
        page = _participants_page_arg(request.args.get('page'))

        where, params = ['p.competition_id = ?'], [cid]
        if cat == '0':
            where.append('p.category_id IS NULL')
        elif cat.isdigit():
            where.append('p.category_id = ?'); params.append(int(cat))
        if gender in ('M', 'F'): where.append('p.gender = ?'); params.append(gender)
        if nonum:
            where.append('p.number IS NULL')
        if noheat:
            # «без старта» = нет членства ни в одном старте (включая finished),
            # иначе финишировавшие ложно считались бы не размещёнными.
            where.append(
                "NOT EXISTS (SELECT 1 FROM heat_participants hp "
                "JOIN heats h ON h.id = hp.heat_id "
                "WHERE hp.participant_id = p.id "
                "AND h.competition_id = p.competition_id)")

        y1, y2 = _parse_year(year1_raw), _parse_year(year2_raw)
        if y1 is not None:
            if year_op == 'gt': where.append('p.birth_year > ?'); params.append(y1)
            elif year_op == 'lt': where.append('p.birth_year < ?'); params.append(y1)
            elif year_op == 'between':
                if y2 is not None:
                    where.append('p.birth_year BETWEEN ? AND ?'); params += [min(y1, y2), max(y1, y2)]
                else:
                    where.append('p.birth_year >= ?'); params.append(y1)
            else: where.append('p.birth_year = ?'); params.append(y1)
        elif year_op == 'between' and y2 is not None:
            where.append('p.birth_year <= ?'); params.append(y2)

        # Кириллица: SQLite без ICU не умеет регистронезависимый LIKE. На соединении
        # зарегистрирована chrono_norm() (Python lower + ё→е + пробелы), поэтому
        # город, команда и поиск фильтруются в SQL и не тянут всю таблицу.
        if q:
            needle = _norm_name(q)
            if needle:
                like = _sql_like_contains(needle)
                where.append("(chrono_norm(p.full_name) LIKE ? ESCAPE '\\' "
                             "OR CAST(COALESCE(p.number, '') AS TEXT) LIKE ? ESCAPE '\\')")
                params += [like, like]
        if city:
            needle = _norm_name(city)
            if needle:
                where.append("chrono_norm(COALESCE(p.city, '')) LIKE ? ESCAPE '\\'")
                params.append(_sql_like_contains(needle))
        if team:
            needle = _norm_name(team)
            if needle:
                where.append("chrono_norm(COALESCE(p.team, '')) LIKE ? ESCAPE '\\'")
                params.append(_sql_like_contains(needle))

        tables = ('FROM participants p LEFT JOIN categories c ON c.id = p.category_id '
                  f'WHERE {" AND ".join(where)}')
        sql = ('SELECT p.*, c.name AS category_name, c.laps_total AS category_laps '
               f'{tables} ORDER BY {PARTICIPANT_SORTS[order]}')
        cats_by_id = {c['id']: c for c in categories}
        rating_column = _active_rating_column()
        # В Python остаются только сложные фильтры/сортировка: несоответствие
        # категории (возраст/пол) и рейтинг из отдельной БД. Город/команда/поиск
        # уже отфильтрованы в SQL выше.
        python_side = bool(mismatch
                           or (rating_column and order in ('rating', 'rating_desc')))
        all_rows = None
        ratings_all = {}
        if python_side:
            all_rows = conn.execute(sql, params).fetchall()
            if mismatch:
                # Та же логика, что и у подсветки в списке: пол + возраст категории.
                all_rows = [p for p in all_rows
                            if cats_by_id.get(p['category_id'])
                            and _category_mismatch_reason(cats_by_id[p['category_id']],
                                                          p['gender'], p['birth_year'])]
            if rating_column and order in ('rating', 'rating_desc'):
                rating_index = _ratings_index()
                for p in all_rows:
                    ratings_all[p['id']] = _rating_for(
                        rating_index, p['full_name'], p['birth_year'], rating_column)
                # сортируем после расчёта рейтинга; при равенстве — по номеру
                all_rows.sort(key=lambda p: p['number'] if p['number'] is not None else 10 ** 9)
                all_rows.sort(key=lambda p: ratings_all.get(p['id'], 0) or 0,
                              reverse=(order == 'rating_desc'))
            shown_total = len(all_rows)
        else:
            shown_total = _scalar(conn, 'SELECT COUNT(*) ' + tables, *params) or 0
        pages = max(1, (shown_total + per - 1) // per)
        if page > pages:
            page = pages
        offset = (page - 1) * per
        if all_rows is not None:
            parts = all_rows[offset:offset + per]
        elif shown_total:
            parts = conn.execute(sql + ' LIMIT ? OFFSET ?',
                                 params + [per, offset]).fetchall()
        else:
            parts = []
        total_all = _scalar(conn, 'SELECT COUNT(*) FROM participants WHERE competition_id = ?', cid)
        has_none_category = bool(_scalar(conn, 'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND category_id IS NULL', cid))
        base_params = {k: v for k, v in (
            ('q', q), ('cat', cat), ('city', city), ('team', team), ('gender', gender),
            ('year_op', year_op), ('year1', year1_raw), ('year2', year2_raw),
            ('nonum', '1' if nonum else ''), ('noheat', '1' if noheat else ''),
            ('mismatch', '1' if mismatch else ''), ('per', str(per))) if v}
        sort_urls = {}
        for col in ('number', 'name', 'year', 'rating', 'category', 'gender', 'city', 'team'):
            def make(key, _bp=base_params):
                return url_for('participants_list', cid=cid, **dict(_bp, order=key))
            state = 'asc' if order == col else ('desc' if order == col + '_desc' else None)
            sort_urls[col] = {'asc': make(col), 'desc': make(col + '_desc'), 'state': state}

        filters = {'q': q, 'cat': cat, 'city': city, 'team': team, 'gender': gender,
                   'year_op': year_op, 'year1': year1_raw, 'year2': year2_raw, 'order': order,
                   'nonum': '1' if nonum else '', 'noheat': '1' if noheat else '',
                   'mismatch': '1' if mismatch else ''}
        # Ссылки пагинации обязаны сохранять ВСЕ фильтры, сортировку и размер страницы.
        page_args = {k: v for k, v in filters.items() if v}
        page_args['per'] = per

        def page_url(number):
            return url_for('participants_list', cid=cid, page=number, **page_args)

        pager = {
            'page': page, 'pages': pages, 'per': per,
            'per_options': PARTICIPANTS_PER_OPTIONS,
            'prev': page_url(page - 1) if page > 1 else None,
            'next': page_url(page + 1) if page < pages else None,
            'first': page_url(1) if page > 1 else None,
            'last': page_url(pages) if page < pages else None,
            'per_urls': {n: url_for('participants_list', cid=cid, page=1,
                                    **dict(page_args, per=n))
                         for n in PARTICIPANTS_PER_OPTIONS},
        }
        ratings = {}
        if rating_column:
            rating_index = _ratings_index()
            for p in parts:
                value = ratings_all.get(p['id'])
                ratings[p['id']] = value if value is not None else _rating_for(
                    rating_index, p['full_name'], p['birth_year'], rating_column)
        mismatch_reasons = {}
        for p in parts:
            cat = cats_by_id.get(p['category_id'])
            if not cat:
                continue
            reason = _category_mismatch_reason(cat, p['gender'], p['birth_year'])
            if reason:
                mismatch_reasons[p['id']] = reason
        return render_template('participants.html', competition=comp, participants=parts,
                               categories=categories, q=q, total=total_all, shown=shown_total,
                               filters=filters, sort_urls=sort_urls,
                               page=page, pages=pages, per=per, pager=pager,
                               add_open=request.args.get('add') == '1',
                               has_none_category=has_none_category,
                               mismatch_reasons=mismatch_reasons,
                               rating_column=rating_column, ratings=ratings,
                               rating_column_label=_column_label(rating_column),
                               # без служебного add=1, иначе панель открывалась бы после
                               # каждого автосохранения/массовой операции
                               qs='&'.join(p for p in request.query_string.decode(
                                   'utf-8', 'ignore').split('&') if p and not p.startswith('add=')),
                               next_default=_next_reg_number(conn, cid))
    finally: conn.close()


def _number_item(row):
    """JSON-представление участника для страницы номеров."""
    keys = row.keys()
    return {
        'id': row['id'],
        'full_name': row['full_name'],
        'birth_year': row['birth_year'],
        'category_name': row['category_name'],
        'city': row['city'],
        'number': row['number'],
        'legacy_number': row['legacy_number'] if 'legacy_number' in keys else None,
    }


def numbers_page(cid):
    """Быстрая выдача стартовых номеров (участник подошёл к судье на старте)."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404

        if request.method == 'POST':
            pid = request.form.get('pid', type=int)
            number, err = _issue_number(conn, cid, pid, request.form.get('number'))
            if err:
                flash(err, 'error')
            else:
                person = conn.execute('SELECT full_name FROM participants WHERE id = ?', (pid,)).fetchone()
                flash(f'Номер {number} выдан: {person["full_name"]}', 'success')
            return redirect(url_for('numbers_page', cid=cid, q=request.form.get('q', '')))

        q = request.args.get('q', '').strip()
        rows = _numbers_rows(conn, cid, q)
        return render_template('numbers.html', competition=comp, rows=rows, q=q,
                               without=_without_number_count(conn, cid),
                               next_number=_next_number(conn, cid))
    finally:
        conn.close()


def numbers_issue(cid):
    """AJAX-выдача номера: JSON вместо redirect, страница не перезагружается."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
        pid = request.form.get('pid', type=int) or request.args.get('pid', type=int)
        raw = request.form.get('number')
        if raw is None:
            raw = request.args.get('number', '')
        number, err = _issue_number(conn, cid, pid, raw)
        if err:
            return jsonify({'ok': False, 'error': err}), 409 if 'занят' in err else 400
        person = conn.execute('SELECT full_name FROM participants WHERE id = ?', (pid,)).fetchone()
        full_name = person['full_name'] if person else ''
        return jsonify({
            'ok': True, 'pid': pid, 'number': number, 'full_name': full_name,
            'without': _without_number_count(conn, cid),
            'next_number': _next_number(conn, cid),
            'message': f'Выдан №{number}: {full_name}',
        })
    finally:
        conn.close()


def numbers_search(cid):
    """Лёгкий JSON-поиск участников по ФИО, ID или номеру для страницы номеров."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
        q = request.args.get('q', '').strip()
        rows = _numbers_rows(conn, cid, q)
        return jsonify({
            'ok': True, 'q': q, 'items': [_number_item(p) for p in rows], 'count': len(rows),
            'without': _without_number_count(conn, cid),
            'next_number': _next_number(conn, cid),
        })
    finally:
        conn.close()


def numbers_bulk(cid):
    """Массовая выдача номеров по порядку (JSON): всем без номера или выбранным."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
        pids = request.form.getlist('pid', type=int) or None
        issued, skipped, err = _issue_numbers_bulk(conn, cid, pids)
        if err:
            return jsonify({'ok': False, 'error': err}), 400
        message = f'Выдано номеров: {len(issued)}' if issued else 'Нет участников без номера'
        return jsonify({
            'ok': True, 'issued': issued, 'count': len(issued), 'skipped': len(skipped),
            'message': message,
            'without': _without_number_count(conn, cid),
            'next_number': _next_number(conn, cid),
        })
    finally:
        conn.close()


def participants_bulk(cid):
    """Массовые операции над выбранными участниками."""
    pids = request.form.getlist('pid', type=int)
    action = request.form.get('bulk', '')
    back = request.form.get('back', '')
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        if not pids:
            flash('Не выбран ни один участник', 'error')
            return _participants_redirect(cid, back)
        ph = ','.join('?' * len(pids))

        if action == 'category':
            raw = (request.form.get('bulk_category') or '').strip()
            cat_id = int(raw) if raw else None
            if cat_id is not None and not conn.execute(
                    'SELECT id FROM categories WHERE id = ? AND competition_id = ?', (cat_id, cid)).fetchone():
                flash('Категория не найдена', 'error'); return _participants_redirect(cid, back)
            with conn:
                conn.execute(f'UPDATE participants SET category_id = ? WHERE competition_id = ? AND id IN ({ph})',
                             [cat_id, cid] + pids)
            flash(f'Категория назначена участникам: {len(pids)}', 'success')
        elif action == 'city':
            value = (request.form.get('bulk_city') or '').strip() or None
            with conn:
                conn.execute(f'UPDATE participants SET city = ? WHERE competition_id = ? AND id IN ({ph})',
                             [value, cid] + pids)
            flash(f'Город задан участникам: {len(pids)}', 'success')
        elif action == 'team':
            value = (request.form.get('bulk_team') or '').strip() or None
            with conn:
                conn.execute(f'UPDATE participants SET team = ? WHERE competition_id = ? AND id IN ({ph})',
                             [value, cid] + pids)
            flash(f'Команда задана участникам: {len(pids)}', 'success')
        elif action == 'merge':
            # C6: объединение дублей — заезды, круги и отметки переходят на оставляемую запись.
            keep_raw = request.form.get('bulk_keep', type=int)
            unique_pids = list(dict.fromkeys(pids))
            if len(unique_pids) < 2:
                flash('Для объединения выберите минимум две записи', 'error')
            else:
                keep_id = keep_raw if keep_raw in unique_pids else min(unique_pids)
                ok, err, stats = _merge_participants(
                    conn, cid, keep_id, [pid for pid in unique_pids if pid != keep_id])
                if ok:
                    flash(f'Записи объединены в ID {keep_id}: перенесено заездов '
                          f'{stats["races_moved"]}, объединено заездов {stats["races_merged"]} '
                          f'(кругов {stats["laps_moved"]}), удалено дублей {stats["deleted"]}',
                          'success')
                else:
                    flash(err, 'error')
        elif action == 'delete':
            with conn:
                conn.execute(f'DELETE FROM participants WHERE competition_id = ? AND id IN ({ph})',
                             [cid] + pids)
            flash(f'Удалено участников: {len(pids)}', 'success')
        else:
            flash('Неизвестное действие', 'error')
        return _participants_redirect(cid, back)
    finally: conn.close()


def participant_row_save(cid):
    """Автосохранение одной строки участника (AJAX). Возвращает JSON."""
    conn = get_db()
    try:
        p = conn.execute('SELECT * FROM participants WHERE id = ? AND competition_id = ?',
                         (request.form.get('pid', type=int), cid)).fetchone()
        if not p:
            return jsonify({'ok': False, 'error': 'Участник не найден'}), 404
        number_str = (request.form.get('number') or '').strip()
        full_name = (request.form.get('full_name') or '').strip()
        birth_year_str = (request.form.get('birth_year') or '').strip()
        category_raw = (request.form.get('category_id') or '').strip()
        category_id = int(category_raw) if category_raw.isdigit() else None
        gender = (request.form.get('gender') or '').strip()
        city = (request.form.get('city') or '').strip() or None
        team = (request.form.get('team') or '').strip() or None
        fee_paid = 1 if (request.form.get('fee_paid') or '').lower() in ('1', 'on', 'true', 'yes') else 0
        try:
            number_int = int(number_str) if number_str else None
        except ValueError:
            return jsonify({'ok': False, 'error': 'Неверный номер'})
        if number_int is not None and number_int < 1:
            return jsonify({'ok': False, 'error': 'Номер должен быть больше нуля'})
        if not full_name:
            return jsonify({'ok': False, 'error': 'ФИО обязательно'})
        if gender not in ('M', 'F'):
            return jsonify({'ok': False, 'error': 'Не выбран пол'})
        year_int = _parse_year(birth_year_str)
        if birth_year_str and year_int is None:
            return jsonify({'ok': False, 'error': 'Неверный год'})
        if category_id is not None and not conn.execute(
                'SELECT id FROM categories WHERE id = ? AND competition_id = ?',
                (category_id, cid)).fetchone():
            return jsonify({'ok': False, 'error': 'Категория не найдена'})
        try:
            with conn:
                conn.execute(
                    'UPDATE participants SET number = ?, full_name = ?, birth_year = ?, '
                    'category_id = ?, gender = ?, city = ?, team = ?, fee_paid = ? WHERE id = ?',
                    (number_int, full_name, year_int, category_id, gender, city, team,
                     fee_paid, p['id']))
        except sqlite3.IntegrityError:
            return jsonify({'ok': False, 'error': f'Номер {number_int} занят'})
        cat = conn.execute('SELECT * FROM categories WHERE id = ?',
                           (category_id,)).fetchone() if category_id else None
        reason = _category_mismatch_reason(cat, gender, year_int) if cat else None
        return jsonify({'ok': True, 'mismatch': bool(reason), 'mismatch_reason': reason,
                        'number': number_int,
                        'birth_year': year_int, 'category_id': category_id})
    finally:
        conn.close()


def participants_auto_categories(cid):
    """Пересчитывает категории всех участников по полу и возрасту (как при смене года)."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp:
            return 'Не найдено', 404
        start_year = _competition_start_year()
        updated = total = 0
        with conn:
            _apply_age_range(conn, cid, start_year)
            for p in conn.execute(
                    'SELECT id, gender, birth_year, category_id FROM participants '
                    'WHERE competition_id = ?', (cid,)).fetchall():
                total += 1
                cat = _auto_category(conn, cid, p['gender'], p['birth_year'])
                if cat and cat != p['category_id']:
                    conn.execute('UPDATE participants SET category_id = ? WHERE id = ?',
                                 (cat, p['id']))
                    updated += 1
        _app_logger.info('Participants auto categories: comp=%s updated=%s of %s',
                         cid, updated, total)
        flash(f'Категории пересчитаны: обновлено {updated} из {total}', 'success')
        return redirect(url_for('participants_list', cid=cid))
    finally:
        conn.close()


def participant_add(cid):
    number, full_name, birth_year, category_id, gender = [request.form.get(x, '').strip() for x in ['number', 'full_name', 'birth_year', 'category_id', 'gender']]
    city = (request.form.get('city') or '').strip() or None
    team = (request.form.get('team') or '').strip() or None
    fee_paid = 1 if (request.form.get('fee_paid') or '').lower() in ('1', 'on', 'true', 'yes') else 0
    # C5: «Добавить и ещё одного» — после сохранения остаёмся в панели с фокусом на ФИО.
    stay_open = (request.form.get('add_mode') or '').strip() == 'more'
    back = (request.form.get('back') or '').strip()
    q_raw = (request.form.get('q') or '').strip()

    def go(stay):
        """Назад в список с сохранением фильтров, страницы и размера страницы."""
        from urllib.parse import quote
        url = url_for('participants_list', cid=cid)
        parts = [p for p in back.split('&')
                 if p and not p.startswith(('q=', 'add='))]
        if q_raw:
            parts.append('q=' + quote(q_raw))
        if stay:
            parts.append('add=1')
        return redirect(url + ('?' + '&'.join(parts) if parts else ''))

    def err(msg):
        flash(msg, 'error')
        return go(stay_open)

    if not full_name: return err('ФИО обязательно')
    if gender not in ('M', 'F'): return err('Выберите пол')

    cat_int = int(category_id) if category_id else None

    conn = get_db()
    try:
        if cat_int is not None and not conn.execute('SELECT id FROM categories WHERE id = ? AND competition_id = ?', (cat_int, cid)).fetchone(): return err('Категория не найдена')
        if cat_int is None:
            cat_int = _auto_category(conn, cid, gender, _parse_year(birth_year))

        try: number_int = int(number) if number else None
        except: return err('Номер должен быть числом')
        if number_int is not None and number_int < 1: return err('Номер должен быть больше нуля')

        # C6-минимум: предупреждаем о похожем участнике (ФИО+год), не сливая данные.
        year_int = _parse_year(birth_year)
        if year_int is None:
            dup_rows = conn.execute(
                'SELECT id, number, full_name, birth_year FROM participants '
                'WHERE competition_id = ? AND birth_year IS NULL', (cid,)).fetchall()
        else:
            dup_rows = conn.execute(
                'SELECT id, number, full_name, birth_year FROM participants '
                'WHERE competition_id = ? AND birth_year = ?', (cid, year_int)).fetchall()
        name_key = _norm_name(full_name)
        dup = next((p for p in dup_rows if _norm_name(p['full_name']) == name_key), None)
        if dup:
            label = f'№{dup["number"]}' if dup['number'] else f'ID {dup["id"]}'
            year_note = f', {dup["birth_year"]} г.р.' if dup['birth_year'] else ''
            flash(f'Похожий участник уже есть: {label} {dup["full_name"]}{year_note}. '
                  f'Проверьте список — возможно, это дубль. Чтобы добавить другого человека, '
                  f'уточните ФИО (например, отчество).', 'error')
            return go(True)

        try:
            with conn:
                cur = conn.execute(
                    'INSERT INTO participants (competition_id, number, full_name, birth_year, '
                    'category_id, gender, city, team, fee_paid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (cid, number_int, full_name, year_int, cat_int, gender,
                     city, team, fee_paid))
                pid_new = cur.lastrowid
            flash(f'Добавлен: {("№" + str(number_int)) if number_int else "ID " + str(pid_new)}'
                  + (' — можно вводить следующего' if stay_open else ''), 'success')
        except sqlite3.IntegrityError:
            flash(f'Номер {number_int} занят', 'error')
            return go(stay_open)
        return go(stay_open)
    finally: conn.close()


def participants_save_all(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        q = request.form.get('q', '').strip(); pids = {int(m.group(1)) for k in request.form if (m := re.match(r'^(?:number|full_name|birth_year|category_id|gender|city|team|fee_paid)_(\d+)$', k))}
        back = request.form.get('back', '')
        def redirect_back(): return _participants_redirect(cid, back, q)
        if not pids: flash('Нет данных', 'error'); return redirect_back()
        valid_cats = {r['id'] for r in conn.execute('SELECT id FROM categories WHERE competition_id = ?', (cid,)).fetchall()}
        updated, errors = 0, []
        with conn:
            for pid in sorted(pids):
                p = conn.execute('SELECT * FROM participants WHERE id = ? AND competition_id = ?', (pid, cid)).fetchone()
                if not p: continue
                number_str = (request.form.get(f'number_{pid}') or '').strip(); full_name = (request.form.get(f'full_name_{pid}') or '').strip()
                birth_year_str = (request.form.get(f'birth_year_{pid}') or '').strip(); category_id = request.form.get(f'category_id_{pid}', type=int)
                gender = (request.form.get(f'gender_{pid}') or '').strip()
                city = (request.form.get(f'city_{pid}') or '').strip() or None
                team = (request.form.get(f'team_{pid}') or '').strip() or None
                fee_paid = 1 if (request.form.get(f'fee_paid_{pid}') or '').lower() in ('1', 'on', 'true', 'yes') else 0

                try: number_int = int(number_str) if number_str else None
                except: errors.append(f'{_plabel(p)}: неверный номер'); continue
                year_int = _parse_year(birth_year_str)
                if birth_year_str and year_int is None:
                    errors.append(f'{_plabel(p)}: неверный год'); continue
                if (number_int == p['number'] and full_name == p['full_name'] and year_int == p['birth_year']
                        and category_id == p['category_id'] and gender == p['gender']
                        and city == p['city'] and team == p['team']
                        and fee_paid == (p['fee_paid'] or 0)): continue
                if number_int is not None and number_int < 1:
                    errors.append(f'{_plabel(p)}: номер должен быть больше нуля'); continue
                if not full_name: errors.append(f'{_plabel(p)}: ФИО обязательно'); continue
                if category_id is not None and category_id not in valid_cats: errors.append(f'{_plabel(p)}: категория не найдена'); continue
                if gender not in ('M', 'F'): errors.append(f'{_plabel(p)}: не выбран пол'); continue

                try:
                    conn.execute('UPDATE participants SET number = ?, full_name = ?, birth_year = ?, '
                                 'category_id = ?, gender = ?, city = ?, team = ?, fee_paid = ? WHERE id = ?',
                                 (number_int, full_name, year_int, category_id, gender, city, team,
                                  fee_paid, pid))
                    updated += 1
                except sqlite3.IntegrityError:
                    errors.append(f'{_plabel(p)}: номер {number_int} занят')
        if updated: flash(f'Сохранено: {updated}', 'success')
        if errors:
            for e in errors[:8]: flash(e, 'error')
            if len(errors) > 8: flash(f'… и ещё {len(errors) - 8} ошибок', 'error')
        if not updated and not errors: flash('Изменений нет', 'success')
        return redirect_back()
    finally: conn.close()


def participant_delete(pid):
    conn = get_db()
    try:
        p = conn.execute('SELECT competition_id FROM participants WHERE id = ?', (pid,)).fetchone()
        if p:
            cid = p['competition_id']
            with conn:
                conn.execute('DELETE FROM laps WHERE race_id IN (SELECT id FROM races WHERE participant_id = ?)', (pid,))
                conn.execute('DELETE FROM races WHERE participant_id = ?', (pid,))
                conn.execute('DELETE FROM heat_participants WHERE participant_id = ?', (pid,))
                conn.execute('DELETE FROM participants WHERE id = ?', (pid,))
            flash('Удалён', 'success'); return redirect(url_for('participants_list', cid=cid))
        return redirect(url_for('competitions_list'))
    finally: conn.close()


def participants_template(cid):
    wb = Workbook(); ws = wb.active; ws.title = 'Участники'
    ws.append(['ФИО', 'Год рождения', 'Категория', 'Пол', 'Город', 'Команда'])
    ws.append(['Иванов Иван Иванович', 1990, 'Мужчины 18+', 'М', 'Белгород', 'СШ 4'])
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return send_file(buf, as_attachment=True, download_name='participants_template.xlsx', mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def participants_import(cid):
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        categories = conn.execute('SELECT * FROM categories WHERE competition_id = ? ORDER BY COALESCE(sort_order, id), name', (cid,)).fetchall()
        categories_by_name = {c['name'].strip().lower(): c for c in categories}
        if request.method == 'GET':
            # C7: на странице импорта видно, что можно отменить последний импорт.
            last_batch = (get_cached_setting('last_import_batch', '') or '').strip()
            last_count = 0
            if last_batch:
                last_count = conn.execute(
                    'SELECT COUNT(*) FROM participants WHERE competition_id = ? AND reg_source = ?',
                    (cid, last_batch)).fetchone()[0]
            return render_template('participants_import.html', competition=comp,
                                   categories=categories, parsed=None, step='upload',
                                   last_import={'batch': last_batch, 'count': last_count})
        f = request.files.get('file')
        if not f or not f.filename:
            flash('Выберите файл', 'error'); return redirect(url_for('participants_import', cid=cid))
        try:
            wb = load_workbook(f, data_only=True, read_only=True); ws = wb.active; rows = list(ws.iter_rows(values_only=True))
        except Exception as e:
            flash(f'Не удалось прочитать файл: {e}', 'error'); return redirect(url_for('participants_import', cid=cid))
        if not rows: flash('Файл пуст', 'error'); return redirect(url_for('participants_import', cid=cid))
        header = [_norm_header(h) for h in rows[0]]
        col_fio = _find_header_col(header, HEADER_ALIASES['fio'])
        col_year = _find_header_col(header, HEADER_ALIASES['year'])
        col_cat = _find_header_col(header, HEADER_ALIASES['category'])
        col_gender = _find_header_col(header, HEADER_ALIASES['gender'])
        col_city = _find_header_col(header, HEADER_ALIASES['city'])
        col_team = _find_header_col(header, HEADER_ALIASES['team'])
        col_number = _find_number_col(header)
        if col_fio is None or col_gender is None:
            flash('В файле нет обязательных колонок (ФИО, Пол)', 'error'); return redirect(url_for('participants_import', cid=cid))
        existing_keys = {(_norm_name(ep['full_name']), ep['birth_year']) for ep in conn.execute('SELECT full_name, birth_year FROM participants WHERE competition_id = ?', (cid,)).fetchall()}
        parsed, seen_in_file = [], {}
        for i, row in enumerate(rows[1:], start=2):
            if row is None: continue
            def cell(idx): return row[idx] if idx is not None and idx < len(row) else None
            fio = cell(col_fio)
            if fio is None or str(fio).strip() == '': continue
            fio = str(fio).strip()
            year = _parse_year(cell(col_year))
            cat_name = _cell_text(cell(col_cat))
            cat = categories_by_name.get(cat_name.lower()) if cat_name else None
            gender = _normalize_gender(cell(col_gender))
            city = _cell_text(cell(col_city)) or None
            team = _cell_text(cell(col_team)) or None
            # номер не обязателен: если в файле его нет — выдадим на старте
            row_number = None
            raw_number = cell(col_number) if col_number is not None else None
            if raw_number not in (None, ''):
                try:
                    row_number = int(float(str(raw_number).strip().replace(',', '.')))
                except (TypeError, ValueError):
                    row_number = None
                if row_number is not None and (row_number < 1 or row_number > 99999):
                    # заведомо не номер старта (например, телефон из формы)
                    row_number = None

            key = (_norm_name(fio), year)
            dup_kind, dup_msg = None, ''
            if key in existing_keys: dup_kind, dup_msg = 'existing', 'Уже есть в стартовом листе'
            elif key in seen_in_file: dup_kind, dup_msg = 'in_file', f'Дубликат строки {seen_in_file[key]}'
            else: seen_in_file[key] = i

            parsed.append({'row': i, 'number': row_number, 'fio': fio, 'year': year, 'category_name': cat_name, 'category_id': cat['id'] if cat else None, 'gender': gender, 'city': city, 'team': team, 'dup_kind': dup_kind, 'dup_msg': dup_msg})
        if not parsed: flash('В файле нет строк с данными', 'error'); return redirect(url_for('participants_import', cid=cid))
        missing_cats = {p['category_name'] for p in parsed if p['category_name'] and not p['category_id']}
        return render_template('participants_import.html', competition=comp, categories=categories, parsed=parsed, step='preview', missing_categories=sorted(list(missing_cats)))
    finally: conn.close()


def participants_import_confirm(cid):
    """Записывает предпросмотр импорта и показывает полный отчёт об ошибках."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT * FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        indices = {int(m.group(1)) for k in request.form if (m := re.match(r'row_(\d+)_fio$', k))}
        existing_keys = {(_norm_name(ep['full_name']), ep['birth_year']) for ep in conn.execute('SELECT full_name, birth_year FROM participants WHERE competition_id = ?', (cid,)).fetchall()}

        create_missing = request.form.get('create_missing_categories') == '1'
        newly_created_cats = {}
        created, skipped, excluded, dup_skipped = 0, 0, 0, 0
        errors, report_rows = [], []
        batch = datetime.now().strftime('imp-%Y%m%d-%H%M%S-%f')

        def note(row_no, fio, status, message=''):
            report_rows.append({'row': row_no, 'fio': fio or '', 'status': status,
                                'message': message})

        with conn:
            for i in sorted(indices):
                prefix = f'row_{i}_'
                fio = (request.form.get(prefix + 'fio') or '').strip()
                row_no = (request.form.get(prefix + 'rowno') or '').strip() or str(i + 1)
                # C7: чекбокс «не импортировать строку» — серверный пропуск.
                if (request.form.get(prefix + 'skip') or '').lower() in ('1', 'on', 'true', 'yes'):
                    excluded += 1
                    note(row_no, fio, 'исключена', 'отмечено «не импортировать строку»')
                    continue
                number_str = (request.form.get(prefix + 'number') or '').strip()
                year_str = (request.form.get(prefix + 'year') or '').strip()
                category_id = request.form.get(prefix + 'category_id', type=int)
                gender = (request.form.get(prefix + 'gender') or '').strip()
                city = (request.form.get(prefix + 'city') or '').strip() or None
                team = (request.form.get(prefix + 'team') or '').strip() or None
                cat_name_form = (request.form.get(prefix + 'category_name') or '').strip()

                if not fio:
                    skipped += 1
                    note(row_no, fio, 'пропуск', 'пустое ФИО')
                    continue
                number_int = None
                if number_str:
                    try:
                        number_int = int(float(number_str.replace(',', '.')))
                    except (TypeError, ValueError):
                        errors.append(f'Стр. {row_no}: неверный номер')
                        skipped += 1
                        note(row_no, fio, 'ошибка', 'неверный номер')
                        continue
                    if number_int < 1:
                        errors.append(f'Стр. {row_no}: номер должен быть больше нуля')
                        skipped += 1
                        note(row_no, fio, 'ошибка', 'номер должен быть больше нуля')
                        continue
                if gender not in ('M', 'F'):
                    errors.append(f'Стр. {row_no}: не выбран пол')
                    skipped += 1
                    note(row_no, fio, 'ошибка', 'не выбран пол')
                    continue
                # группа не обязательна: без названия категории участник импортируется «без группы»
                if not category_id and cat_name_form:
                    if create_missing:
                        cat_key = cat_name_form.lower()
                        if cat_key in newly_created_cats:
                            category_id = newly_created_cats[cat_key]
                        else:
                            c_db = conn.execute('SELECT id FROM categories WHERE competition_id = ? AND lower(name) = ?', (cid, cat_key)).fetchone()
                            if c_db:
                                category_id = c_db['id']
                            else:
                                try:
                                    lap = _pick_lap(conn, cid, None)
                                    lap_length, hd, ms, ts = _lap_values(lap)
                                    category_id = conn.execute(
                                        'INSERT INTO categories (competition_id, name, laps_total, '
                                        'lap_type_id, lap_length, hd, ms, ts) '
                                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                                        (cid, cat_name_form, 1, lap['id'] if lap else None,
                                         lap_length, hd, ms, ts)).lastrowid
                                    conn.execute('UPDATE categories SET sort_order = id WHERE id = ?', (category_id,))
                                except sqlite3.IntegrityError:
                                    c_db = conn.execute('SELECT id FROM categories WHERE competition_id = ? AND name = ?', (cid, cat_name_form)).fetchone()
                                    if c_db:
                                        category_id = c_db['id']
                                    else:
                                        errors.append(f'Стр. {row_no}: ошибка создания категории')
                                        skipped += 1
                                        note(row_no, fio, 'ошибка', 'ошибка создания категории')
                                        continue
                            newly_created_cats[cat_key] = category_id
                    else:
                        errors.append(f'Стр. {row_no}: категория «{cat_name_form}» не найдена')
                        skipped += 1
                        note(row_no, fio, 'ошибка', f'категория «{cat_name_form}» не найдена')
                        continue
                year_val = _parse_year(year_str)
                if year_str and year_val is None:
                    errors.append(f'Стр. {row_no}: неверный год')
                    skipped += 1
                    note(row_no, fio, 'ошибка', 'неверный год')
                    continue

                # категория из файла в приоритете; иначе подбираем по условиям (пол + год)
                if category_id is None:
                    category_id = _auto_category(conn, cid, gender, year_val)

                key = (_norm_name(fio), year_val)
                if key in existing_keys:
                    dup_skipped += 1
                    note(row_no, fio, 'дубль', 'уже есть в стартовом листе')
                    continue

                try:
                    cur = conn.execute(
                        'INSERT INTO participants (competition_id, number, full_name, birth_year, '
                        'category_id, gender, city, team, reg_source) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (cid, number_int, fio, year_val, category_id, gender, city, team, batch))
                    existing_keys.add(key)
                    created += 1
                    note(row_no, fio, 'импортирована', f'ID {cur.lastrowid}')
                except sqlite3.IntegrityError:
                    errors.append(f'Стр. {row_no}: номер {number_int} занят')
                    skipped += 1
                    note(row_no, fio, 'ошибка', f'номер {number_int} занят')

            if created:
                # метка партии: по ней откатывается именно этот импорт
                set_cached_setting(conn, 'last_import_batch', batch)

        if created: flash(f'Импортировано: {created}', 'success')
        if dup_skipped: flash(f'Пропущено дубликатов ФИО: {dup_skipped}', 'error')
        if excluded: flash(f'Исключено строк: {excluded}', 'success')
        if skipped: flash(f'Пропущено строк: {skipped}', 'error')
        if errors: flash(f'Ошибок импорта: {len(errors)} — полный список в отчёте', 'error')
        return render_template(
            'participants_import.html', competition=comp, categories=[], parsed=None,
            step='report',
            report={'batch': batch, 'created': created, 'skipped': skipped,
                    'excluded': excluded, 'dup_skipped': dup_skipped,
                    'errors': errors,
                    'rows': report_rows})
    finally: conn.close()


def participants_import_undo(cid):
    """Откатывает последний импорт: удаляет только им добавленных участников."""
    conn = get_db()
    try:
        comp = conn.execute('SELECT id FROM competitions WHERE id = ?', (cid,)).fetchone()
        if not comp: return 'Не найдено', 404
        batch = (get_cached_setting('last_import_batch', '') or '').strip()
        if not batch:
            flash('Нет импорта, который можно отменить', 'error')
            return redirect(url_for('participants_import', cid=cid))
        rows = conn.execute(
            'SELECT id FROM participants WHERE competition_id = ? AND reg_source = ?',
            (cid, batch)).fetchall()
        with conn:
            for r in rows:
                # явные удаления: не зависим от PRAGMA foreign_keys у соединения
                conn.execute('DELETE FROM race_splits WHERE race_id IN '
                             '(SELECT id FROM races WHERE participant_id = ?)', (r['id'],))
                conn.execute('DELETE FROM laps WHERE race_id IN '
                             '(SELECT id FROM races WHERE participant_id = ?)', (r['id'],))
                conn.execute('DELETE FROM races WHERE participant_id = ?', (r['id'],))
                conn.execute('DELETE FROM heat_participants WHERE participant_id = ?', (r['id'],))
                conn.execute('DELETE FROM participants WHERE id = ?', (r['id'],))
            set_cached_setting(conn, 'last_import_batch', '')
        if rows:
            flash(f'Импорт отменён: удалено участников {len(rows)}', 'success')
        else:
            flash('В последнем импорте не осталось участников — метка импорта снята', 'success')
        return redirect(url_for('participants_import', cid=cid))
    finally: conn.close()


RULES = [
    ('/competitions', 'competitions_list', competitions_list, ['GET']),
    ('/competition/format', 'competition_format_save', competition_format_save, ['POST']),
    ('/competition/triathlon', 'competition_triathlon_save', competition_triathlon_save, ['POST']),
    ('/competition/board', 'competition_board_save', competition_board_save, ['POST']),
    ('/competition/start-order', 'competition_start_order_save', competition_start_order_save, ['POST']),
    ('/competition/rating', 'competition_rating_save', competition_rating_save, ['POST']),
    ('/competition/rating/refresh', 'competition_rating_refresh', competition_rating_refresh, ['POST']),
    ('/competition/start-date', 'competition_start_date_save', competition_start_date_save, ['POST']),
    ('/competitions/<int:cid>/edit', 'competition_edit', competition_edit, ['POST']),
    ('/competitions/<int:cid>/links', 'competition_links', competition_links, ['GET']),
    ('/competitions/<int:cid>/categories', 'categories_list', categories_list, ['GET', 'POST']),
    ('/competitions/<int:cid>/categories/template.xlsx', 'categories_template', categories_template, ['GET']),
    ('/competitions/<int:cid>/categories/export.xlsx', 'categories_export', categories_export, ['GET']),
    ('/competitions/<int:cid>/categories/import', 'categories_import', categories_import, ['POST']),
    ('/competitions/<int:cid>/categories/import/confirm', 'categories_import_confirm', categories_import_confirm, ['POST']),
    ('/competitions/<int:cid>/categories/save_all', 'categories_save_all', categories_save_all, ['POST']),
    ('/competitions/<int:cid>/categories/merge', 'categories_merge', categories_merge, ['POST']),
    ('/competitions/<int:cid>/categories/reorder', 'categories_reorder', categories_reorder, ['POST']),
    ('/competitions/<int:cid>/categories/row', 'categories_row_save', categories_row_save, ['POST']),
    ('/categories/<int:catid>/delete', 'category_delete', category_delete, ['POST']),
    ('/competitions/<int:cid>', 'participants_list', participants_list, ['GET']),
    ('/competitions/<int:cid>/numbers', 'numbers_page', numbers_page, ['GET', 'POST']),
    ('/competitions/<int:cid>/numbers/issue', 'numbers_issue', numbers_issue, ['POST']),
    ('/competitions/<int:cid>/numbers/search', 'numbers_search', numbers_search, ['GET']),
    ('/competitions/<int:cid>/numbers/bulk', 'numbers_bulk', numbers_bulk, ['POST']),
    ('/competitions/<int:cid>/participants/bulk', 'participants_bulk', participants_bulk, ['POST']),
    ('/competitions/<int:cid>/participants/auto-categories', 'participants_auto_categories',
     participants_auto_categories, ['POST']),
    ('/competitions/<int:cid>/participants/row', 'participant_row_save',
     participant_row_save, ['POST']),
    ('/competitions/<int:cid>/participants/add', 'participant_add', participant_add, ['POST']),
    ('/competitions/<int:cid>/participants/save_all', 'participants_save_all', participants_save_all, ['POST']),
    ('/participants/<int:pid>/delete', 'participant_delete', participant_delete, ['POST']),
    ('/competitions/<int:cid>/participants/template.xlsx', 'participants_template', participants_template, ['GET']),
    ('/competitions/<int:cid>/participants/import', 'participants_import', participants_import, ['GET', 'POST']),
    ('/competitions/<int:cid>/participants/export.xlsx', 'participants_export', participants_export, ['GET']),
    ('/competitions/<int:cid>/participants/import/confirm', 'participants_import_confirm', participants_import_confirm, ['POST']),
    ('/competitions/<int:cid>/participants/import/undo', 'participants_import_undo', participants_import_undo, ['POST']),
]
