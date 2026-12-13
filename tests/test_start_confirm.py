# -*- coding: utf-8 -*-
"""Запуск старта: подтверждение, счётчик участников, спойлер и embed-ссылка.

A3: «▶ СТАРТ» не должен запускать группу одним случайным тапом.
B11: спойлер «Добавить участника» сохраняет открытое состояние при
автообновлении списка (data-detail-key).
Плюс: в APK (embed) «Протокол старта» открывается в том же окне.
"""
import re

from tests.support import ChronoTestCase


def _form_tags(html, hid):
    """Теги <form>, ведущие на запуск старта hid."""
    needle = f'/heats/{hid}/start"'
    return [tag for tag in re.findall(r'<form\b[^>]*>', html) if needle in tag]


def _startlist_anchor(html):
    tags = re.findall(r'<a\b[^>]*heat-startlist[^>]*>', html)
    return tags[0] if tags else ''


class StartConfirmTest(ChronoTestCase):
    def _mass_heat(self, riders=4, dns=1):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        pids = [self.add_participant(i + 1, f'Гонщик {i + 1}', cat) for i in range(riders)]
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, pids[:-dns] if dns else pids)
        with self.conn:
            for pid in pids[-dns:]:
                self.conn.execute(
                    "INSERT INTO heat_participants (heat_id, participant_id, status) VALUES (?, ?, 'dns')",
                    (hid, pid))
            self.conn.execute('UPDATE heats SET name = ? WHERE id = ?', ('Групповой старт', hid))
        return hid

    def test_mass_start_form_asks_confirmation_with_count(self):
        hid = self._mass_heat(riders=4, dns=1)
        html = self.client.get('/races').get_data(as_text=True)
        forms = _form_tags(html, hid)
        self.assertEqual(len(forms), 1, forms)
        form = forms[0]
        self.assertIn('data-confirm-submit="', form)
        self.assertIn('data-confirm-ok="Старт"', form)
        self.assertIn('data-confirm-title=', form)
        # название старта и число тех, кто реально уйдёт на дистанцию (DNS не в счёт)
        self.assertIn('Групповой старт', form)
        self.assertIn('Все активные участники стартуют одновременно', form)
        self.assertIn('3 чел', form)
        self.assertNotIn('4 чел', form)
        # запрос нельзя отправить дважды: форму обрабатывает скрипт блокировки
        self.assertIn('heat-start-form', form)
        self.assertIn('Запускаем…', html)

    def test_mass_start_without_name_shows_heat_number(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        p1 = self.add_participant(1, 'Гонщик 1', cat)
        hid = self.add_heat(2, 'mass')
        self.add_to_heat(hid, [p1])
        form = _form_tags(self.client.get('/races').get_data(as_text=True), hid)[0]
        self.assertIn('старт №2', form)
        self.assertIn('1 чел', form)

    def test_itt_start_form_asks_confirmation_with_interval(self):
        hid, p1, p2 = self.itt_heat(laps=(2, 3))
        html = self.client.get('/races').get_data(as_text=True)
        forms = _form_tags(html, hid)
        self.assertEqual(len(forms), 1, forms)
        form = forms[0]
        self.assertIn('data-confirm-submit="', form)
        self.assertIn('data-confirm-ok="Старт"', form)
        self.assertIn('Участники стартуют по очереди', form)
        self.assertRegex(form, r'интервал \d+ с')
        self.assertIn('Участников: 2', form)
        self.assertIn('heat-start-form', form)

    def test_itt_start_confirm_uses_configured_interval(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        from chrono.settings import _itt_interval
        form = _form_tags(self.client.get('/races').get_data(as_text=True), hid)[0]
        self.assertIn(f'интервал {_itt_interval()} с', form)

    def test_start_block_only_for_own_confirm_dialog(self):
        """Отмена START + подтверждение DNS не должны оставить кнопку START серой.

        Диалог подтверждения общий (base.html): удаление, DNS, завершение.
        Поэтому блокировка срабатывает только если текст открытого диалога
        совпадает с data-confirm-submit своей формы, а закрытие диалога снимает
        ожидание. Полный сценарий (тап START / «Отмена» / тап DNS / OK) —
        браузерный, его проверяет ручной прогон и e2e; здесь фиксируем логику
        в разметке.
        """
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn("shown !== pending.getAttribute('data-confirm-submit')", html)
        self.assertIn("attributeFilter: ['hidden']", html)
        # перехват embed-ссылки через JS удалён: навигацию решает сервер
        self.assertNotIn('heat-startlist[target]', html)


class AddParticipantDetailsTest(ChronoTestCase):
    def test_add_participant_details_keeps_open_state(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        html = self.client.get('/races').get_data(as_text=True)
        self.assertIn('class="heat-add-participant" data-detail-key="add-participant"', html)
        # ключ уникален в пределах карточки старта
        card = html.split(f'data-hid="{hid}"', 1)[1]
        card = card.split('class="heat-card', 1)[0]
        self.assertEqual(card.count('data-detail-key="add-participant"'), 1)

    def test_detail_keys_are_not_duplicated(self):
        hid, p1, p2 = self.itt_heat(laps=(1, 1))
        html = self.client.get('/races').get_data(as_text=True)
        # только настоящие ключи разметки (в скриптах races.html есть строка-шаблон)
        keys = re.findall(r'data-detail-key="([\w-]+)"', html)
        self.assertIn('add-participant', keys)
        self.assertEqual(len(keys), len(set(keys)), keys)


class StartlistEmbedLinkTest(ChronoTestCase):
    def _heat(self):
        self.login_admin()
        self.set_format('mass')
        cat = self.add_category('Массовая', 1, 1)
        p1 = self.add_participant(1, 'Гонщик 1', cat)
        hid = self.add_heat(1, 'mass')
        self.add_to_heat(hid, [p1])
        return hid

    def test_embed_link_opens_in_same_window(self):
        hid = self._heat()
        html = self.client.get('/races?embed=1').get_data(as_text=True)
        anchor = _startlist_anchor(html)
        self.assertTrue(anchor, 'ссылка на протокол не найдена')
        self.assertNotIn('target="_blank"', anchor)
        self.assertIn(f'/heats/{hid}/startlist?embed=1', anchor)

    def test_normal_link_still_opens_new_tab(self):
        hid = self._heat()
        html = self.client.get('/races').get_data(as_text=True)
        anchor = _startlist_anchor(html)
        self.assertTrue(anchor, 'ссылка на протокол не найдена')
        self.assertIn('target="_blank"', anchor)
        self.assertIn('rel="noopener"', anchor)

    def test_embed_startlist_page_renders(self):
        hid = self._heat()
        resp = self.client.get(f'/heats/{hid}/startlist?embed=1')
        self.assertEqual(resp.status_code, 200)

    def test_embed_autorefresh_fragment_has_no_new_tab(self):
        """Фрагмент автообновления тоже должен приходить без target="_blank"."""
        hid = self._heat()
        fragment = self.client.get('/races/data?embed=1').get_data(as_text=True)
        anchor = _startlist_anchor(fragment)
        self.assertTrue(anchor, 'ссылка на протокол не найдена во фрагменте')
        self.assertNotIn('target="_blank"', anchor)
        self.assertIn(f'/heats/{hid}/startlist?embed=1', anchor)
        self.assertNotIn('heat-startlist[target]', fragment)

    def test_autorefresh_fragment_without_embed_keeps_new_tab(self):
        hid = self._heat()
        fragment = self.client.get('/races/data').get_data(as_text=True)
        anchor = _startlist_anchor(fragment)
        self.assertTrue(anchor, 'ссылка на протокол не найдена во фрагменте')
        self.assertIn('target="_blank"', anchor)
