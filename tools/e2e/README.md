# E2E test -> local -> test

Быстрый запуск полного прогона без прямых правок SQLite.

## Файлы

- `../../docs/ПОЛНЫЙ-ПРОГОН-РУКОВОДСТВО.md` — полное описание и ограничения;
- `full_run.example.json` — данные 24 участников, 6 категорий, 3 стартов;
- `full_cycle.py` — HTTP-сценарий;
- `start_env.ps1` — локальный сервер + 2 GPU-эмулятора;
- `install_apk.ps1` — пересборка и установка APK;
- `stop_env.ps1` — остановка.

## 1. Окружение

```powershell
cd <project>
powershell -ExecutionPolicy Bypass -File tools\e2e\start_env.ps1
powershell -ExecutionPolicy Bypass -File tools\e2e\install_apk.ps1
```

Проверить:

```powershell
adb devices
# emulator-5558 device
# emulator-5560 device
```

## 2. Test: создать соревнование и данные

```powershell
python tools\e2e\full_cycle.py setup-test
```

Скрипт создаёт:

- соревнование;
- 2 круга;
- 6 категорий;
- 3 отсечки;
- судей;
- 24 участника (через форму администратора);
- 3 старта без запуска;
- рейтинг `velokross-season-2026`.

Реальный slug сохраняется в `tools\e2e\.last_run.json`.

**Саморегистрация:** скрипт добавляет всех через админку для повторяемости.
Для проверки self-reg отдельно используйте 5 заявок, паузу 5 минут и ещё 1–5.
Лимит: 5/300 секунд на IP.

## 3. Test → local

```powershell
python tools\e2e\full_cycle.py pull-local
```

Проверить локально: 24 участника, 3 старта, 6 категорий, известные ФИО, рейтинг.

## 4. Старты local

```powershell
python tools\e2e\full_cycle.py start-local
```

3 старта с интервалом 30 секунд.

## 5. Отметки local

```powershell
python tools\e2e\full_cycle.py mark-local
```

Массовые отметки через браузерную сессию. Для нативного теста:

- 5558 — point1;
- 5560 — point2;
- APK: сервер `http://127.0.0.1:5002`, `adb reverse`;
- после входа очистить старые конфликты кнопкой «Очистить конфликты».

## 6. Local → test

```powershell
python tools\e2e\full_cycle.py push-local
```

Ожидаемый ответ: «БД принята сервером».

## 7. Проверка

```powershell
python tools\e2e\full_cycle.py verify
```

Проверить вручную:

- 3 времени старта;
- 6 блоков отсечек;
- 21 финиш, 2 DNF, 1 DNS;
- результаты без скрытых выбросов;
- APK/офлайн без конфликтов.

## Ограничения

- скрипт не заменяет проверку APK: вход и point-выбор нужно делать вручную;
- self-reg rate limit;
- после push локальная копия read-only;
- после push test-соревнование read-only;
- для следующего прогона — новое соревнование и новый каталог local;
- 2 эмулятора максимум, `-gpu host`;
- нет прямых SQL-запросов и копирования `.db`.

## Что сказать для запуска

> Запусти полный прогон по docs/ПОЛНЫЙ-ПРОГОН-РУКОВОДСТВО.md: test → local → test, 24 участника, 3 старта, 2 GPU-эмулятора, без прямых правок БД.
