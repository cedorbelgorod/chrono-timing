# Браузерные E2E-тесты (Playwright)

Проверяют то, чего не видят обычные тесты Flask:

- реальную вёрстку `/manage` в браузере;
- отсутствие горизонтального скролла;
- работу JS: переключение роли, меню «⋯», раскрытие секций;
- видимость панели «Быстрый обмен» только в локальной роли.

## Установка

```powershell
pip install -r requirements-e2e.txt
python -m playwright install chromium
```

Если Chrome уже установлен, можно указать его явно:

```powershell
$env:CHRONO_CHROME = "C:\Program Files\Google\Chrome\Application\chrome.exe"
```

## Запуск

```powershell
python -m pytest tests/e2e -q
```

Тест сам поднимает отдельный экземпляр приложения на свободном порту с временными
данными в `.e2e-data` и не трогает рабочую базу.

Без установленного Playwright тесты помечаются `skipped` и не мешают обычному
прогону `python -m pytest tests -q`.
