# -*- coding: utf-8 -*-
"""Инварианты данных после сценарных действий."""


def assert_consistent(test, cid):
    conn = test.conn

    orphan_races = conn.execute(
        'SELECT r.id FROM races r '
        'LEFT JOIN participants p ON p.id = r.participant_id '
        'LEFT JOIN heats h ON h.id = r.heat_id '
        'WHERE r.competition_id = ? AND (p.id IS NULL OR h.id IS NULL)', (cid,)).fetchall()
    test.assertFalse(orphan_races, f'заезды без участника/старта: {orphan_races}')

    bad_laps = conn.execute(
        'SELECT l.id, l.lap_number, r.laps_total FROM laps l '
        'JOIN races r ON r.id = l.race_id '
        'WHERE r.competition_id = ? AND (l.lap_number < 1 OR l.lap_number > r.laps_total)',
        (cid,)).fetchall()
    test.assertFalse(bad_laps, f'круги вне диапазона: {bad_laps}')

    bad_order = conn.execute(
        'SELECT l.race_id, l.lap_number FROM laps l '
        'JOIN races r ON r.id = l.race_id '
        'WHERE r.competition_id = ? AND l.lap_time < r.start_time', (cid,)).fetchall()
    test.assertFalse(bad_order, f'круг раньше старта: {bad_order}')

    dup_numbers = conn.execute(
        'SELECT number, COUNT(*) c FROM participants '
        'WHERE competition_id = ? AND number IS NOT NULL GROUP BY number HAVING c > 1',
        (cid,)).fetchall()
    test.assertFalse(dup_numbers, f'дубли номеров: {dup_numbers}')

    dup_tags = conn.execute(
        'SELECT tag, COUNT(*) c FROM bib_tags WHERE competition_id = ? '
        'GROUP BY tag HAVING c > 1', (cid,)).fetchall()
    test.assertFalse(dup_tags, f'дубли меток: {dup_tags}')

    bad_hp = conn.execute(
        'SELECT hp.heat_id, hp.participant_id FROM heat_participants hp '
        'JOIN heats h ON h.id = hp.heat_id '
        'LEFT JOIN participants p ON p.id = hp.participant_id '
        'WHERE h.competition_id = ? AND p.id IS NULL', (cid,)).fetchall()
    test.assertFalse(bad_hp, f'heat_participants без участника: {bad_hp}')

    bad_status = conn.execute(
        "SELECT id, status FROM races WHERE competition_id = ? "
        "AND status NOT IN ('running', 'ok', 'dnf', 'dns', 'lapped')", (cid,)).fetchall()
    test.assertFalse(bad_status, f'неизвестные статусы заездов: {bad_status}')

    running_after_finish = conn.execute(
        "SELECT r.id FROM races r JOIN heats h ON h.id = r.heat_id "
        "WHERE r.competition_id = ? AND h.status = 'finished' AND r.status = 'running'",
        (cid,)).fetchall()
    test.assertFalse(running_after_finish, f'бегущие заезды в завершённом старте: {running_after_finish}')
