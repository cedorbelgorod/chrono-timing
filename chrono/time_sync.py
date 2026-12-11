# -*- coding: utf-8 -*-
"""Синхронизация времени с устройством, с которого открыто управление.

Показывать расхождение может любой экземпляр. Менять системное время —
только если это явно разрешено через CHRONO_CAN_SET_TIME=1 и установлен
root-helper /usr/local/sbin/chrono-set-time.
"""

import os
import platform
import shutil
import subprocess
from datetime import datetime, timezone

_HELPER = '/usr/local/sbin/chrono-set-time'
_MIN_EPOCH = 1_500_000_000
_MAX_EPOCH = 4_000_000_000


def can_set_system_time() -> bool:
    return os.environ.get('CHRONO_CAN_SET_TIME') == '1'


def _ntp_enabled():
    try:
        out = subprocess.run(['timedatectl', 'show', '-p', 'NTP', '--value'],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip() == 'yes'
    except Exception:
        pass
    return None


def snapshot() -> dict:
    now = datetime.now(timezone.utc)
    return {
        'ok': True,
        'server_epoch': now.timestamp(),
        'server_time': now.isoformat(timespec='seconds'),
        'server_local': datetime.now().astimezone().isoformat(timespec='seconds'),
        'timezone': datetime.now().astimezone().tzname() or '',
        'host': platform.node(),
        'can_set': can_set_system_time(),
        'ntp': _ntp_enabled(),
    }


def validate_client_epoch(value) -> float:
    try:
        epoch = float(value)
    except (TypeError, ValueError):
        raise ValueError('Некорректное время устройства')
    if not (_MIN_EPOCH <= epoch <= _MAX_EPOCH):
        raise ValueError('Время устройства вне допустимого диапазона')
    return epoch


def set_system_time(epoch: float) -> None:
    if not can_set_system_time():
        raise PermissionError('Установка системного времени на этом устройстве запрещена')
    epoch = validate_client_epoch(epoch)
    if not shutil.which('sudo'):
        raise RuntimeError('sudo не найден')
    if not os.path.exists(_HELPER):
        raise RuntimeError('helper chrono-set-time не установлен')
    result = subprocess.run(
        ['sudo', '-n', _HELPER],
        input=str(int(epoch)), capture_output=True, text=True, timeout=20,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(detail or f'helper завершился с кодом {result.returncode}')
