# -*- coding: utf-8 -*-
"""Роль экземпляра в синхронизации: сервер или локальная копия."""
import os

from chrono.db import _registry_load, _registry_save

DEFAULT_ROLE = 'local'
DEFAULT_REMOTE = 'https://hrono.cedor.ru'


def get_sync_role():
    try:
        reg = _registry_load()
        role = (reg.get('sync_role') or '').strip()
    except Exception:
        role = ''
    if role not in ('server', 'local'):
        role = os.environ.get('CHRONO_SYNC_ROLE', DEFAULT_ROLE)
    return role if role in ('server', 'local') else DEFAULT_ROLE


def set_sync_role(role):
    if role not in ('server', 'local'):
        role = DEFAULT_ROLE
    reg = _registry_load()
    reg['sync_role'] = role
    _registry_save(reg)
    return role


def get_remote_url():
    try:
        reg = _registry_load()
        url = (reg.get('remote_url') or '').strip().rstrip('/')
    except Exception:
        url = ''
    if not url:
        url = os.environ.get('CHRONO_REMOTE_URL', DEFAULT_REMOTE).strip().rstrip('/')
    return url or DEFAULT_REMOTE


def set_remote_url(url):
    url = (url or '').strip().rstrip('/')
    if not url:
        url = DEFAULT_REMOTE
    reg = _registry_load()
    reg['remote_url'] = url
    _registry_save(reg)
    return url
