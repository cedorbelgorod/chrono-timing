# -*- coding: utf-8 -*-
"""Хронометраж — точка входа.

Здесь только сборка Flask-приложения: конфигурация, хуки и регистрация
маршрутов. Логика живёт в пакете `chrono/` (см. README, «Структура проекта»).

Запуск: `python app.py` (сервер — `chrono/server.py`).
"""
import gzip
import logging
import os
import time
import secrets
import sys
from datetime import timedelta

from flask import Flask, g, request

# На Windows консоль/pipe может быть в cp1252 — эмодзи в print() не должны
# ронять запуск приложения. Принудительно используем UTF-8 с заменой символов.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError):
        pass

from chrono.auth import SESSION_DAYS, require_auth_hook
from chrono.catalog import inject_competition_hook
from chrono.db import DATA_DIR, LOG_DIR
from chrono.version import VERSION

# каталог логов нужен до настройки логгеров (иначе первые записи теряются)
os.makedirs(LOG_DIR, exist_ok=True)

from chrono.logging_setup import (  # noqa: E402  (после создания каталога логов)
    handle_exception_hook, log_request_hook,
)
from chrono.views import (  # noqa: E402
    auth as auth_views, catalog as catalog_views, checkpoints as checkpoints_views,
    manage as manage_views, manual as manual_views, public as public_views,
    offline as offline_views, penalties as penalties_views,
    integration as integration_views,
    laps as laps_views, races as races_views, registration as registration_views,
    results as results_views, distances as distances_views, sync as sync_views, update as update_views,
    users as users_views,
)

app = Flask(__name__)

# ---- секретный ключ сессий ----
# Ключ должен переживать рестарты: иначе все cookie разом становятся
# невалидными и судья посреди гонки попадает на страницу входа.
# Приоритет — переменная окружения; иначе файл в каталоге данных (рядом с БД),
# чтобы он попадал в тот же том Docker (/data) и переживал пересоздание контейнера.
SECRET_KEY_FILENAME = '.chrono_secret_key'


def _read_secret_key(path):
    """Ключ из файла; None, если файла нет, он пуст или не читается."""
    try:
        with open(path, encoding='utf-8') as f:
            key = f.read().strip()
    except (OSError, ValueError):
        return None
    return key or None


def _write_secret_key(path, key):
    """Атомарно пишет ключ, сразу с правами 0600. True при успехе."""
    tmp = path + '.tmp'
    try:
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        # O_CREAT с режимом 0600 — файл не бывает доступен другим даже мгновение.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(key + '\n')
        os.replace(tmp, path)
    except (OSError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    try:
        # POSIX — только владелец; на Windows chmod ограничен, это не ошибка.
        os.chmod(path, 0o600)
    except OSError:
        pass
    return True


def _resolve_secret_key(data_dir=None, environ=None):
    """Ключ сессий: env → файл в каталоге данных → новый (сохранённый) → временный.

    data_dir/environ можно передать явно — так тесты не трогают рабочие данные.
    Сам ключ никогда не печатается: только путь к файлу и предупреждения.
    """
    env = os.environ if environ is None else environ
    env_key = env.get('CHRONO_SECRET_KEY')
    if env_key and env_key.strip():
        return env_key  # значение из окружения используем как есть

    path = os.path.join(data_dir or DATA_DIR, SECRET_KEY_FILENAME)
    key = _read_secret_key(path)
    if key:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        print(f'🔑 Ключ сессий загружен из файла {path}', flush=True)
        return key

    if os.path.exists(path):
        print(f'⚠  Файл ключа {path} не читается, пуст или повреждён — используется '
              'временный ключ (сессии сбросятся при перезапуске).', flush=True)
        return secrets.token_hex(32)

    key = secrets.token_hex(32)
    if _write_secret_key(path, key):
        print(f'🔑 Ключ сессий создан и сохранён в файле {path}', flush=True)
    else:
        print(f'⚠  Не удалось сохранить ключ сессий в {path} — используется временный '
              'ключ (сессии сбросятся при перезапуске). Задайте CHRONO_SECRET_KEY.', flush=True)
    return key


app.secret_key = _resolve_secret_key()

# ---- сессии и cookies ----
app.permanent_session_lifetime = timedelta(days=SESSION_DAYS)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
)

# ---- за обратным прокси (Caddy) доверяем X-Forwarded-*, чтобы ссылки были https:// ----
if os.environ.get('CHRONO_PROXY') == '1':
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

logging.getLogger('werkzeug').setLevel(logging.WARNING)
logging.getLogger('werkzeug').propagate = False


# ======================= ХУКИ =======================
# Проверка доступа, журнал запросов, обработчик ошибок и контекст шаблонов —
# тела вынесены в chrono.auth / chrono.logging_setup / chrono.catalog.

@app.before_request
def _start_request_timer():
    g._started_at = time.perf_counter()


@app.before_request
def _require_auth():
    return require_auth_hook()


@app.after_request
def _log_request(response):
    return log_request_hook(response)


@app.after_request
def _cache_headers(response):
    # динамические страницы не кэшируем, чтобы WebView не показывал чужую/старую сессию
    if response.mimetype == 'text/html' and not response.headers.get('Cache-Control'):
        response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


@app.after_request
def _gzip_response(response):
    """Сжимаем крупные HTML/JSON: результаты весят сотни килобайт."""
    if (response.status_code != 200 or response.direct_passthrough
            or response.mimetype not in ('text/html', 'application/json',
                                         'application/javascript', 'image/svg+xml')):
        return response
    if 'gzip' not in (request.accept_encodings or ''):
        return response
    if response.headers.get('Content-Encoding'):
        return response
    try:
        data = response.get_data()
    except Exception:
        return response
    if len(data) < 1024:
        return response
    packed = gzip.compress(data, compresslevel=5)
    if len(packed) >= len(data):
        return response
    response.set_data(packed)
    response.headers['Content-Encoding'] = 'gzip'
    response.headers['Vary'] = 'Accept-Encoding'
    response.headers['Content-Length'] = str(len(packed))
    return response


@app.errorhandler(Exception)
def _handle_exception(e):
    return handle_exception_hook(e)


@app.context_processor
def _inject_competition():
    return inject_competition_hook()


@app.context_processor
def _inject_ui_version():
    # E4: версия для cache-busting вынесенных каркасных CSS/JS (?v=...).
    return {'ui_version': VERSION}


# ======================= МАРШРУТЫ =======================
# Каждый модуль в chrono/views/ отдаёт RULES: (правило, эндпоинт, функция, методы).
# Имена эндпоинтов сохраняем прежними — на них завязаны url_for() в шаблонах.

_VIEW_MODULES = (
    auth_views, manage_views, users_views, registration_views, catalog_views, checkpoints_views, laps_views,
    distances_views, races_views, results_views, manual_views, public_views, penalties_views,
    offline_views, update_views, sync_views, integration_views,
)
for _views in _VIEW_MODULES:
    for _rule, _endpoint, _view, _methods in _views.RULES:
        app.add_url_rule(_rule, _endpoint, _view, methods=_methods)


# ======================= СОВМЕСТИМОСТЬ =======================
# Исторические имена модуля `app`: ими пользуются тесты и внешние скрипты.
# Новый код должен импортировать из chrono.* напрямую.
from chrono.db import (  # noqa: E402,F401
    COMPS_DIR, _comp_db_path, _connect, _create_competition_db, _ensure_registry,
    _registry_load, _registry_save, _rel_db_path, init_db,
)
from chrono.settings import _settings_cache, _settings_lock  # noqa: E402,F401
from chrono.timing import _build_results_detail, _start_heat  # noqa: E402,F401


if __name__ == '__main__':
    from chrono.server import run
    run(app)
