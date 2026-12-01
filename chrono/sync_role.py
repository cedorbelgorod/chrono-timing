# -*- coding: utf-8 -*-
"""Роль экземпляра в синхронизации: сервер или локальная копия."""
import os

from chrono.db import _registry_load, _registry_save

DEFAULT_ROLE = 'local'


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
