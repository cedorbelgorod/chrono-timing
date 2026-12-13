# Выпуск версии и обновления

## Правило

Обычные исправления **не меняют версию и не пересобирают пакеты**. Они просто
деплоятся на hrono.cedor.ru и пушятся в Git.

Пакеты для установки/обновления собираются **только по отдельной команде**
«выпускаем версию».

## Каналы версий

- **Серверная часть** — `chrono/version.py` (`VERSION`, `BUILD_DATE`).
- **Android-приложение** — `android/AndroidManifest.xml` (`versionCode` / `versionName`).
  Это независимые каналы; номера могут не совпадать.

## Выпуск серверной версии

1. Поднять версию и дату в `chrono/version.py`.
2. Обновить `NOTES` в `tools/build_release.py` (что вошло в выпуск).
3. Собрать пакеты:
   ```bash
   .venv/Scripts/python.exe tools/build_release.py
   ```
   Результат в `static/releases/`:
   - `chrono-windows-<ver>.zip`
   - `chrono-docker-<ver>.tar.gz`
   - `latest.json` (URL, SHA-256, размеры)
4. Прогнать тесты:
   ```bash
   .venv/Scripts/python.exe -m pytest tests -q
   ```
5. Выложить код и `static/releases` на **test.hrono.cedor.ru**.
6. Проверить:
   - `/downloads` — обе ссылки;
   - `/releases/latest.json` — версия и SHA;
   - `/api/update/check` — `latest` совпадает с выпуском;
   - скачать оба пакета и сверить SHA-256;
   - на тестовой машине — `update.ps1` (Windows) или `update.sh` (Linux/Docker).
7. На **Pi** и **hrono.cedor.ru** — только по отдельной явной команде пользователя. Без неё процесс завершается на тесте.
8. После выкатки на Pi или production закоммитить и запушить **тот же код** в Git (`main`). ZIP/TAR не коммитятся (`.gitignore`), `latest.json` — да.
9. Деплой на Pi/production без отдельной явной команды запрещён. Выкаченная версия не должна оставаться незакоммиченной.

## Обновление установленных копий

- **Windows:** `powershell -ExecutionPolicy Bypass -File update.ps1` в папке установки.
- **Linux/Docker:** `bash update.sh` в каталоге установки.

Оба скрипта берут `latest.json` с hrono.cedor.ru, проверяют SHA-256, заменяют код
и сохраняют данные (базы, `comps/`, логи, `.env`, локальный `docker-compose.yml`).

## Резервные копии и логи

- Бэкап баз: `tools/backup-data.sh` (по умолчанию `/opt/chrono-data/backups/`, 30 дней).
  Пример cron: `30 3 * * * root /opt/chrono/tools/backup-data.sh`.
- `error_trace.log` ротируется приложением (2 МБ × 3 архива).
- Свободное место: `tools/check-disk.sh` (порог 1024 МБ, cron 04:00, лог в
  `/opt/chrono-data/log/disk.log`); дополнительно `df -h /` и `docker system df`.

## Откат

Если новая версия не подошла:

1. вернуть предыдущий коммит и задеплоить код;
2. при необходимости собрать пакет с прежней версией или вручную подставить старый
   `latest.json`/архивы;
3. базы не откатываются автоматически — используйте бэкап из `backups/`.
