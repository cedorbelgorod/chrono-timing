# -*- coding: utf-8 -*-
"""Качество данных: слияние дублей участников и импорт с отчётом/откатом (C6, C7)."""
import io

from openpyxl import Workbook

from tests.support import ChronoTestCase


def _book(headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.read()


class ParticipantMergeTest(ChronoTestCase):
    """C6: bulk-слияние переносит заезды и не теряет результаты."""

    def _race(self, pid, hid, status='running', finish=None, laps_total=1):
        with self.conn:
            cur = self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, laps_total, '
                'planned_laps, start_time, finish_time, status) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (pid, self.comp['id'], hid, laps_total, laps_total,
                 '2026-12-13T10:00:00', finish, status))
        return cur.lastrowid

    def _lap(self, race_id, number):
        with self.conn:
            self.conn.execute(
                'INSERT INTO laps (race_id, lap_number, lap_time) VALUES (?, ?, ?)',
                (race_id, number, '2026-12-13T10:0%d:00' % number))

    def _merge(self, pids, keep=None):
        data = {'pid': [str(pid) for pid in pids], 'bulk': 'merge'}
        if keep is not None:
            data['bulk_keep'] = str(keep)
        return self.client.post(
            f'/competitions/{self.comp["id"]}/participants/bulk', data=data)

    def test_merge_moves_races_from_other_heats(self):
        self.login_admin()
        cat = self.add_category('Категория', 2, 1)
        keep = self.add_participant(10, 'Дубль Иван', cat)
        drop = self.add_participant(11, 'Дубль Иван', cat)
        h1 = self.add_heat(1)
        h2 = self.add_heat(2)
        self.add_to_heat(h1, [keep])
        self.add_to_heat(h2, [drop])
        race_keep = self._race(keep, h1)
        race_drop = self._race(drop, h2, status='ok', finish='2026-12-13T10:05:00', laps_total=2)
        self._lap(race_keep, 1)
        self._lap(race_drop, 1)
        self._lap(race_drop, 2)

        resp = self._merge([keep, drop])
        self.assertIn(resp.status_code, (200, 302))

        # дубль удалён, но оба заезда остались за оставляемой записью
        rows = self.conn.execute(
            'SELECT * FROM races WHERE participant_id = ? ORDER BY id', (keep,)).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM participants WHERE id = ?',
                              (drop,)).fetchone()[0], 0)
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM heat_participants WHERE participant_id = ?',
                              (keep,)).fetchone()[0], 2)
        # круги не потеряны: у перенесённого заезда оба круга
        moved_laps = self.conn.execute(
            'SELECT COUNT(*) FROM laps WHERE race_id = ?', (race_drop,)).fetchone()[0]
        self.assertEqual(moved_laps, 2)
        self.assertEqual(
            self.conn.execute('SELECT participant_id FROM races WHERE id = ?',
                              (race_drop,)).fetchone()[0], keep)

    def test_merge_same_heat_keeps_finish_and_laps(self):
        self.login_admin()
        cat = self.add_category('Категория', 2, 1)
        keep = self.add_participant(10, 'Дубль Пётр', cat)
        drop = self.add_participant(11, 'Дубль Пётр', cat)
        hid = self.add_heat(1)
        self.add_to_heat(hid, [keep, drop])
        race_keep = self._race(keep, hid, status='running')
        race_drop = self._race(drop, hid, status='ok',
                               finish='2026-12-13T10:09:00', laps_total=2)
        self._lap(race_keep, 1)
        self._lap(race_drop, 1)   # конфликт номера круга — не дублируем
        self._lap(race_drop, 2)

        self._merge([keep, drop])

        rows = self.conn.execute(
            'SELECT * FROM races WHERE participant_id = ?', (keep,)).fetchall()
        self.assertEqual(len(rows), 1, 'в одном старте должен остаться один заезд')
        race = rows[0]
        self.assertEqual(race['status'], 'ok')
        self.assertEqual(race['finish_time'], '2026-12-13T10:09:00')
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM laps WHERE race_id = ?',
                              (race['id'],)).fetchone()[0], 2)
        # состав старта: одна запись, статус active сохранён
        hp = self.conn.execute(
            'SELECT * FROM heat_participants WHERE heat_id = ? AND participant_id = ?',
            (hid, keep)).fetchone()
        self.assertIsNotNone(hp)
        self.assertEqual(hp['status'], 'active')
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM heat_participants WHERE heat_id = ?',
                              (hid,)).fetchone()[0], 1)

    def test_merge_requires_two_records(self):
        self.login_admin()
        cat = self.add_category('Категория', 1, 1)
        pid = self.add_participant(10, 'Один', cat)
        self._merge([pid])
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM participants WHERE id = ?',
                              (pid,)).fetchone()[0], 1)


class ParticipantImportTest(ChronoTestCase):
    """C7: исключение строк, полный отчёт об ошибках, откат импорта."""

    def _confirm(self, data):
        return self.client.post(
            f'/competitions/{self.comp["id"]}/participants/import/confirm', data=data)

    def test_skip_checkbox_excludes_row(self):
        self.login_admin()
        resp = self._confirm({
            'row_0_rowno': '2', 'row_0_fio': 'Первый Исключённый', 'row_0_gender': 'M',
            'row_0_skip': '1',
            'row_1_rowno': '3', 'row_1_fio': 'Второй Импортированный', 'row_1_gender': 'M',
        })
        self.assertEqual(resp.status_code, 200)
        names = [r['full_name'] for r in self.conn.execute(
            'SELECT full_name FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchall()]
        self.assertEqual(names, ['Второй Импортированный'])
        html = resp.get_data(as_text=True)
        self.assertIn('отмечено «не импортировать строку»', html)

    def test_full_error_report_not_limited_to_eight(self):
        self.login_admin()
        data = {}
        for i in range(10):
            data[f'row_{i}_rowno'] = str(i + 2)
            data[f'row_{i}_fio'] = f'Ошибочный {i + 1}'
            data[f'row_{i}_gender'] = ''  # ошибка «не выбран пол» на каждой строке
        resp = self._confirm(data)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertGreaterEqual(html.count('не выбран пол'), 10)
        self.assertIn('Скачать отчёт', html)
        self.assertIn('Ошибочный 10', html)
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM participants WHERE competition_id = ?',
                              (self.comp['id'],)).fetchone()[0], 0)

    def test_undo_removes_only_rows_of_last_import(self):
        self.login_admin()
        cat = self.add_category('Категория', 1, 1)
        old = self.add_participant(1, 'Прежний Участник', cat)
        hid = self.add_heat(1)
        self.add_to_heat(hid, [old])
        with self.conn:
            self.conn.execute(
                'INSERT INTO races (participant_id, competition_id, heat_id, start_time, status) '
                'VALUES (?, ?, ?, ?, ?)',
                (old, self.comp['id'], hid, '2026-12-13T10:00:00', 'running'))

        resp = self._confirm({
            'row_0_rowno': '2', 'row_0_fio': 'Импорт Первый', 'row_0_gender': 'M',
            'row_1_rowno': '3', 'row_1_fio': 'Импорт Второй', 'row_1_gender': 'F',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM participants WHERE competition_id = ?',
                              (self.comp['id'],)).fetchone()[0], 3)

        undo = self.client.post(
            f'/competitions/{self.comp["id"]}/participants/import/undo')
        self.assertIn(undo.status_code, (200, 302))

        names = [r['full_name'] for r in self.conn.execute(
            'SELECT full_name FROM participants WHERE competition_id = ?',
            (self.comp['id'],)).fetchall()]
        self.assertEqual(names, ['Прежний Участник'])
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) FROM races WHERE participant_id = ?',
                              (old,)).fetchone()[0], 1)

    def test_undo_without_batch_is_safe(self):
        self.login_admin()
        resp = self.client.post(
            f'/competitions/{self.comp["id"]}/participants/import/undo')
        self.assertIn(resp.status_code, (200, 302))


class CategoryImportPreviewTest(ChronoTestCase):
    """C7.4: предпросмотр категорий редактируемый."""

    def _upload(self):
        data = _book(['Название', 'Кругов', 'Пол', 'Возраст'],
                     [['Новая категория', 2, 'М', '6-9']])
        return self.client.post(
            f'/competitions/{self.comp["id"]}/categories/import',
            data={'file': (io.BytesIO(data), 'cats.xlsx')},
            content_type='multipart/form-data')

    def test_preview_has_editable_name(self):
        self.login_admin()
        resp = self._upload()
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('name="row_2_name"', html)
        self.assertIn('value="Новая категория"', html)

    def test_confirm_uses_edited_values(self):
        self.login_admin()
        self._upload()
        resp = self.client.post(
            f'/competitions/{self.comp["id"]}/categories/import/confirm',
            data={'row_2_name': 'Исправленная категория', 'row_2_laps': '3',
                  'row_2_gender': 'F', 'row_2_age_range': '10-12'})
        self.assertIn(resp.status_code, (200, 302))
        cat = self.conn.execute(
            'SELECT * FROM categories WHERE competition_id = ? AND name = ?',
            (self.comp['id'], 'Исправленная категория')).fetchone()
        self.assertIsNotNone(cat)
        self.assertEqual(cat['laps_total'], 3)
        self.assertEqual(cat['gender'], 'F')
