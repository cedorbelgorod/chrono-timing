@echo off
cd /d "%~dp0"
setlocal

if not exist ".venv\Scripts\python.exe" (
    where python >nul 2>&1
    if errorlevel 1 (
        echo Python не найден в PATH.
        echo Установите Python 3.9 или новее и включите "Add Python to PATH".
        pause
        exit /b 1
    )
    echo Создаю виртуальное окружение...
    python -m venv .venv
)

echo Активирую окружение...
call .venv\Scripts\activate.bat

rem Базовые пакеты проверяем по импорту: если всё на месте, pip не запускается.
python -c "import flask, openpyxl" >nul 2>&1
if errorlevel 1 (
    echo Устанавливаю зависимости...
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Полная установка не удалась, ставлю базовые пакеты.
        python -m pip install Flask openpyxl
    )
)

rem QR-коды для публичной страницы результатов.
python -c "import qrcode" >nul 2>&1
if errorlevel 1 (
    echo Устанавливаю qrcode...
    python -m pip install "qrcode>=8.0"
)

rem Протокол в PDF.
python -c "import reportlab" >nul 2>&1
if errorlevel 1 (
    echo Устанавливаю reportlab...
    python -m pip install "reportlab>=4.0"
)

echo Запускаю приложение...
python app.py

pause
endlocal
