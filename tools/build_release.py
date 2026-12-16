# -*- coding: utf-8 -*-
"""Сборка пакетов установки/обновления для hrono.cedor.ru.

Запуск: python tools/build_release.py
Результат: static/releases/chrono-windows-<ver>.zip,
           static/releases/chrono-docker-<ver>.tar.gz,
           static/releases/latest.json
"""
import hashlib
import json
import os
import shutil
import tarfile
import zipfile
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chrono.version import VERSION
OUT = ROOT / 'static' / 'releases'
BASE_URL = 'https://hrono.cedor.ru/releases'

DIRS = ['chrono', 'templates', 'static']
FILES = [
    'app.py', 'requirements.txt', 'requirements-docker.txt', 'Dockerfile',
    'docker-compose.yml', 'docker-compose.hrono.example.yml', '.env.example',
    'start.bat', 'README.md', 'DOCKER.md', 'pytest.ini', 'pyproject.toml',
]

NOTES = ('1.8.23: git синхронизирован с фактическим деревом — удалены оставшиеся в репозитории мёртвые файлы RFID/«Авто»/«Этапы» и устаревшие тесты страницы «Этапы» (заменена «Дистанциями» в 1.8.21); CI unit-and-scenarios снова зелёный; функциональность не менялась. '
         '1.8.22: фиксы дистанций — хаб этап k/N по дистанции участника, Excel пол W→Ж, протокол КРУГОВ=сумма дистанции; чистка демо-дистанций. '
         '1.8.21: именованные дистанции («Женщины любители», «Мужчины», «Эстафеты»…): страница «Дистанции» '
         'после «Круги», категория (tri) присваивает дистанцию вместо круга; старт/итоги/протокол/график '
         'по дистанции категории; разные категории в одном старте — разные наборы этапов; backfill legacy. '
         '1.8.20: терминология Круг/Этап/Дистанция: круги (справочник) мульти-видовые (sports), '
         'новая страница «Этапы» после «Круги» (этап = круг × кругов + транзит, матрица категории×этап), '
         'категория триатлона = дистанция из этапов; настройки только вид+транзит; single без изменений. '
         '1.8.19: модель триатлона перенесена на соревнование: вид single/triathlon отдельно от format(mass/itt), '
         'этапы+матрица — шаблон на соревновании, старты наследуют; этапы 2+ всегда непрерывные '
         '(mass для 2+ убран); backfill существующих tri-стартов в шаблон. '
         '1.8.18: десктоп-строка триатлона в хронометраже — кнопки этапа/транзита на второй строке, '
         'имя/этап/круги на первой (не сжимаются); отмена/DNF за «⋮»; обычные старты однострочные. '
         '1.8.17: фикс строки активного участника на десктопе в хронометраже — действия (этап/отмена/DNF) '
         'свёрнуты за «⋮», имя/этап/круги больше не сжимаются до нуля; на мобильном действия видимы. '
         '1.8.16: фикс обрезки выпадающего меню «⋮» карточек соревнований на /manage '
         '(.card--open overflow:visible). '
         '1.8.15: триатлон (мультиэтапные старты): 2–5 этапов (бег/лыжи/ролики/плавание/велосипед/другое), '
         'матрица кругов категория×этап, транзит record/skip (вход авто, выход судья; skip не в итоге), '
         'auto_next_start и start_mode per-этап, тайминг этапов+транзит, итоги/места/протокол/Excel/график/'
         'табло по этапам, кэш-инвалидация по race_stages; single-старты без изменений. '
         '1.8.14: страницы обновления/загрузок — вне интерфейса соревнования: минимальная шапка '
         '(логотип+роль+«← Назад»), без соревновательного меню и бургера. '
         '1.8.13: фикс service worker — версионированные ассеты (?v=) network-first, старый прекэш '
         'CSS/JS не «застревает» после релиза (бургер/шапка/тема); CACHE_NAME v3. '
         '1.8.12: полное единообразие дизайна/удобства (спринты A–D): .page-head на всех admin-страницах, '
         'единый .badge/кнопки/токены, убраны плашки автосохранения и постоянные подсказки, мобильная шапка '
         'в одну строку + шторка, тач-цели 44px, iOS-поля 16px, мини-навигация и видимая отмена в хронометраже, '
         'публичный каркас с тёмной темой/safe-area/«← Соревнование», результаты-карточки на мобиле, '
         'standalone-страницы на общих токенах, шкала типографики, единый .tw без двойного скролла, empty-CTA. '
         '1.8.11: оптимизация — PERF-08/09 (убраны N+1 штрафов/отсечек/шапки, пакетные загрузки, '
         'индексы; запросов results 61→7, chart 112→10; отчёт профилирования), E4-perf (каркас CSS/JS '
         'вынесен в кэшируемые static/chrono-ui.* с версионированием, base.html −84%), E4-minor '
         '(полная переинициализация графика при live-смене цели). '
         '1.8.10: страница обновления — уровня сервера (без контекста соревнования и без блокировки '
         '«только чтение»); обновление на Pi/Linux надёжно перезапускает сервис (systemctl/sudo -n/'
         'SIGHUP gunicorn) и проверяет, что сервис отдаёт НОВУЮ версию, иначе сообщает о ручной '
         'перезагрузке; UI опрашивает статус и для source-режима. '
         '1.8.9: полностью удалён RFID-функционал прямого ридера (SWRFID-листенер, страницы «Авто», '
         'привязка меток bib_tags, автоотметки auto_laps, RFID-колонка импорта и индикаторы). '
         'Данные ридера приходят через интеграцию (приём по номеру, журнал) — она сохранена. '
         'Старые таблицы bib_tags/auto_laps в БД не дропаются. '
         '1.8.8: правка кругов категории после финиша пересчитывает завершённые старты '
         '(финиш/места/отставание), явные DNF/DNS сохраняются — устранён рассинхрон, из-за которого '
         'финишировавшие числились DNF/lapped. '
         '1.8.7: тёмная тема — «Ссылки» и сквозная зачистка admin-экранов (интеграция, автохронометраж, '
         'метки, заявки, регистрация, пользователи, протокол старта, табло разделки): хардкод-светлые '
         'фоны/тексты/рамки на токенах темы; QR и печать остаются белыми. '
         '1.8.6: протокол в тёмной теме — карточка данных и бланк на токенах темы (не белые острова), '
         'печать остаётся бумажной (белый фон, тёмный текст). '
         '1.8.5: исправлена плашка «без старта» — после финиша участников она больше не висит '
         '(счётчик учитывает членство в любом старте, включая finished). '
         '1.8.4: поиск/город/команда участников в SQL (Unicode lower/NOCASE для кириллицы), '
         'live-фильтры участников без перезагрузки с сохранением URL и скролла. Включает 1.8.3. '
         '1.8.3: судья на старте (телефон) и подготовка к старту (ПК). '
         'Групповой старт: DNS после выстрела (DNS≠DNF), отсчёт до планового времени, '
         'подтверждение массового старта, стрелки порядка на тач, тач-цели 44px, wake lock и вибро, '
         'индикатор связи и блокировка старта при устаревших данных. '
         'Подготовка: конвейер выдачи номеров, честная готовность к старту, непрерывное добавление, '
         'пагинация участников. Протокол без сброса скролла. Постоянный ключ сессий, '
         'закрыта публичная правка кругов, рабочий PWA/service worker. APK 1.17: не выбрасывает '
         'на настройку сервера при обрыве, открыты старты/протокол. Счётчик «В журнале» реальный. '
         'Полировка: слияние дублей, импорт с исключением строк/отчётом/откатом, разделение группы '
         'на два старта (протокол категории объединяет оба), широкая раскладка и live-фильтры, '
         'десктопные панели хронометража, имя/роль в мобильной шапке, nav по роли, aria.')


def iter_files():
    for d in DIRS:
        base = ROOT / d
        for path in sorted(base.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if rel.parts[:2] == ('static', 'releases'):
                continue
            if rel.as_posix().endswith('.pyc') or '__pycache__' in rel.parts:
                continue
            if rel.name == 'chrono.apk':
                continue
            yield path, rel
    for name in FILES:
        path = ROOT / name
        if path.is_file():
            yield path, Path(name)


def add_bytes(archive, name, data):
    if isinstance(archive, zipfile.ZipFile):
        archive.writestr(name, data)
    else:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o644
        import io
        archive.addfile(info, io.BytesIO(data))


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    for old in list(OUT.glob('chrono-windows-*.zip')) + list(OUT.glob('chrono-docker-*.tar.gz')):
        old.unlink()

    extras = {
        'update.ps1': (ROOT / 'tools' / 'update-windows.ps1').read_bytes(),
        'install.sh': (ROOT / 'tools' / 'install-linux.sh').read_bytes(),
        'update.sh': (ROOT / 'tools' / 'update-linux.sh').read_bytes(),
        'backup-data.sh': (ROOT / 'tools' / 'backup-data.sh').read_bytes(),
        'check-disk.sh': (ROOT / 'tools' / 'check-disk.sh').read_bytes(),
    }

    win_name = f'chrono-windows-{VERSION}.zip'
    win_path = OUT / win_name
    with zipfile.ZipFile(win_path, 'w', zipfile.ZIP_DEFLATED) as z:
        for path, rel in iter_files():
            z.write(path, rel.as_posix())
        for name, data in extras.items():
            add_bytes(z, name, data)

    docker_name = f'chrono-docker-{VERSION}.tar.gz'
    docker_path = OUT / docker_name
    with tarfile.open(docker_path, 'w:gz') as t:
        for path, rel in iter_files():
            t.add(path, arcname=rel.as_posix())
        for name, data in extras.items():
            add_bytes(t, name, data)

    def info(path):
        data = path.read_bytes()
        return {
            'url': f'{BASE_URL}/{path.name}',
            'sha256': hashlib.sha256(data).hexdigest(),
            'size': len(data),
        }

    manifest = {
        'version': VERSION,
        'date': date.today().isoformat(),
        'notes': NOTES,
        'windows': info(win_path),
        'docker': info(docker_path),
    }
    (OUT / 'latest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('Windows:', win_path, win_path.stat().st_size)
    print('Docker :', docker_path, docker_path.stat().st_size)
    print('Manifest:', OUT / 'latest.json')


if __name__ == '__main__':
    build()
