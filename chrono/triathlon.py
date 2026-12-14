# -*- coding: utf-8 -*-
"""Триатлон: этапы внутри старта, круги категорий по этапам и совместимость.

Все функции здесь аддитивны к обычным (single) стартам. Для kind='single'
эффективные круги — прежние categories.laps_total.
"""
import re
import sqlite3

# Виды этапов (Q1=А: справочник + «другое» со своим названием).
SPORTS = ('run', 'ski', 'rollers', 'swim', 'bike', 'other')

SPORT_LABELS = {
    'run': 'Бег',
    'ski': 'Лыжи',
    'rollers': 'Ролики',
    'swim': 'Плавание',
    'bike': 'Велосипед',
    'other': 'Другое',
}

# Q10=В: формат старта этапов 2–N задаётся на этап.
START_MODES = ('individual', 'mass')
START_MODE_LABELS = {'individual': 'Индивидуально', 'mass': 'Массовый'}

# Q6=А/Q7=А: транзит либо фиксируется, либо пропускается и не входит в итог.
TRANSIT_MODES = ('record', 'skip')

MIN_STAGES = 2
MAX_STAGES = 5

_INT_RE = re.compile(r'^[+-]?\d+$')


def normalize_lap_sports(value):
    """Строка/список видов круга → 'run,bike' ('' = любые виды).

    Неизвестные виды отбрасываются, дубли и пробелы убираются.
    """
    if value is None:
        return ''
    if isinstance(value, str):
        parts = value.split(',')
    elif isinstance(value, (list, tuple, set)):
        parts = list(value)
    else:
        parts = str(value).split(',')
    seen = []
    for part in parts:
        sport = str(part or '').strip()
        if sport in SPORTS and sport not in seen:
            seen.append(sport)
    return ','.join(seen)


def lap_sports(lap):
    """Список видов, допустимых для круга (пустой = любые)."""
    if lap is None:
        return []
    try:
        raw = lap['sports']
    except (KeyError, IndexError, TypeError):
        raw = ''
    return [s for s in normalize_lap_sports(raw).split(',') if s]


def lap_allows_sport(lap, sport):
    """Допустим ли вид для круга: пустой список видов = любой."""
    sport = (sport or '').strip()
    if sport not in SPORTS:
        return False
    allowed = lap_sports(lap)
    return not allowed or sport in allowed


class TriathlonError(ValueError):
    """Ошибка валидации этапов/матрицы кругов."""


def stage_sport_label(sport, label=None):
    """Человекочитаемое название вида этапа."""
    sport = (sport or '').strip()
    if sport == 'other' and (label or '').strip():
        return label.strip()
    return SPORT_LABELS.get(sport, sport or '')


def _to_int(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError('not an integer')
    text = str(value).strip()
    if not _INT_RE.match(text):
        raise ValueError('not an integer')
    return int(text)


def _is_blank(value):
    return value is None or str(value).strip() == ''


def _row_get(row, key, default=None):
    try:
        if hasattr(row, 'keys'):
            return row[key]
        if isinstance(row, dict):
            return row.get(key, default)
    except (KeyError, IndexError, TypeError):
        return default
    return default


def stages_of_heat(conn, heat_id):
    """Этапы старта по порядку."""
    return conn.execute(
        'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord, id',
        (heat_id,)).fetchall()


def heat_kind(conn, heat_id):
    """Тип старта; старая БД без колонки трактуется как single."""
    try:
        row = conn.execute('SELECT kind FROM heats WHERE id = ?', (heat_id,)).fetchone()
    except sqlite3.OperationalError:
        return 'single'
    if not row:
        return 'single'
    return (row['kind'] or 'single').strip() or 'single'


def comp_kind(conn, comp_id):
    """Вид соревнования: single|triathlon."""
    try:
        row = conn.execute('SELECT kind FROM competitions WHERE id = ?', (comp_id,)).fetchone()
    except sqlite3.OperationalError:
        return 'single'
    if not row:
        return 'single'
    return (row['kind'] or 'single').strip() or 'single'


def stages_of_comp(conn, comp_id):
    """Этапы-шаблон соревнования по порядку.

    Длина и название источника — круг (LEFT JOIN lap_types); для legacy-строк
    без круга остаются значения колонок comp_stages.
    """
    try:
        return conn.execute(
            'SELECT cs.*, lt.name AS lap_name, lt.length_km AS lap_length, '
            '       lt.sports AS lap_sports '
            'FROM comp_stages cs '
            'LEFT JOIN lap_types lt ON lt.id = cs.lap_type_id '
            'WHERE cs.competition_id = ? ORDER BY cs.ord, cs.id',
            (comp_id,)).fetchall()
    except sqlite3.OperationalError:
        return []


def comp_matrix_by_ord(conn, comp_id):
    """Матрица кругов шаблона: {ord: {category_id: laps}}."""
    rows = conn.execute(
        'SELECT csl.category_id, csl.laps, cs.ord '
        'FROM comp_category_stage_laps csl '
        'JOIN comp_stages cs ON cs.id = csl.comp_stage_id '
        'WHERE cs.competition_id = ?', (comp_id,)).fetchall()
    result = {}
    for r in rows:
        result.setdefault(int(r['ord']), {})[int(r['category_id'])] = int(r['laps'])
    return result


def category_laps_total(conn, category_id):
    """Прежние круги категории (fallback для single)."""
    if category_id is None:
        return 1
    row = conn.execute(
        'SELECT laps_total FROM categories WHERE id = ?', (category_id,)).fetchone()
    if not row or not row['laps_total']:
        return 1
    return int(row['laps_total'])


def effective_stage_laps(conn, category_id, stage):
    """Круги категории на этапе: category_stage_laps → laps_default.

    stage — строка/словарь этапа либо его id.
    """
    if stage is None:
        return 1
    if isinstance(stage, int):
        stage = conn.execute(
            'SELECT id, laps_default FROM heat_stages WHERE id = ?', (stage,)).fetchone()
        if not stage:
            return 1
    stage_id = _row_get(stage, 'id')
    if category_id is not None and stage_id is not None:
        row = conn.execute(
            'SELECT laps FROM category_stage_laps '
            'WHERE category_id = ? AND heat_stage_id = ?',
            (int(category_id), int(stage_id))).fetchone()
        if row and row['laps'] is not None:
            return int(row['laps'])
    default = _row_get(stage, 'laps_default', 1)
    try:
        return int(default) if default else 1
    except (TypeError, ValueError):
        return 1


def total_effective_laps(conn, heat_id, category_id):
    """Сумма эффективных кругов категории по всем этапам старта."""
    stages = stages_of_heat(conn, heat_id)
    if not stages:
        return category_laps_total(conn, category_id)
    return sum(effective_stage_laps(conn, category_id, s) for s in stages)


def race_laps_total(conn, heat_id, category_id):
    """laps_total заезда: для триатлона Σ этапов, для single — как раньше."""
    if heat_kind(conn, heat_id) == 'triathlon':
        stages = stages_of_heat(conn, heat_id)
        if stages:
            return sum(effective_stage_laps(conn, category_id, s) for s in stages)
    return category_laps_total(conn, category_id)


def validate_stages(stages):
    """Список ошибок по этапам (пустой — всё корректно)."""
    errors = []
    if not isinstance(stages, list):
        return ['Этапы должны быть списком']
    count = len(stages)
    if count < MIN_STAGES or count > MAX_STAGES:
        errors.append('Нужно от %d до %d этапов' % (MIN_STAGES, MAX_STAGES))
    ords = []
    for idx, stage in enumerate(stages, start=1):
        if not isinstance(stage, dict):
            errors.append('Этап %d: неверный формат' % idx)
            continue
        try:
            ord_ = _to_int(stage.get('ord'))
        except (TypeError, ValueError):
            errors.append('Этап %d: неверный порядковый номер' % idx)
        else:
            ords.append(ord_)
        sport = str(stage.get('sport') or '').strip()
        if sport not in SPORTS:
            errors.append('Этап %d: неизвестный вид спорта' % idx)
        if sport == 'other' and not str(stage.get('label') or '').strip():
            errors.append('Этап %d: укажите название для вида «Другое»' % idx)
        laps = stage.get('laps_default', 1)
        try:
            laps_int = _to_int(laps)
        except (TypeError, ValueError):
            errors.append('Этап %d: кругов по умолчанию — целое число' % idx)
        else:
            if laps_int < 1:
                errors.append('Этап %d: кругов по умолчанию должно быть не меньше 1' % idx)
        start_mode = str(stage.get('start_mode') or 'individual').strip()
        if start_mode not in START_MODES:
            errors.append('Этап %d: неверный формат старта' % idx)
        elif start_mode == 'mass':
            try:
                stage_ord = _to_int(stage.get('ord'))
            except (TypeError, ValueError):
                stage_ord = None
            if stage_ord is not None and stage_ord >= 2:
                errors.append('Этап %d: этапы 2+ всегда индивидуальные' % idx)
        lap_type_id = stage.get('lap_type_id')
        if not _is_blank(lap_type_id):
            try:
                _to_int(lap_type_id)
            except (TypeError, ValueError):
                errors.append('Этап %d: неверный круг (lap_type_id)' % idx)
    if ords and sorted(ords) != list(range(1, count + 1)):
        errors.append('Порядок этапов должен быть последовательным: 1…%d' % count)
    return errors


def normalize_stages(stages):
    """Проверяет и приводит этапы к виду для записи в БД."""
    errors = validate_stages(stages)
    if errors:
        raise TriathlonError('; '.join(errors))
    result = []
    for stage in stages:
        sport = str(stage.get('sport')).strip()
        raw_label = stage.get('label')
        label = None if _is_blank(raw_label) else str(raw_label).strip()
        if sport == 'other' and not label:
            label = str(stage.get('label')).strip()
        length_km = stage.get('length_km')
        length_km = None if _is_blank(length_km) else str(length_km).strip()
        lap_type_id = stage.get('lap_type_id')
        lap_type_id = None if _is_blank(lap_type_id) else _to_int(lap_type_id)
        start_mode = str(stage.get('start_mode') or 'individual').strip()
        transit_after = stage.get('transit_after', 1)
        if isinstance(transit_after, str):
            transit_after = 1 if transit_after.strip().lower() in ('1', 'true', 'on', 'yes', 'да') else 0
        else:
            transit_after = 1 if transit_after else 0
        result.append({
            'ord': _to_int(stage.get('ord')),
            'sport': sport,
            'label': label,
            'length_km': length_km,
            'laps_default': _to_int(stage.get('laps_default', 1)),
            'lap_type_id': lap_type_id,
            'transit_after': transit_after,
            'start_mode': start_mode,
        })
    result.sort(key=lambda s: s['ord'])
    return result


def normalize_matrix(matrix):
    """Матрица кругов {ord этапа: {category_id: laps}} → int-ключи."""
    if matrix is None or matrix == '':
        return {}
    if not isinstance(matrix, dict):
        raise TriathlonError('Неверный формат матрицы кругов')
    result = {}
    for ord_key, row in matrix.items():
        try:
            ord_ = _to_int(ord_key)
        except (TypeError, ValueError):
            raise TriathlonError('Матрица кругов: неверный номер этапа')
        if not isinstance(row, dict):
            raise TriathlonError('Матрица кругов: неверный формат строки этапа')
        for cat_key, value in row.items():
            if _is_blank(value):
                continue
            try:
                cat_id = _to_int(cat_key)
            except (TypeError, ValueError):
                raise TriathlonError('Матрица кругов: неверная категория')
            try:
                laps = _to_int(value)
            except (TypeError, ValueError):
                raise TriathlonError('Матрица кругов: круги должны быть целым числом')
            if laps < 1:
                raise TriathlonError('Матрица кругов: кругов должно быть не меньше 1')
            result.setdefault(ord_, {})[cat_id] = laps
    return result


def save_heat_stages(conn, heat_id, stages, matrix=None):
    """Записывает этапы нового старта и матрицу кругов категорий.

    Возвращает {ord: heat_stage_id}. Коммит делает вызывающий код.
    """
    normalized = normalize_stages(stages)
    if conn.execute('SELECT 1 FROM heat_stages WHERE heat_id = ? LIMIT 1',
                    (heat_id,)).fetchone():
        raise TriathlonError('У старта уже заданы этапы')
    matrix = normalize_matrix(matrix or {})
    allowed_cats = {r['category_id'] for r in conn.execute(
        'SELECT category_id FROM heat_categories WHERE heat_id = ?', (heat_id,)).fetchall()}
    mapping = {}
    for stage in normalized:
        cur = conn.execute(
            'INSERT INTO heat_stages (heat_id, ord, sport, label, length_km, laps_default, '
            'lap_type_id, transit_after, start_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (heat_id, stage['ord'], stage['sport'], stage['label'], stage['length_km'],
             stage['laps_default'], stage['lap_type_id'], stage['transit_after'],
             stage['start_mode']))
        mapping[stage['ord']] = cur.lastrowid
    for ord_, row in matrix.items():
        if ord_ not in mapping:
            raise TriathlonError('Матрица кругов: нет этапа %d' % ord_)
        for cat_id, laps in row.items():
            if cat_id not in allowed_cats:
                continue
            conn.execute(
                'INSERT OR REPLACE INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, ?)', (cat_id, mapping[ord_], laps))
    return mapping


def _normalize_comp_stages(conn, comp_id, stages):
    """Проверяет этапы шаблона с учётом кругов соревнования.

    Круг обязателен и должен принадлежать соревнованию; вид должен входить в
    sports круга (пустой список = любой). Длина и название этапа берутся из круга.
    """
    if not isinstance(stages, list):
        raise TriathlonError('Этапы должны быть списком')
    enriched = []
    for idx, stage in enumerate(stages, start=1):
        if not isinstance(stage, dict):
            raise TriathlonError('Этап %d: неверный формат' % idx)
        lap_type_id = stage.get('lap_type_id')
        if _is_blank(lap_type_id):
            raise TriathlonError('Этап %d: выберите круг' % idx)
        try:
            lap_type_id = _to_int(lap_type_id)
        except (TypeError, ValueError):
            raise TriathlonError('Этап %d: неверный круг' % idx)
        lap = conn.execute(
            'SELECT * FROM lap_types WHERE id = ? AND competition_id = ?',
            (lap_type_id, comp_id)).fetchone()
        if not lap:
            raise TriathlonError('Этап %d: круг не найден' % idx)
        sport = str(stage.get('sport') or '').strip()
        if sport in SPORTS and not lap_allows_sport(lap, sport):
            raise TriathlonError(
                'Этап %d: вид «%s» не предусмотрен кругом «%s»'
                % (idx, SPORT_LABELS.get(sport, sport), lap['name']))
        item = dict(stage)
        item['lap_type_id'] = lap_type_id
        # Источник длины и названия — круг (колонки comp_stages остаются для
        # совместимости и заполняются снимком круга).
        item['label'] = lap['name']
        item['length_km'] = lap['length_km']
        enriched.append(item)
    return normalize_stages(enriched)


def save_comp_stages(conn, comp_id, stages, matrix=None):
    """Записывает шаблон этапов соревнования и матрицу кругов (замена целиком).

    Возвращает {ord: comp_stage_id}. Коммит делает вызывающий код.
    """
    normalized = _normalize_comp_stages(conn, comp_id, stages)
    matrix = normalize_matrix(matrix or {})
    ords = {s['ord'] for s in normalized}
    bad_ords = [o for o in matrix if o not in ords]
    if bad_ords:
        raise TriathlonError('Матрица кругов: нет этапа %d' % bad_ords[0])
    allowed_cats = {r['id'] for r in conn.execute(
        'SELECT id FROM categories WHERE competition_id = ?', (comp_id,)).fetchall()}
    for row in matrix.values():
        for cat_id in row:
            if cat_id not in allowed_cats:
                raise TriathlonError('Матрица кругов: категория не из соревнования')
    conn.execute('DELETE FROM comp_stages WHERE competition_id = ?', (comp_id,))
    mapping = {}
    for stage in normalized:
        cur = conn.execute(
            'INSERT INTO comp_stages (competition_id, ord, sport, label, length_km, '
            'laps_default, lap_type_id, transit_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (comp_id, stage['ord'], stage['sport'], stage['label'], stage['length_km'],
             stage['laps_default'], stage['lap_type_id'], stage['transit_after']))
        mapping[stage['ord']] = cur.lastrowid
    for ord_, row in matrix.items():
        for cat_id, laps in row.items():
            conn.execute(
                'INSERT OR REPLACE INTO comp_category_stage_laps '
                '(category_id, comp_stage_id, laps) VALUES (?, ?, ?)',
                (cat_id, mapping[ord_], laps))
    return mapping


def copy_comp_stages_to_heat(conn, comp_id, heat_id, heat_format='mass'):
    """Копирует шаблон соревнования в новый старт.

    start_mode: этап 1 — mass при формате mass, иначе individual;
    этапы 2+ — ВСЕГДА individual. Коммит делает вызывающий код.
    Возвращает {ord: heat_stage_id}.
    """
    stages = stages_of_comp(conn, comp_id)
    if not stages:
        return {}
    if conn.execute('SELECT 1 FROM heat_stages WHERE heat_id = ? LIMIT 1',
                    (heat_id,)).fetchone():
        raise TriathlonError('У старта уже заданы этапы')
    allowed_cats = {r['category_id'] for r in conn.execute(
        'SELECT category_id FROM heat_categories WHERE heat_id = ?', (heat_id,)).fetchall()}
    mapping = {}
    for s in stages:
        mode = 'mass' if (int(s['ord']) == 1 and heat_format == 'mass') else 'individual'
        lap_type_id = _row_get(s, 'lap_type_id')
        lap_name = _row_get(s, 'lap_name')
        label = lap_name or s['label']
        length_km = s['length_km']
        if lap_type_id:
            lap_length = _row_get(s, 'lap_length')
            if lap_length is not None:
                length_km = lap_length
        cur = conn.execute(
            'INSERT INTO heat_stages (heat_id, ord, sport, label, length_km, laps_default, '
            'lap_type_id, transit_after, start_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (heat_id, s['ord'], s['sport'], label, length_km, s['laps_default'],
             lap_type_id, s['transit_after'], mode))
        mapping[int(s['ord'])] = cur.lastrowid
    if mapping:
        ids = [r['id'] for r in stages]
        placeholders = ','.join('?' * len(ids))
        rows = conn.execute(
            'SELECT category_id, comp_stage_id, laps FROM comp_category_stage_laps '
            'WHERE comp_stage_id IN (%s)' % placeholders, tuple(ids)).fetchall()
        ord_by_comp_stage = {r['id']: int(r['ord']) for r in stages}
        for r in rows:
            if r['category_id'] not in allowed_cats:
                continue
            hs_id = mapping.get(ord_by_comp_stage.get(r['comp_stage_id']))
            if not hs_id:
                continue
            conn.execute(
                'INSERT OR REPLACE INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, ?)', (r['category_id'], hs_id, r['laps']))
    return mapping


def backfill_competition_template(conn):
    """Миграция: у соревнования с триатлон-стартами появляется шаблон и настройки.

    Копирует этапы/матрицу из первого триатлонного старта, если у
    соревнования ещё нет шаблона. heat_stages/race_stages не меняются.
    Возвращает True, если что-то изменено.
    """
    try:
        comp = conn.execute('SELECT * FROM competitions ORDER BY id LIMIT 1').fetchone()
    except sqlite3.OperationalError:
        return False
    if not comp:
        return False
    try:
        if (comp['kind'] or 'single') != 'single':
            return False
        if conn.execute('SELECT 1 FROM comp_stages WHERE competition_id = ? LIMIT 1',
                        (comp['id'],)).fetchone():
            return False
        heat = conn.execute(
            "SELECT * FROM heats WHERE competition_id = ? AND kind = 'triathlon' "
            'ORDER BY heat_number, id LIMIT 1', (comp['id'],)).fetchone()
    except sqlite3.OperationalError:
        return False
    if not heat:
        return False
    stage_rows = conn.execute(
        'SELECT * FROM heat_stages WHERE heat_id = ? ORDER BY ord, id',
        (heat['id'],)).fetchall()
    id_map = {}
    if stage_rows:
        for s in stage_rows:
            cur = conn.execute(
                'INSERT INTO comp_stages (competition_id, ord, sport, label, length_km, '
                'laps_default, lap_type_id, transit_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (comp['id'], s['ord'], s['sport'], s['label'], s['length_km'],
                 s['laps_default'], _row_get(s, 'lap_type_id'), s['transit_after']))
            id_map[s['id']] = cur.lastrowid
        placeholders = ','.join('?' * len(id_map))
        rows = conn.execute(
            'SELECT category_id, heat_stage_id, laps FROM category_stage_laps '
            'WHERE heat_stage_id IN (%s)' % placeholders, tuple(id_map)).fetchall()
        for r in rows:
            conn.execute(
                'INSERT OR REPLACE INTO comp_category_stage_laps '
                '(category_id, comp_stage_id, laps) VALUES (?, ?, ?)',
                (r['category_id'], id_map[r['heat_stage_id']], r['laps']))
    conn.execute(
        'UPDATE competitions SET kind = ?, transit_mode = ?, auto_next_start = ? WHERE id = ?',
        ('triathlon', heat['transit_mode'] or 'skip',
         1 if heat['auto_next_start'] else 0, comp['id']))
    return True


def effective_start_mode(stage):
    """Формат старта этапа: этапы 2+ ВСЕГДА индивидуальные."""
    ord_ = _row_get(stage, 'ord', 1)
    try:
        ord_int = int(ord_) if ord_ is not None else 1
    except (TypeError, ValueError):
        ord_int = 1
    if ord_int >= 2:
        return 'individual'
    mode = _row_get(stage, 'start_mode', 'individual')
    return (mode or 'individual').strip() or 'individual'


def copy_heat_stages(conn, src_heat_id, dst_heat_id):
    """Копирует этапы и матрицу при разделении старта на два заезда."""
    src_stages = stages_of_heat(conn, src_heat_id)
    if not src_stages:
        return {}
    allowed_cats = {r['category_id'] for r in conn.execute(
        'SELECT category_id FROM heat_categories WHERE heat_id = ?', (dst_heat_id,)).fetchall()}
    id_map = {}
    for s in src_stages:
        cur = conn.execute(
            'INSERT INTO heat_stages (heat_id, ord, sport, label, length_km, laps_default, '
            'lap_type_id, transit_after, start_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (dst_heat_id, s['ord'], s['sport'], s['label'], s['length_km'], s['laps_default'],
             s['lap_type_id'], s['transit_after'],
             'individual' if int(s['ord']) >= 2 else (s['start_mode'] or 'individual')))
        id_map[s['id']] = cur.lastrowid
    if id_map:
        placeholders = ','.join('?' * len(id_map))
        rows = conn.execute(
            'SELECT category_id, heat_stage_id, laps FROM category_stage_laps '
            'WHERE heat_stage_id IN (%s)' % placeholders, tuple(id_map)).fetchall()
        for r in rows:
            if r['category_id'] not in allowed_cats:
                continue
            conn.execute(
                'INSERT OR REPLACE INTO category_stage_laps (category_id, heat_stage_id, laps) '
                'VALUES (?, ?, ?)',
                (r['category_id'], id_map[r['heat_stage_id']], r['laps']))
    return id_map


def apply_race_laps_for_heat(conn, heat_id):
    """Выставляет заездам триатлонного старта laps_total = Σ этапов категории."""
    if heat_kind(conn, heat_id) != 'triathlon':
        return 0
    stages = stages_of_heat(conn, heat_id)
    if not stages:
        return 0
    races = conn.execute(
        'SELECT r.id, p.category_id FROM races r '
        'JOIN participants p ON p.id = r.participant_id WHERE r.heat_id = ?',
        (heat_id,)).fetchall()
    for r in races:
        laps = sum(effective_stage_laps(conn, r['category_id'], s) for s in stages)
        conn.execute('UPDATE races SET laps_total = ?, planned_laps = ? WHERE id = ?',
                     (laps, laps, r['id']))
    return len(races)


# ---------------------------------------------------------------------------
# Жизненный цикл race_stages (Ф2). Все функции меняют данные; коммит — снаружи.
# ---------------------------------------------------------------------------

_RACE_STAGE_SELECT = (
    'SELECT rs.id AS race_stage_id, rs.race_id, rs.heat_stage_id, rs.status, '
    '       rs.start_time, rs.finish_time, rs.transit_in_time, rs.transit_out_time, '
    '       hs.ord, hs.sport, hs.label, hs.laps_default, hs.lap_type_id, '
    '       hs.transit_after, hs.start_mode, hs.heat_id '
    'FROM race_stages rs JOIN heat_stages hs ON hs.id = rs.heat_stage_id '
)


def race_stages_of(conn, race_id):
    """Строки race_stages заезда с полями этапа, по порядку этапов."""
    return conn.execute(
        _RACE_STAGE_SELECT + 'WHERE rs.race_id = ? ORDER BY hs.ord, hs.id',
        (race_id,)).fetchall()


def current_race_stage(conn, race_id):
    """Текущий running-этап заезда (или None)."""
    return conn.execute(
        _RACE_STAGE_SELECT + "WHERE rs.race_id = ? AND rs.status = 'running' "
        'ORDER BY hs.ord, hs.id LIMIT 1', (race_id,)).fetchone()


def _heat_row(conn, heat_id):
    if not heat_id:
        return None
    return conn.execute('SELECT * FROM heats WHERE id = ?', (heat_id,)).fetchone()


def _heat_kind_of_heat(heat):
    if not heat:
        return 'single'
    try:
        return (heat['kind'] or 'single').strip() or 'single'
    except (KeyError, IndexError, TypeError):
        return 'single'


def _heat_transit_mode(heat):
    try:
        return (heat['transit_mode'] or 'skip').strip() or 'skip'
    except (KeyError, IndexError, TypeError):
        return 'skip'


def _heat_auto_next(heat):
    try:
        return bool(heat['auto_next_start'])
    except (KeyError, IndexError, TypeError):
        return False


def _race_status(race):
    try:
        return race['status'] or 'running'
    except (KeyError, IndexError, TypeError):
        return 'running'


def _race_start(race):
    try:
        return race['start_time']
    except (KeyError, IndexError, TypeError):
        return None


def create_race_stages(conn, race, heat=None):
    """Создаёт race_stages заезда триатлонного старта.

    Этап 1 — running/старт заезда, остальные pending. Для DNS-заезда все
    этапы dns. Возвращает число созданных строк (0 для single/без этапов).
    """
    heat_id = _row_get(race, 'heat_id')
    if not heat_id:
        return 0
    if heat is None:
        heat = _heat_row(conn, heat_id)
    if _heat_kind_of_heat(heat) != 'triathlon':
        return 0
    stages = stages_of_heat(conn, heat_id)
    if not stages:
        return 0
    status = _race_status(race)
    start_iso = _race_start(race)
    finish_iso = _row_get(race, 'finish_time')
    created = 0
    for idx, stage in enumerate(stages):
        if status == 'dns':
            st_status, st_start, st_finish = 'dns', None, None
        elif status == 'running':
            st_status = 'running' if idx == 0 else 'pending'
            st_start = start_iso if idx == 0 else None
            st_finish = None
        elif status == 'ok':
            st_status = 'finished' if idx == 0 else 'pending'
            st_start = start_iso if idx == 0 else None
            st_finish = finish_iso if idx == 0 else None
        elif status in ('dnf', 'lapped'):
            st_status = 'dnf' if idx == 0 else 'pending'
            st_start = start_iso if idx == 0 else None
            st_finish = None
        else:
            st_status, st_start, st_finish = 'pending', None, None
        conn.execute(
            'INSERT INTO race_stages (race_id, heat_stage_id, status, start_time, '
            'finish_time) VALUES (?, ?, ?, ?, ?)',
            (_row_get(race, 'id'), stage['id'], st_status, st_start, st_finish))
        created += 1
    return created


def ensure_race_stages(conn, race, heat=None):
    """Гарантирует наличие race_stages у триатлонного заезда.

    Если строк ещё нет — создаёт. Если заезд вернули из DNS (undns) и все
    этапы были dns, а заезд снова running — запускает этап 1 заново.
    """
    heat_id = _row_get(race, 'heat_id')
    if not heat_id or heat_kind(conn, heat_id) != 'triathlon':
        return 0
    if heat is None:
        heat = _heat_row(conn, heat_id)
    existing = race_stages_of(conn, _row_get(race, 'id'))
    if not existing:
        return create_race_stages(conn, race, heat)
    if _race_status(race) == 'running' and all(r['status'] == 'dns' for r in existing):
        for idx, row in enumerate(existing):
            if idx == 0:
                conn.execute(
                    "UPDATE race_stages SET status = 'running', start_time = ?, "
                    'finish_time = NULL, transit_in_time = NULL, transit_out_time = NULL '
                    'WHERE id = ?', (_race_start(race), row['race_stage_id']))
            else:
                conn.execute(
                    "UPDATE race_stages SET status = 'pending', start_time = NULL, "
                    'finish_time = NULL, transit_in_time = NULL, transit_out_time = NULL '
                    'WHERE id = ?', (row['race_stage_id'],))
        return len(existing)
    return 0


def stage_laps_done(conn, race_id, heat_stage_id):
    """Сколько кругов заезда отмечено внутри конкретного этапа."""
    row = conn.execute(
        'SELECT COUNT(*) AS c FROM laps WHERE race_id = ? AND stage_id = ?',
        (race_id, heat_stage_id)).fetchone()
    return row['c'] if row else 0


def _strip_stage(row):
    return {
        'race_stage_id': row['race_stage_id'],
        'status': row['status'],
        'ord': row['ord'],
        'heat_stage_id': row['heat_stage_id'],
        'start_mode': row['start_mode'] or 'individual',
        'transit_after': row['transit_after'],
        'start_time': row['start_time'],
        'finish_time': row['finish_time'],
        'transit_in_time': row['transit_in_time'],
        'transit_out_time': row['transit_out_time'],
    }


def finish_current_stage(conn, race, heat=None, now_iso=None):
    """Завершает текущий running-этап и переводит заезд/следующий этап."""
    heat_id = _row_get(race, 'heat_id')
    if heat is None:
        heat = _heat_row(conn, heat_id)
    if _heat_kind_of_heat(heat) != 'triathlon':
        return {'ok': False, 'message': 'Старт не триатлонный'}
    ensure_race_stages(conn, race, heat)
    rows = race_stages_of(conn, _row_get(race, 'id'))
    cur = next((r for r in rows if r['status'] == 'running'), None)
    if not cur:
        return {'ok': False, 'message': 'Нет запущенного этапа для завершения'}
    idx = rows.index(cur)
    nxt = rows[idx + 1] if idx + 1 < len(rows) else None
    conn.execute(
        "UPDATE race_stages SET status = 'finished', finish_time = ? WHERE id = ?",
        (now_iso, cur['race_stage_id']))
    if not nxt:
        conn.execute(
            "UPDATE races SET status = 'ok', finish_time = ?, laps_behind = 0 WHERE id = ?",
            (now_iso, _row_get(race, 'id')))
        return {
            'ok': True,
            'message': 'Этап %d завершён · финиш' % cur['ord'],
            'finished_ord': cur['ord'], 'next_ord': None,
            'next_status': None, 'race_finished': True,
            'transit_in': False, 'started_next': False,
        }
    transit_after = bool(cur['transit_after'])
    transit_mode = _heat_transit_mode(heat)
    next_mode = effective_start_mode(nxt)
    transit_in = False
    started_next = False
    if transit_after and transit_mode == 'record':
        # Вход в транзит = финиш этапа; следующий этап ждёт выхода.
        conn.execute('UPDATE race_stages SET transit_in_time = ? WHERE id = ?',
                     (now_iso, cur['race_stage_id']))
        transit_in = True
    elif transit_after and transit_mode == 'skip':
        if _heat_auto_next(heat) and next_mode != 'mass':
            conn.execute(
                "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
                (now_iso, nxt['race_stage_id']))
            started_next = True
    else:
        # Нет транзитной зоны после этапа — следующий этап идёт сразу
        # (кроме массового: он стартует общей кнопкой).
        if next_mode != 'mass':
            conn.execute(
                "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
                (now_iso, nxt['race_stage_id']))
            started_next = True
    nxt_status = 'running' if started_next else 'pending'
    if transit_in:
        msg = 'Этап %d завершён · вход в транзит' % cur['ord']
    elif started_next:
        msg = 'Этап %d завершён · этап %d запущен' % (cur['ord'], nxt['ord'])
    elif next_mode == 'mass':
        msg = 'Этап %d завершён · этап %d ждёт массового старта' % (cur['ord'], nxt['ord'])
    else:
        msg = 'Этап %d завершён · этап %d ожидает старта' % (cur['ord'], nxt['ord'])
    return {
        'ok': True, 'message': msg, 'finished_ord': cur['ord'],
        'next_ord': nxt['ord'], 'next_status': nxt_status,
        'race_finished': False, 'transit_in': transit_in,
        'started_next': started_next,
    }


def transit_out_stage(conn, race, heat=None, now_iso=None):
    """Отметка «Вышел из транзита»: закрывает транзит после этапа и стартует следующий."""
    heat_id = _row_get(race, 'heat_id')
    if heat is None:
        heat = _heat_row(conn, heat_id)
    if _heat_kind_of_heat(heat) != 'triathlon':
        return {'ok': False, 'message': 'Старт не триатлонный'}
    ensure_race_stages(conn, race, heat)
    rows = race_stages_of(conn, _row_get(race, 'id'))
    transit = None
    for i, r in enumerate(rows):
        if (r['status'] == 'finished' and r['transit_in_time']
                and not r['transit_out_time']):
            transit = (i, r)
    if transit is None:
        return {'ok': False,
                'message': 'Нельзя выйти из транзита: вход в транзит не отмечен'}
    idx, cur = transit
    nxt = rows[idx + 1] if idx + 1 < len(rows) else None
    conn.execute('UPDATE race_stages SET transit_out_time = ? WHERE id = ?',
                 (now_iso, cur['race_stage_id']))
    started_next = False
    if nxt and nxt['status'] == 'pending' and effective_start_mode(nxt) != 'mass':
        conn.execute(
            "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
            (now_iso, nxt['race_stage_id']))
        started_next = True
    if started_next:
        msg = 'Выход из транзита · этап %d запущен' % nxt['ord']
    elif nxt and nxt['status'] == 'pending':
        msg = 'Выход из транзита · этап %d ждёт массового старта' % nxt['ord']
    elif nxt:
        msg = 'Выход из транзита отмечен'
    else:
        msg = 'Выход из транзита отмечен'
    return {
        'ok': True, 'message': msg, 'finished_ord': cur['ord'],
        'next_ord': nxt['ord'] if nxt else None,
        'next_status': ('running' if started_next else
                        (nxt['status'] if nxt else None)),
        'started_next': started_next,
    }


def start_pending_stage(conn, race, heat=None, now_iso=None):
    """Индивидуальный старт ожидающего этапа («Старт этапа»)."""
    heat_id = _row_get(race, 'heat_id')
    if heat is None:
        heat = _heat_row(conn, heat_id)
    if _heat_kind_of_heat(heat) != 'triathlon':
        return {'ok': False, 'message': 'Старт не триатлонный'}
    ensure_race_stages(conn, race, heat)
    rows = race_stages_of(conn, _row_get(race, 'id'))
    cur = next((r for r in rows if r['status'] == 'running'), None)
    if cur:
        return {'ok': False, 'message': 'Этап %d уже запущен' % cur['ord']}
    pending = next((r for r in rows if r['status'] == 'pending'), None)
    if not pending:
        return {'ok': False, 'message': 'Нет ожидающего этапа'}
    if effective_start_mode(pending) == 'mass':
        return {'ok': False, 'message': 'Этап массовый — используйте общий старт этапа'}
    idx = rows.index(pending)
    prev = rows[idx - 1] if idx > 0 else None
    if prev and prev['status'] != 'finished':
        return {'ok': False, 'message': 'Предыдущий этап ещё не завершён'}
    if (_heat_transit_mode(heat) == 'record' and prev and prev['transit_after']
            and prev['transit_in_time'] and not prev['transit_out_time']):
        return {'ok': False,
                'message': 'Сначала отметьте выход из транзита'}
    conn.execute(
        "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
        (now_iso, pending['race_stage_id']))
    return {'ok': True, 'message': 'Этап %d запущен' % pending['ord'],
            'started_ord': pending['ord'], 'next_status': 'running'}


def mass_start_stage(conn, heat, stage_id=None, ord_=None, now_iso=None):
    """Массовый старт этапа N: всем ожидающим заездам этап становится running."""
    heat_id = _row_get(heat, 'id')
    if heat_id is None:
        return {'ok': False, 'message': 'Старт не найден'}
    if _heat_kind_of_heat(heat) != 'triathlon':
        return {'ok': False, 'message': 'Старт не триатлонный'}
    if stage_id is not None:
        stage = conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? AND id = ?',
            (heat_id, int(stage_id))).fetchone()
    elif ord_ is not None:
        stage = conn.execute(
            'SELECT * FROM heat_stages WHERE heat_id = ? AND ord = ?',
            (heat_id, int(ord_))).fetchone()
    else:
        stage = None
    if not stage:
        return {'ok': False, 'message': 'Этап не найден'}
    if int(stage['ord']) >= 2:
        return {'ok': False,
                'message': 'Массовый старт этапов 2+ запрещён: этапы 2+ всегда индивидуальные'}
    if effective_start_mode(stage) != 'mass':
        return {'ok': False, 'message': 'Этап не массовый'}
    candidates = conn.execute(
        'SELECT rs.id AS race_stage_id, rs.race_id FROM race_stages rs '
        'JOIN heats h ON h.id = ? JOIN races r ON r.id = rs.race_id '
        "WHERE rs.heat_stage_id = ? AND r.status = 'running' AND rs.status = 'pending' "
        'ORDER BY r.id', (heat_id, stage['id'])).fetchall()
    started = 0
    for c in candidates:
        prev = conn.execute(
            'SELECT rs.id AS race_stage_id, rs.status, rs.transit_in_time, '
            '       rs.transit_out_time, hs.ord, hs.transit_after '
            'FROM race_stages rs JOIN heat_stages hs ON hs.id = rs.heat_stage_id '
            'WHERE rs.race_id = ? AND hs.ord < ? ORDER BY hs.ord DESC LIMIT 1',
            (c['race_id'], stage['ord'])).fetchone()
        if prev and prev['status'] != 'finished':
            continue
        if prev and prev['transit_in_time'] and not prev['transit_out_time']:
            # Массовый старт = общий выход из транзита (время старта этапа).
            conn.execute('UPDATE race_stages SET transit_out_time = ? WHERE id = ?',
                         (now_iso, prev['race_stage_id']))
        conn.execute(
            "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
            (now_iso, c['race_stage_id']))
        started += 1
    if not started:
        return {'ok': False,
                'message': 'Нет участников, ожидающих старта этапа %d' % stage['ord']}
    return {'ok': True,
            'message': 'Массовый старт этапа %d: %d участн.' % (stage['ord'], started),
            'started': started, 'stage_ord': stage['ord'],
            'stage_id': stage['id']}


def mark_race_stage_dnf(conn, race_id):
    """DNF этапа: текущий running (или первый pending) этап → dnf."""
    rows = race_stages_of(conn, race_id)
    if not rows:
        return False
    target = next((r for r in rows if r['status'] == 'running'), None)
    if target is None:
        target = next((r for r in rows if r['status'] == 'pending'), None)
    if target is None:
        return False
    conn.execute("UPDATE race_stages SET status = 'dnf' WHERE id = ?",
                 (target['race_stage_id'],))
    return True


def mark_race_stage_dns(conn, race_id):
    """DNS заезда: все этапы → dns (пройденные этапы сохраняются только при DNF)."""
    rows = race_stages_of(conn, race_id)
    if not rows:
        return False
    conn.execute(
        "UPDATE race_stages SET status = 'dns', start_time = NULL, finish_time = NULL "
        "WHERE race_id = ? AND status IN ('pending', 'running')", (race_id,))
    return True


def reopen_last_finished_stage(conn, race_id, now_iso=None):
    """Отмена финиша этапа: последний finished-этап снова running."""
    rows = race_stages_of(conn, race_id)
    target = None
    for r in rows:
        if r['status'] == 'finished':
            target = r
    if target is None:
        return False
    conn.execute(
        "UPDATE race_stages SET status = 'running', finish_time = NULL, "
        'transit_in_time = NULL, transit_out_time = NULL WHERE id = ?',
        (target['race_stage_id'],))
    return True
