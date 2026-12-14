# -*- coding: utf-8 -*-
"""Триатлон: именованные дистанции (варианты этапов) и жизненный цикл этапов заезда.

Справочник кругов (lap_types) → этап дистанции (distance_stages: круг×кругов+
транзит) → именованная дистанция (distances) → категория (categories.distance_id)
→ старт → круги-отметки (laps.distance_stage_id) и этапы заезда
(race_stages.distance_stage_id).

Legacy-таблицы comp_stages/category_stage_laps/heat_stages/комп-матрица остаются
в БД для совместимости, но новый код их не использует.
"""
import re
import sqlite3

# Виды этапов.
SPORTS = ('run', 'ski', 'rollers', 'swim', 'bike', 'other')

SPORT_LABELS = {
    'run': 'Бег',
    'ski': 'Лыжи',
    'rollers': 'Ролики',
    'swim': 'Плавание',
    'bike': 'Велосипед',
    'other': 'Другое',
}

# Формат старта этапов 2–N задаётся на этап (legacy-поле start_mode).
START_MODES = ('individual', 'mass')
START_MODE_LABELS = {'individual': 'Индивидуально', 'mass': 'Массовый'}

# Транзит либо фиксируется, либо пропускается и не входит в итог.
TRANSIT_MODES = ('record', 'skip')

MIN_STAGES = 2
MAX_STAGES = 5

_INT_RE = re.compile(r'^[+-]?\d+$')


def normalize_lap_sports(value):
    """Строка/список видов круга → 'run,bike' ('' = любые виды)."""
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
    """Ошибка валидации дистанции/этапов."""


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


def _flag(value, default=True):
    if value is None:
        return 1 if default else 0
    if isinstance(value, str):
        return 1 if value.strip().lower() in ('1', 'true', 'on', 'yes', 'да') else 0
    return 1 if value else 0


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


def category_laps_total(conn, category_id):
    """Прежние круги категории (fallback для single)."""
    if category_id is None:
        return 1
    row = conn.execute(
        'SELECT laps_total FROM categories WHERE id = ?', (category_id,)).fetchone()
    if not row or not row['laps_total']:
        return 1
    return int(row['laps_total'])


# ---------------------------------------------------------------------------
# Дистанции и этапы дистанций
# ---------------------------------------------------------------------------

def distances_of_comp(conn, comp_id):
    """Именованные дистанции соревнования по порядку."""
    try:
        return conn.execute(
            'SELECT * FROM distances WHERE competition_id = ? '
            'ORDER BY COALESCE(sort_order, id), id', (comp_id,)).fetchall()
    except sqlite3.OperationalError:
        return []


def distance_by_id(conn, comp_id, distance_id):
    """Дистанция соревнования или None."""
    try:
        return conn.execute(
            'SELECT * FROM distances WHERE id = ? AND competition_id = ?',
            (distance_id, comp_id)).fetchone()
    except sqlite3.OperationalError:
        return None


def distance_stages_of(conn, distance_id):
    """Этапы дистанции по порядку (вид/длина — из справочника кругов)."""
    if not distance_id:
        return []
    try:
        return conn.execute(
            'SELECT ds.*, lt.name AS lap_name, lt.length_km AS lap_length, '
            '       lt.sports AS lap_sports '
            'FROM distance_stages ds '
            'LEFT JOIN lap_types lt ON lt.id = ds.lap_type_id '
            'WHERE ds.distance_id = ? ORDER BY ds.ord, ds.id',
            (distance_id,)).fetchall()
    except sqlite3.OperationalError:
        return []


def distance_stages_of_heat(conn, heat_id):
    """Уникальные этапы дистанций категорий старта (для сводок/табло)."""
    try:
        return conn.execute(
            'SELECT DISTINCT ds.*, lt.name AS lap_name, lt.length_km AS lap_length, '
            '       lt.sports AS lap_sports '
            'FROM distance_stages ds '
            'JOIN distances d ON d.id = ds.distance_id '
            'LEFT JOIN lap_types lt ON lt.id = ds.lap_type_id '
            'WHERE d.id IN ('
            '  SELECT c.distance_id FROM heat_categories hc '
            '  JOIN categories c ON c.id = hc.category_id '
            '  WHERE hc.heat_id = ? AND c.distance_id IS NOT NULL '
            '  UNION '
            '  SELECT c.distance_id FROM heat_participants hp '
            '  JOIN participants p ON p.id = hp.participant_id '
            '  JOIN categories c ON c.id = p.category_id '
            '  WHERE hp.heat_id = ? AND c.distance_id IS NOT NULL '
            '  UNION '
            '  SELECT (SELECT d2.id FROM distances d2 '
            '          WHERE d2.competition_id = (SELECT competition_id FROM heats WHERE id = ?) '
            '          ORDER BY d2.sort_order, d2.id LIMIT 1)'
            ') ORDER BY ds.ord, ds.id',
            (heat_id, heat_id, heat_id)).fetchall()
    except sqlite3.OperationalError:
        return []


def category_distance_id(conn, category_id):
    """Дистанция категории; если не назначена — первая дистанция соревнования."""
    if category_id is None:
        return None
    try:
        row = conn.execute(
            'SELECT distance_id, competition_id FROM categories WHERE id = ?',
            (category_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    if row['distance_id']:
        return row['distance_id']
    first = conn.execute(
        'SELECT id FROM distances WHERE competition_id = ? '
        'ORDER BY COALESCE(sort_order, id), id LIMIT 1',
        (row['competition_id'],)).fetchone() if row['competition_id'] is not None else None
    return first['id'] if first else None


def first_stage_laps_for_category(conn, comp_id, category_id):
    """Круги первого этапа дистанции категории (для очереди старта)."""
    distance_id = category_distance_id(conn, category_id)
    if distance_id:
        row = conn.execute(
            'SELECT laps FROM distance_stages WHERE distance_id = ? '
            'ORDER BY ord, id LIMIT 1', (distance_id,)).fetchone()
        if row and row['laps']:
            return int(row['laps'])
    return category_laps_total(conn, category_id)


def distance_total_laps(conn, distance_id):
    """Σ кругов всех этапов дистанции."""
    if not distance_id:
        return 0
    row = conn.execute(
        'SELECT COALESCE(SUM(laps), 0) AS c FROM distance_stages WHERE distance_id = ?',
        (distance_id,)).fetchone()
    return int(row['c'] or 0) if row else 0


def distance_total_length(conn, distance_id):
    """Суммарная длина дистанции, км (круг × кругов), либо None."""
    if not distance_id:
        return None
    rows = conn.execute(
        'SELECT ds.laps, lt.length_km FROM distance_stages ds '
        'LEFT JOIN lap_types lt ON lt.id = ds.lap_type_id '
        'WHERE ds.distance_id = ?', (distance_id,)).fetchall()
    total = 0.0
    found = False
    for r in rows:
        try:
            length = float(str(r['length_km']).replace(',', '.'))
        except (TypeError, ValueError):
            continue
        if length > 0:
            total += length * int(r['laps'] or 1)
            found = True
    return round(total, 2) if found else None


def category_distance_laps(conn, category_id):
    """Σ кругов дистанции категории или 0."""
    distance_id = category_distance_id(conn, category_id)
    return distance_total_laps(conn, distance_id)


def race_laps_total(conn, heat_id, category_id):
    """laps_total заезда: для триатлона Σ кругов дистанции категории."""
    if heat_kind(conn, heat_id) == 'triathlon':
        total = category_distance_laps(conn, category_id)
        if total:
            return total
    return category_laps_total(conn, category_id)


# ---------------------------------------------------------------------------
# Валидация и сохранение этапов дистанции
# ---------------------------------------------------------------------------

def validate_stages(stages):
    """Список ошибок по этапам (пустой — всё корректно).

    Поддерживает как новый ключ laps, так и legacy laps_default/start_mode.
    """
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
            # Для дистанции название вида «Другое» может браться из круга.
            if _is_blank(stage.get('lap_type_id')):
                errors.append('Этап %d: укажите название для вида «Другое»' % idx)
        laps = stage.get('laps', stage.get('laps_default', 1))
        try:
            laps_int = _to_int(laps)
        except (TypeError, ValueError):
            errors.append('Этап %d: кругов — целое число' % idx)
        else:
            if laps_int < 1:
                errors.append('Этап %d: кругов должно быть не меньше 1' % idx)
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
    if ords and sorted(ords) != list(range(1, count + 1)):
        errors.append('Порядок этапов должен быть последовательным: 1…%d' % count)
    return errors


def _normalize_distance_stages(conn, comp_id, stages):
    """Проверяет этапы дистанции с учётом кругов соревнования.

    Круг обязателен и должен принадлежать соревнованию; вид должен входить в
    sports круга (пустой список = любой). Возвращает список словарей для записи.
    """
    errors = []
    if not isinstance(stages, list):
        raise TriathlonError('Этапы должны быть списком')
    count = len(stages)
    if count < MIN_STAGES or count > MAX_STAGES:
        raise TriathlonError('Нужно от %d до %d этапов' % (MIN_STAGES, MAX_STAGES))
    result = []
    seen_ords = []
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
        if sport not in SPORTS:
            raise TriathlonError('Этап %d: неизвестный вид спорта' % idx)
        if not lap_allows_sport(lap, sport):
            raise TriathlonError(
                'Этап %d: вид «%s» не предусмотрен кругом «%s»'
                % (idx, SPORT_LABELS.get(sport, sport), lap['name']))
        try:
            ord_ = _to_int(stage.get('ord', idx))
        except (TypeError, ValueError):
            raise TriathlonError('Этап %d: неверный порядковый номер' % idx)
        try:
            laps = _to_int(stage.get('laps', stage.get('laps_default', 1)))
        except (TypeError, ValueError):
            raise TriathlonError('Этап %d: кругов должно быть целым числом' % idx)
        if laps < 1:
            raise TriathlonError('Этап %d: кругов должно быть не меньше 1' % idx)
        seen_ords.append(ord_)
        result.append({
            'ord': ord_,
            'lap_type_id': lap_type_id,
            'sport': sport,
            'laps': laps,
            'transit_after': _flag(stage.get('transit_after'), default=True),
        })
    if sorted(seen_ords) != list(range(1, count + 1)):
        errors.append('Порядок этапов должен быть последовательным: 1…%d' % count)
    if errors:
        raise TriathlonError('; '.join(errors))
    result.sort(key=lambda s: s['ord'])
    return result


def normalize_stages(stages):
    """Приводит legacy-этапы к виду для записи (совместимость)."""
    errors = validate_stages(stages)
    if errors:
        raise TriathlonError('; '.join(errors))
    result = []
    for stage in stages:
        sport = str(stage.get('sport')).strip()
        raw_label = stage.get('label')
        label = None if _is_blank(raw_label) else str(raw_label).strip()
        length_km = stage.get('length_km')
        length_km = None if _is_blank(length_km) else str(length_km).strip()
        lap_type_id = stage.get('lap_type_id')
        lap_type_id = None if _is_blank(lap_type_id) else _to_int(lap_type_id)
        start_mode = str(stage.get('start_mode') or 'individual').strip()
        result.append({
            'ord': _to_int(stage.get('ord')),
            'sport': sport,
            'label': label,
            'length_km': length_km,
            'laps_default': _to_int(stage.get('laps', stage.get('laps_default', 1))),
            'lap_type_id': lap_type_id,
            'transit_after': _flag(stage.get('transit_after'), default=True),
            'start_mode': start_mode,
        })
    result.sort(key=lambda s: s['ord'])
    return result


def create_distance(conn, comp_id, name):
    """Создаёт именованную дистанцию. Возвращает id. Коммит — снаружи."""
    name = (name or '').strip()
    if not name:
        raise TriathlonError('Введите название дистанции')
    order = conn.execute(
        'SELECT COALESCE(MAX(sort_order), -1) + 1 FROM distances WHERE competition_id = ?',
        (comp_id,)).fetchone()[0]
    try:
        cur = conn.execute(
            'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, ?)',
            (comp_id, name, order))
    except sqlite3.IntegrityError:
        raise TriathlonError('Дистанция «%s» уже есть' % name)
    return cur.lastrowid


def update_distance(conn, comp_id, distance_id, name=None, sort_order=None):
    """Переименовывает дистанцию и/или меняет её порядок. Коммит — снаружи."""
    row = distance_by_id(conn, comp_id, distance_id)
    if not row:
        raise TriathlonError('Дистанция не найдена')
    new_name = row['name'] if _is_blank(name) else str(name).strip()
    new_sort = row['sort_order'] if sort_order is None else sort_order
    if sort_order is not None:
        try:
            new_sort = _to_int(sort_order)
        except (TypeError, ValueError):
            raise TriathlonError('Порядок дистанции должен быть целым числом')
    try:
        conn.execute(
            'UPDATE distances SET name = ?, sort_order = ? WHERE id = ? AND competition_id = ?',
            (new_name, new_sort, distance_id, comp_id))
    except sqlite3.IntegrityError:
        raise TriathlonError('Дистанция «%s» уже есть' % new_name)
    return True


def move_distance(conn, comp_id, distance_id, delta):
    """Сдвигает дистанцию на delta позиций в списке (по sort_order/id)."""
    rows = distances_of_comp(conn, comp_id)
    ids = [r['id'] for r in rows]
    if distance_id not in ids:
        raise TriathlonError('Дистанция не найдена')
    idx = ids.index(distance_id)
    new_idx = max(0, min(len(ids) - 1, idx + delta))
    if new_idx == idx:
        return False
    ids.insert(new_idx, ids.pop(idx))
    for pos, did in enumerate(ids):
        conn.execute('UPDATE distances SET sort_order = ? WHERE id = ? AND competition_id = ?',
                     (pos, did, comp_id))
    return True


def reorder_distances(conn, comp_id, ordered_ids):
    """Устанавливает порядок дистанций по переданному списку id."""
    rows = distances_of_comp(conn, comp_id)
    valid = {r['id'] for r in rows}
    ids = [i for i in ordered_ids if i in valid]
    if len(ids) != len(valid):
        raise TriathlonError('Список дистанций не совпадает с соревнованием')
    for pos, did in enumerate(ids):
        conn.execute('UPDATE distances SET sort_order = ? WHERE id = ? AND competition_id = ?',
                     (pos, did, comp_id))
    return True


def delete_distance(conn, comp_id, distance_id):
    """Удаляет дистанцию, если она не используется категориями и стартами."""
    row = distance_by_id(conn, comp_id, distance_id)
    if not row:
        raise TriathlonError('Дистанция не найдена')
    if conn.execute(
            'SELECT 1 FROM race_stages rs JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE ds.distance_id = ? LIMIT 1', (distance_id,)).fetchone():
        raise TriathlonError('Дистанция уже используется в стартах — удалить нельзя')
    if conn.execute('SELECT 1 FROM laps l JOIN distance_stages ds '
                    'ON ds.id = l.distance_stage_id WHERE ds.distance_id = ? LIMIT 1',
                    (distance_id,)).fetchone():
        raise TriathlonError('Дистанция уже используется в стартах — удалить нельзя')
    # categories.distance_id — SET NULL: удаление дистанции лишь снимает привязку
    conn.execute('DELETE FROM distances WHERE id = ? AND competition_id = ?',
                 (distance_id, comp_id))
    return True


def save_distance_stages(conn, comp_id, distance_id, stages):
    """Заменяет этапы дистанции. Возвращает {ord: distance_stage_id}."""
    if not distance_by_id(conn, comp_id, distance_id):
        raise TriathlonError('Дистанция не найдена')
    normalized = _normalize_distance_stages(conn, comp_id, stages)
    if conn.execute(
            'SELECT 1 FROM race_stages rs JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
            'WHERE ds.distance_id = ? LIMIT 1', (distance_id,)).fetchone():
        raise TriathlonError('Дистанция уже используется в стартах — этапы нельзя менять')
    if conn.execute('SELECT 1 FROM laps l JOIN distance_stages ds '
                    'ON ds.id = l.distance_stage_id WHERE ds.distance_id = ? LIMIT 1',
                    (distance_id,)).fetchone():
        raise TriathlonError('Дистанция уже используется в стартах — этапы нельзя менять')
    conn.execute('DELETE FROM distance_stages WHERE distance_id = ?', (distance_id,))
    mapping = {}
    for stage in normalized:
        cur = conn.execute(
            'INSERT INTO distance_stages (distance_id, ord, lap_type_id, sport, laps, '
            'transit_after) VALUES (?, ?, ?, ?, ?, ?)',
            (distance_id, stage['ord'], stage['lap_type_id'], stage['sport'], stage['laps'],
             stage['transit_after']))
        mapping[stage['ord']] = cur.lastrowid
    return mapping


# ---------------------------------------------------------------------------
# Backfill страрых данных (legacy → distance-модель), идемпотентно
# ---------------------------------------------------------------------------

def _map_legacy_stage_links(conn, comp_id, distance_id):
    """Связывает race_stages/laps legacy-этапов с этапами дистанции по ord/lap_type."""
    dstages = distance_stages_of(conn, distance_id)
    if not dstages:
        return False
    heat_stages = conn.execute(
        'SELECT hs.* FROM heat_stages hs JOIN heats h ON h.id = hs.heat_id '
        'WHERE h.competition_id = ?', (comp_id,)).fetchall()
    changed = False
    for hs in heat_stages:
        match = None
        # точное совпадение (ord + lap_type), затем ord при пустом круге
        for ds in dstages:
            if int(ds['ord']) != int(hs['ord']):
                continue
            if ds['lap_type_id'] is not None and hs['lap_type_id'] is not None:
                if int(ds['lap_type_id']) == int(hs['lap_type_id']):
                    match = ds['id']
                    break
            elif match is None:
                match = ds['id']
        if match is None:
            continue
        cur = conn.execute(
            'UPDATE race_stages SET distance_stage_id = ? '
            'WHERE heat_stage_id = ? AND distance_stage_id IS NULL', (match, hs['id']))
        changed = changed or cur.rowcount > 0
        cur = conn.execute(
            'UPDATE laps SET distance_stage_id = ? '
            'WHERE stage_id = ? AND distance_stage_id IS NULL', (match, hs['id']))
        changed = changed or cur.rowcount > 0
    return changed


def backfill_distances(conn):
    """Backfill именованных дистанций из comp_stages для существующих соревнований.

    Создаёт одну дистанцию «Дистанция 1» из legacy-шаблона, назначает её
    триатлон-категориям без дистанции и мапит старые race_stages/laps.
    Возвращает True, если что-то изменено. Идемпотентно.
    """
    changed = False
    try:
        comps = conn.execute('SELECT * FROM competitions ORDER BY id').fetchall()
    except sqlite3.OperationalError:
        return False
    for comp in comps:
        cid = comp['id']
        has_tri_heat = conn.execute(
            "SELECT 1 FROM heats WHERE competition_id = ? AND kind = 'triathlon' LIMIT 1",
            (cid,)).fetchone()
        if (comp['kind'] or 'single') != 'triathlon' and not has_tri_heat:
            continue
        distances = distances_of_comp(conn, cid)
        if not distances:
            try:
                comp_stages = conn.execute(
                    'SELECT * FROM comp_stages WHERE competition_id = ? ORDER BY ord, id',
                    (cid,)).fetchall()
            except sqlite3.OperationalError:
                comp_stages = []
            if not comp_stages:
                continue
            names = {r['name'] for r in conn.execute(
                'SELECT name FROM distances WHERE competition_id = ?', (cid,)).fetchall()}
            name = 'Дистанция 1'
            suffix = 2
            while name in names:
                name = 'Дистанция %d' % suffix
                suffix += 1
            distance_id = conn.execute(
                'INSERT INTO distances (competition_id, name, sort_order) VALUES (?, ?, 0)',
                (cid, name)).lastrowid
            for cs in comp_stages:
                conn.execute(
                    'INSERT INTO distance_stages (distance_id, ord, lap_type_id, sport, laps, '
                    'transit_after) VALUES (?, ?, ?, ?, ?, ?)',
                    (distance_id, cs['ord'], _row_get(cs, 'lap_type_id'), cs['sport'],
                     cs['laps_default'], cs['transit_after'] if cs['transit_after'] is not None else 1))
            distances = distances_of_comp(conn, cid)
            changed = True
        if not distances:
            continue
        first_id = distances[0]['id']
        cur = conn.execute(
            'UPDATE categories SET distance_id = ? '
            'WHERE competition_id = ? AND distance_id IS NULL', (first_id, cid))
        changed = changed or cur.rowcount > 0
        changed = _map_legacy_stage_links(conn, cid, first_id) or changed
    return changed


# ---------------------------------------------------------------------------
# Жизненный цикл race_stages
# ---------------------------------------------------------------------------

_RACE_STAGE_SELECT = (
    'SELECT rs.id AS race_stage_id, rs.race_id, rs.heat_stage_id, '
    '       rs.distance_stage_id, rs.status, '
    '       rs.start_time, rs.finish_time, rs.transit_in_time, rs.transit_out_time, '
    '       ds.distance_id, ds.ord, ds.sport, ds.laps, ds.lap_type_id, '
    '       ds.transit_after, lt.name AS lap_name, lt.length_km AS lap_length, '
    '       lt.sports AS lap_sports, r.heat_id '
    'FROM race_stages rs '
    'JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
    'LEFT JOIN lap_types lt ON lt.id = ds.lap_type_id '
    'JOIN races r ON r.id = rs.race_id '
)


def race_stages_of(conn, race_id):
    """Строки race_stages заезда с полями этапа дистанции, по порядку."""
    return conn.execute(
        _RACE_STAGE_SELECT + 'WHERE rs.race_id = ? ORDER BY ds.ord, ds.id',
        (race_id,)).fetchall()


def current_race_stage(conn, race_id):
    """Текущий running-этап заезда (или None)."""
    return conn.execute(
        _RACE_STAGE_SELECT + "WHERE rs.race_id = ? AND rs.status = 'running' "
        'ORDER BY ds.ord, ds.id LIMIT 1', (race_id,)).fetchone()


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


def _race_category(conn, race):
    cat_id = _row_get(race, 'category_id')
    if cat_id is not None:
        return cat_id
    pid = _row_get(race, 'participant_id')
    if pid is None:
        return None
    row = conn.execute('SELECT category_id FROM participants WHERE id = ?', (pid,)).fetchone()
    return row['category_id'] if row else None


def effective_start_mode(stage, heat=None):
    """Формат старта этапа: 2+ всегда индивидуально; этап 1 — по формату старта."""
    try:
        ord_int = int(_row_get(stage, 'ord', 1) or 1)
    except (TypeError, ValueError):
        ord_int = 1
    if ord_int >= 2:
        return 'individual'
    mode = _row_get(stage, 'start_mode')
    if mode:
        return str(mode).strip() or 'individual'
    if heat is not None:
        try:
            if (heat['format'] or 'mass') == 'mass' and _heat_kind_of_heat(heat) == 'triathlon':
                return 'mass'
        except (KeyError, IndexError, TypeError):
            pass
    return 'individual'


def create_race_stages(conn, race, heat=None):
    """Создаёт race_stages заезда по дистанции КАТЕГОРИИ участника.

    Этап 1 — running/старт заезда, остальные pending. Для DNS-заезда все
    этапы dns. Возвращает число созданных строк (0 для single/без дистанции).
    """
    heat_id = _row_get(race, 'heat_id')
    if not heat_id:
        return 0
    if heat is None:
        heat = _heat_row(conn, heat_id)
    if _heat_kind_of_heat(heat) != 'triathlon':
        return 0
    cat_id = _race_category(conn, race)
    distance_id = category_distance_id(conn, cat_id)
    stages = distance_stages_of(conn, distance_id)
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
            'INSERT INTO race_stages (race_id, distance_stage_id, status, start_time, '
            'finish_time) VALUES (?, ?, ?, ?, ?)',
            (_row_get(race, 'id'), stage['id'], st_status, st_start, st_finish))
        created += 1
    return created


def ensure_race_stages(conn, race, heat=None):
    """Гарантирует наличие race_stages у триатлонного заезда."""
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


def stage_laps_done(conn, race_id, distance_stage_id):
    """Сколько кругов заезда отмечено внутри конкретного этапа."""
    row = conn.execute(
        'SELECT COUNT(*) AS c FROM laps WHERE race_id = ? AND distance_stage_id = ?',
        (race_id, distance_stage_id)).fetchone()
    return row['c'] if row else 0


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
    next_mode = effective_start_mode(nxt, heat)
    transit_in = False
    started_next = False
    if transit_after and transit_mode == 'record':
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
    """Отметка «Вышел из транзита»: закрывает транзит и стартует следующий этап."""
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
    if nxt and nxt['status'] == 'pending' and effective_start_mode(nxt, heat) != 'mass':
        conn.execute(
            "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
            (now_iso, nxt['race_stage_id']))
        started_next = True
    if started_next:
        msg = 'Выход из транзита · этап %d запущен' % nxt['ord']
    elif nxt and nxt['status'] == 'pending':
        msg = 'Выход из транзита · этап %d ждёт массового старта' % nxt['ord']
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
    if effective_start_mode(pending, heat) == 'mass':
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
    targets = []
    if stage_id is not None:
        row = conn.execute(
            'SELECT ds.* FROM distance_stages ds JOIN distances d ON d.id = ds.distance_id '
            'WHERE ds.id = ? AND d.competition_id = ?',
            (int(stage_id), heat['competition_id'])).fetchone()
        if row:
            targets = [row]
    elif ord_ is not None:
        targets = conn.execute(
            'SELECT ds.* FROM distance_stages ds JOIN distances d ON d.id = ds.distance_id '
            'WHERE ds.ord = ? AND d.competition_id = ?',
            (int(ord_), heat['competition_id'])).fetchall()
    if not targets:
        return {'ok': False, 'message': 'Этап не найден'}
    for stage in targets:
        if int(stage['ord']) >= 2:
            return {'ok': False,
                    'message': 'Массовый старт этапов 2+ запрещён: этапы 2+ всегда индивидуальные'}
    if int(targets[0]['ord']) < 2 and (heat['format'] if 'format' in heat.keys() else 'mass') != 'mass':
        return {'ok': False, 'message': 'Этап не массовый'}
    started = 0
    first_stage_id = targets[0]['id']
    for stage in targets:
        target_ord = int(stage['ord'])
        candidates = conn.execute(
            'SELECT rs.id AS race_stage_id, rs.race_id FROM race_stages rs '
            'JOIN races r ON r.id = rs.race_id '
            "WHERE rs.distance_stage_id = ? AND r.heat_id = ? AND r.status = 'running' "
            "AND rs.status = 'pending' ORDER BY r.id",
            (stage['id'], heat_id)).fetchall()
        for c in candidates:
            prev = conn.execute(
                'SELECT rs.id AS race_stage_id, rs.status, rs.transit_in_time, '
                '       rs.transit_out_time, ds.ord, ds.transit_after '
                'FROM race_stages rs JOIN distance_stages ds ON ds.id = rs.distance_stage_id '
                'WHERE rs.race_id = ? AND ds.ord < ? ORDER BY ds.ord DESC LIMIT 1',
                (c['race_id'], target_ord)).fetchone()
            if prev and prev['status'] != 'finished':
                continue
            if prev and prev['transit_in_time'] and not prev['transit_out_time']:
                conn.execute('UPDATE race_stages SET transit_out_time = ? WHERE id = ?',
                             (now_iso, prev['race_stage_id']))
            conn.execute(
                "UPDATE race_stages SET status = 'running', start_time = ? WHERE id = ?",
                (now_iso, c['race_stage_id']))
            started += 1
    if not started:
        return {'ok': False,
                'message': 'Нет участников, ожидающих старта этапа %d' % int(targets[0]['ord'])}
    return {'ok': True,
            'message': 'Массовый старт этапа %d: %d участн.' % (
                int(targets[0]['ord']), started),
            'started': started, 'stage_ord': int(targets[0]['ord']),
            'stage_id': first_stage_id}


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


def apply_race_laps_for_heat(conn, heat_id):
    """Выставляет заездам триатлонного старта laps_total = Σ кругов дистанции."""
    if heat_kind(conn, heat_id) != 'triathlon':
        return 0
    races = conn.execute(
        'SELECT r.id, p.category_id FROM races r '
        'JOIN participants p ON p.id = r.participant_id WHERE r.heat_id = ?',
        (heat_id,)).fetchall()
    updated = 0
    for r in races:
        laps = category_distance_laps(conn, r['category_id'])
        if not laps:
            continue
        conn.execute('UPDATE races SET laps_total = ?, planned_laps = ? WHERE id = ?',
                     (laps, laps, r['id']))
        updated += 1
    return updated


# ---------------------------------------------------------------------------
# Legacy-совместимость: шаблон соревнования (comp_stages) больше не используется
# новым UI/таймингом, но нужен для one-shot backfill старых БД.
# ---------------------------------------------------------------------------

def stages_of_comp(conn, comp_id):
    """Legacy-этапы шаблона (только для backfill старых баз)."""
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


def backfill_competition_template(conn):
    """Backfill legacy-шаблона соревнования из первого триатлон-старта.

    Нужен только как промежуточный шаг миграции: backfill_distances читает
    comp_stages. Возвращает True, если что-то изменено.
    """
    try:
        comp = conn.execute('SELECT * FROM competitions ORDER BY id LIMIT 1').fetchone()
    except sqlite3.OperationalError:
        return False
    if not comp:
        return False
    try:
        # новая модель уже живёт на дистанциях — legacy-шаблон не восстанавливаем
        if conn.execute('SELECT 1 FROM distances WHERE competition_id = ? LIMIT 1',
                        (comp['id'],)).fetchone():
            return False
        comp_has_stages = bool(conn.execute(
            'SELECT 1 FROM comp_stages WHERE competition_id = ? LIMIT 1',
            (comp['id'],)).fetchone())
        heat = conn.execute(
            "SELECT * FROM heats WHERE competition_id = ? AND kind = 'triathlon' "
            'ORDER BY heat_number, id LIMIT 1', (comp['id'],)).fetchone()
    except sqlite3.OperationalError:
        return False
    if not heat:
        return False
    created_stages = False
    if not comp_has_stages:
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
            created_stages = True
    changed = created_stages
    if (comp['kind'] or 'single') != 'triathlon':
        conn.execute(
            'UPDATE competitions SET kind = ?, transit_mode = ?, auto_next_start = ? WHERE id = ?',
            ('triathlon', heat['transit_mode'] or 'skip',
             1 if heat['auto_next_start'] else 0, comp['id']))
        changed = True
    return changed
