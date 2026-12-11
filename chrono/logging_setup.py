# -*- coding: utf-8 -*-
"""Логгеры в файлы, журнал запросов и обработчик необработанных ошибок."""
import logging, os, time
from logging.handlers import RotatingFileHandler
from chrono.db import (LOG_DIR)

def _make_file_logger(name, filename, fmt='%(asctime)s %(message)s', level=logging.INFO, max_bytes=5*1024*1024, backup_count=3):
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        try:
            h = RotatingFileHandler(filename, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
            h.setFormatter(logging.Formatter(fmt))
            logger.addHandler(h)
        except Exception:
            pass
    return logger

_access_logger = _make_file_logger('access', os.path.join(LOG_DIR, 'access.log'), fmt='%(message)s')

_app_logger = _make_file_logger('chrono', os.path.join(LOG_DIR, 'app.log'), fmt='%(asctime)s %(levelname)s %(message)s')

_swrfid_logger = _make_file_logger('swrfid', os.path.join(LOG_DIR, 'swrfid.log'), fmt='%(asctime)s %(message)s')

# отдельный ротируемый лог необработанных ошибок: не растёт бесконечно
_error_logger = _make_file_logger('chrono.errors', os.path.join(LOG_DIR, 'error_trace.log'),
                                  fmt='%(message)s', max_bytes=2 * 1024 * 1024, backup_count=3)

_NOISY_PATHS = {'/manual/active', '/auto/detail_rows', '/auto/log', '/results/details', '/finish-screen/data'}


from flask import g, request
from datetime import datetime

def log_request_hook(response):
    if request.path in _NOISY_PATHS or (response.status_code == 404 and request.path == '/favicon.ico'):
        return response
    started = getattr(g, '_started_at', None)
    elapsed = (time.perf_counter() - started) if started else None
    if elapsed is not None:
        response.headers['X-Response-Time'] = f'{elapsed * 1000:.1f}ms'
    try:
        suffix = f' {elapsed * 1000:.1f}ms' if elapsed is not None else ''
        _access_logger.info(f'{datetime.now().isoformat()} {request.method} {request.path} -> {response.status_code}{suffix}')
        if elapsed is not None and elapsed > 0.5:
            _access_logger.warning('SLOW %s %s %.1fms', request.method, request.path, elapsed * 1000)
    except Exception:
        pass
    return response


import traceback
from werkzeug.exceptions import HTTPException

def handle_exception_hook(e):
    if isinstance(e, HTTPException):
        return e
    tb = traceback.format_exc()
    try:
        _error_logger.error('\n===== %s %s %s =====\n%s',
                            datetime.now().isoformat(), request.method, request.path, tb)
    except Exception:
        pass
    _app_logger.error('Unhandled exception on %s %s', request.method, request.path, exc_info=e)
    return ('Внутренняя ошибка сервера. Подробности в файле log/error_trace.log', 500)
