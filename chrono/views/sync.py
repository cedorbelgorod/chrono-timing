# -*- coding: utf-8 -*-
"""Синхронизация соревнования с локальной копией на ноутбуке.

Серверная сторона: выгрузка пакета, приём обратно, разморозка и откат.
Локальная сторона (тот же код на ноутбуке): страница /sync и прокси-запросы.
"""
import base64
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta

from flask import (flash, jsonify, redirect, render_template, request, send_file,
                   session, url_for)

from chrono.auth import _manage_creds, _manage_ok, _manage_password_ok
from chrono.db import (DATA_DIR, RATINGS_DB, _comp_db_path, _connect, _registry_find,
                       _registry_load, _registry_save, init_db)
from chrono.logging_setup import _app_logger
from chrono.sync_role import get_remote_url, get_sync_role
from chrono.version import VERSION
from werkzeug.security import check_password_hash

SYNC_BACKUP_DAYS = 30
SYNC_DIR = os.path.join(DATA_DIR, 'sync-backups')
DEFAULT_REMOTE = 'https://hrono.cedor.ru'  # запасной, если реестр пуст


# --------------------------------------------------------------------------
# Общие помощники
# --------------------------------------------------------------------------
def _now():
    return datetime.now().isoformat(timespec='seconds')


def _entry(slug):
    return _registry_find((slug or '').strip())


def _state(entry):
    return (entry or {}).get('sync', {}).get('state', 'draft')


def _sync(entry):
    entry.setdefault('sync', {})
    sync = entry['sync']
    sync.setdefault('state', 'draft')
    sync.setdefault('version', 0)
    sync.setdefault('history', [])
    sync.setdefault('backups', [])
    return sync


def _save_entry(entry):
    reg = _registry_load()
    for i, item in enumerate(reg.get('competitions', [])):
        if item.get('slug') == entry.get('slug'):
            reg['competitions'][i] = entry
            break
    _registry_save(reg)


def _history(entry, action, **extra):
    sync = _sync(entry)
    item = {'action': action, 'at': _now()}
    item.update(extra)
    sync['history'].append(item)
    sync['history'] = sync['history'][-100:]
    _save_entry(entry)


def _backup_current(entry):
    """Консистентная копия текущей БД соревнования."""
    src = _comp_db_path(entry)
    os.makedirs(SYNC_DIR, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    name = f"{entry['slug']}-preimport-v{_sync(entry).get('version', 0)}-{stamp}.db"
    dst = os.path.join(SYNC_DIR, name)
    con = sqlite3.connect(src)
    try:
        bak = sqlite3.connect(dst)
        try:
            with bak:
                con.backup(bak)
        finally:
            bak.close()
    finally:
        con.close()
    return name


def _prune_backups(sync):
    cutoff = datetime.now() - timedelta(days=SYNC_BACKUP_DAYS)
    keep = []
    for item in sync.get('backups', []):
        path = os.path.join(SYNC_DIR, item.get('name', ''))
        try:
            at = datetime.fromisoformat(item.get('at', ''))
        except ValueError:
            at = datetime.now()
        if at >= cutoff and os.path.exists(path):
            keep.append(item)
        elif os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass
    sync['backups'] = keep


def _db_bytes(path):
    con = sqlite3.connect(path)
    try:
        tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
        tmp.close()
        bak = sqlite3.connect(tmp.name)
        try:
            with bak:
                con.backup(bak)
        finally:
            bak.close()
        with open(tmp.name, 'rb') as f:
            data = f.read()
        try:
            os.remove(tmp.name)
        except OSError:
            pass
        return data
    finally:
        con.close()


def _package(entry, db_bytes, version, token, ratings_bytes=None):
    """ZIP: competition.db + ratings.db + manifest.json + competitions.json + README."""
    mini = dict(entry)
    mini['db'] = 'chrono.db'
    mini.pop('sync', None)
    mini_reg = {'competitions': [mini]}
    manifest = {
        'slug': entry['slug'],
        'name': entry.get('name', ''),
        'version': version,
        'token': token,
        'app_version': VERSION,
        'exported_at': _now(),
        'sha256': hashlib.sha256(db_bytes).hexdigest(),
    }
    if ratings_bytes:
        manifest['ratings_sha256'] = hashlib.sha256(ratings_bytes).hexdigest()
        manifest['ratings_size'] = len(ratings_bytes)
    readme = (
        'Хронометраж — локальная копия соревнования\n'
        '=========================================\n'
        f'Соревнование: {entry.get("name", "")}\n'
        f'Версия пакета: {version}\n'
        f'Версия приложения: {VERSION}\n\n'
        'Запустите локальный Хронометраж с этой папкой в качестве каталога данных.\n'
        'После соревнования нажмите в приложении «Отдать на сервер».\n'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('competition.db', db_bytes)
        if ratings_bytes:
            z.writestr('ratings.db', ratings_bytes)
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr('competitions.json', json.dumps(mini_reg, ensure_ascii=False, indent=2))
        z.writestr('README-ЛОКАЛЬНО.txt', readme)
    buf.seek(0)
    return buf, manifest


# --------------------------------------------------------------------------
# Серверный API (вызывается локальным приложением)
# --------------------------------------------------------------------------
def _header_text(name):
    """Заголовок в UTF-8 через base64 (пароль/логин могут быть кириллицей)."""
    raw = request.headers.get(name + '-B64', '')
    if raw:
        try:
            return base64.b64decode(raw).decode('utf-8')
        except Exception:
            return ''
    return request.headers.get(name, '')


def _api_password_ok():
    return _manage_password_ok(_header_text('X-Sync-Password'))


def _api_user_ok():
    user = _header_text('X-Sync-User')
    # старые клиенты могут не передавать логин — тогда достаточно пароля
    return not user or user == _manage_creds()[0]


def _api_version_ok():
    version = request.headers.get('X-App-Version')
    return not version or version == VERSION


def _api_role_ok():
    return get_sync_role() == 'server'


def _comp_admin_ok(entry, username, password):
    """Администратор именно этого соревнования (пользователь в его БД)."""
    if not username or not password:
        return False
    path = _comp_db_path(entry)
    if not os.path.exists(path):
        return False
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        if not row:
            return False
        if row['role'] != 'admin' and not row['is_admin']:
            return False
        return check_password_hash(row['password_hash'], password)
    except sqlite3.Error:
        return False
    finally:
        con.close()


def sync_competitions():
    """Список активных соревнований удалённого сервера — без авторизации."""
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    reg = _registry_load()
    items = []
    for c in reg.get('competitions', []):
        # в список для локальной работы не попадают архив и «только чтение»
        if c.get('archived') or c.get('read_only'):
            continue
        sync = c.get('sync') or {}
        items.append({
            'slug': c.get('slug'), 'name': c.get('name', ''),
            'state': sync.get('state', 'draft'),
            'version': sync.get('version', 0),
            'exported_at': sync.get('exported_at'),
            'hidden': bool(c.get('hidden')),
        })
    return jsonify({'ok': True, 'items': items,
                    'server_version': VERSION})


def sync_export():
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    if not _api_version_ok():
        return jsonify({'ok': False, 'error': 'Версия приложения не совпадает с сервером'}), 409
    payload = request.get_json(silent=True) or {}
    slug = (payload.get('slug') or request.form.get('slug') or '').strip()
    entry = _entry(slug)
    if not entry:
        return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
    if not _comp_admin_ok(entry, _header_text('X-Sync-User'), _header_text('X-Sync-Password')):
        return jsonify({'ok': False, 'error': 'Неверный логин или пароль администратора соревнования'}), 403
    sync = _sync(entry)
    if sync['state'] not in ('draft', 'archived'):
        return jsonify({'ok': False, 'error': 'Соревнование уже выгружено локально'}), 409
    path = _comp_db_path(entry)
    if not os.path.exists(path):
        return jsonify({'ok': False, 'error': 'База не найдена'}), 404
    version = int(sync.get('version') or 0) + 1
    token = os.urandom(16).hex()
    data = _db_bytes(path)
    ratings_data = _db_bytes(RATINGS_DB) if os.path.exists(RATINGS_DB) else None
    buf, manifest = _package(entry, data, version, token, ratings_data)
    sync.update({
        'state': 'exported', 'version': version, 'token': token,
        'exported_at': manifest['exported_at'], 'exported_by': 'manage',
        'export_sha256': manifest['sha256'], 'manifest': manifest,
    })
    _history(entry, 'export', version=version, sha256=manifest['sha256'])
    _app_logger.info('SYNC export %s v%s', slug, version)
    return send_file(buf, as_attachment=True,
                     download_name=f'chrono-{slug}-v{version}.zip',
                     mimetype='application/zip')


def sync_import():
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    if not _api_version_ok():
        return jsonify({'ok': False, 'error': 'Версия приложения не совпадает с сервером'}), 409
    slug = (request.args.get('slug') or '').strip()
    token = (request.args.get('token') or '').strip()
    try:
        version = int(request.args.get('version') or 0)
    except ValueError:
        version = 0
    entry = _entry(slug)
    if not entry:
        return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
    if not _comp_admin_ok(entry, _header_text('X-Sync-User'), _header_text('X-Sync-Password')):
        return jsonify({'ok': False, 'error': 'Неверный логин или пароль администратора соревнования'}), 403
    sync = _sync(entry)
    if sync['state'] not in ('exported', 'draft') or not sync.get('token'):
        return jsonify({'ok': False, 'error': 'Соревнование не находится в состоянии выгрузки'}), 409
    if token != sync.get('token') or version != int(sync.get('version') or 0):
        return jsonify({'ok': False, 'error': 'Устаревший пакет: версия или токен не совпадают'}), 409
    body = request.get_data()
    if not body or len(body) < 1024:
        return jsonify({'ok': False, 'error': 'Пустой файл базы'}), 400
    tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    tmp.write(body)
    tmp.close()
    try:
        con = sqlite3.connect(tmp.name)
        try:
            check = con.execute('PRAGMA integrity_check').fetchone()[0]
            row = con.execute('SELECT name FROM competitions ORDER BY id LIMIT 1').fetchone()
        finally:
            con.close()
        if check != 'ok':
            return jsonify({'ok': False, 'error': 'Файл базы повреждён'}), 400
        if not row or not row[0]:
            return jsonify({'ok': False, 'error': 'В файле нет соревнования'}), 400
        backup = _backup_current(entry)
        sync.setdefault('backups', []).append({'name': backup, 'at': _now(), 'version': version})
        _prune_backups(sync)
        target = _comp_db_path(entry)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            os.replace(tmp.name, target)
        except OSError:
            # Windows: файл БД открыт; Linux: /tmp на другом устройстве (EXDEV).
            # Переносим данные через SQLite backup, не удаляя файл.
            src = sqlite3.connect(tmp.name)
            dst = sqlite3.connect(target)
            try:
                with dst:
                    src.backup(dst)
            finally:
                src.close()
                dst.close()
        init_db(target)
        try:
            from chrono.settings import _settings_cache
            _settings_cache.clear()
        except Exception:
            pass
        sync.update({
            'state': 'archived', 'imported_at': _now(), 'imported_by': 'manage',
            'import_sha256': hashlib.sha256(body).hexdigest(),
        })
        _history(entry, 'import', version=version,
                 sha256=sync['import_sha256'], backup=backup)
        _app_logger.info('SYNC import %s v%s', slug, version)
        return jsonify({'ok': True, 'version': version, 'backup': backup,
                        'imported_at': sync['imported_at']})
    finally:
        try:
            os.remove(tmp.name)
        except OSError:
            pass


def sync_unfreeze():
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    payload = request.get_json(silent=True) or {}
    slug = (payload.get('slug') or '').strip()
    entry = _entry(slug)
    if not entry:
        return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
    if not _comp_admin_ok(entry, _header_text('X-Sync-User'), _header_text('X-Sync-Password')):
        return jsonify({'ok': False, 'error': 'Неверный логин или пароль администратора соревнования'}), 403
    sync = _sync(entry)
    if sync['state'] == 'draft':
        return jsonify({'ok': True, 'state': 'draft'})
    # токен/версию сохраняем: старую локальную копию всё ещё можно импортировать
    sync.update({'state': 'draft',
                 'unfrozen_at': _now(), 'unfrozen_by': 'manage',
                 'unfreeze_reason': (payload.get('reason') or '')[:300]})
    _history(entry, 'unfreeze', reason=sync['unfreeze_reason'])
    return jsonify({'ok': True, 'state': 'draft'})


def sync_rollback():
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    payload = request.get_json(silent=True) or {}
    slug = (payload.get('slug') or '').strip()
    name = (payload.get('backup') or '').strip()
    entry = _entry(slug)
    if not entry:
        return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
    if not _comp_admin_ok(entry, _header_text('X-Sync-User'), _header_text('X-Sync-Password')):
        return jsonify({'ok': False, 'error': 'Неверный логин или пароль администратора соревнования'}), 403
    sync = _sync(entry)
    backups = sync.get('backups') or []
    if not name and backups:
        name = backups[-1].get('name', '')
    item = next((b for b in backups if b.get('name') == name), None)
    if not item:
        return jsonify({'ok': False, 'error': 'Резервная копия не найдена'}), 404
    src = os.path.join(SYNC_DIR, name)
    if not os.path.exists(src):
        return jsonify({'ok': False, 'error': 'Файл копии отсутствует'}), 404
    target = _comp_db_path(entry)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(src, target)
    init_db(target)
    try:
        from chrono.settings import _settings_cache
        _settings_cache.clear()
    except Exception:
        pass
    sync.update({'state': 'draft', 'token': None, 'rolled_back_at': _now()})
    _history(entry, 'rollback', backup=name)
    return jsonify({'ok': True, 'backup': name, 'state': 'draft'})


def sync_status():
    if not _api_role_ok():
        return jsonify({'ok': False, 'error': 'Этот экземпляр не является сервером'}), 403
    slug = (request.args.get('slug') or '').strip()
    entry = _entry(slug)
    if not entry:
        return jsonify({'ok': False, 'error': 'Соревнование не найдено'}), 404
    sync = _sync(entry)
    return jsonify({'ok': True, 'slug': slug, 'state': sync['state'],
                    'version': sync.get('version', 0),
                    'exported_at': sync.get('exported_at'),
                    'imported_at': sync.get('imported_at'),
                    'backups': sync.get('backups', []),
                    'history': sync.get('history', [])[-20:]})


# --------------------------------------------------------------------------
# Локальная страница и прокси
# --------------------------------------------------------------------------
def _remote_base():
    return (request.form.get('remote_url') or get_remote_url() or DEFAULT_REMOTE).strip().rstrip('/')


def _auth_headers(username, password):
    headers = {}
    if password:
        headers['X-Sync-Password-B64'] = base64.b64encode(password.encode('utf-8')).decode('ascii')
    if username:
        headers['X-Sync-User-B64'] = base64.b64encode(username.encode('utf-8')).decode('ascii')
    return headers


def _remote_json(url, payload):
    data = json.dumps(payload).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    headers.update(_auth_headers(payload.get('username', ''), payload.get('password', '')))
    req = urllib.request.Request(url, data=data, method='POST', headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode('utf-8'))


def sync_page():
    """Старая страница /sync; вся синхронизация теперь в /manage."""
    return redirect(url_for('manage_page'))


def remote_export(remote, slug, username, password):
    payload = json.dumps({'slug': slug, 'password': password}).encode('utf-8')
    req = urllib.request.Request(remote + '/api/sync/export', data=payload,
                                 method='POST',
                                 headers={'Content-Type': 'application/json',
                                          'X-App-Version': VERSION,
                                          **_auth_headers(username, password)})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def install_package(zipdata):
    with zipfile.ZipFile(io.BytesIO(zipdata)) as z:
        names = set(z.namelist())
        if 'competition.db' not in names or 'manifest.json' not in names:
            raise ValueError('в пакете нет competition.db/manifest.json')
        db_bytes = z.read('competition.db')
        ratings_bytes = z.read('ratings.db') if 'ratings.db' in names else None
        manifest = json.loads(z.read('manifest.json').decode('utf-8'))
        registry = json.loads(z.read('competitions.json').decode('utf-8'))
    if manifest.get('app_version') != VERSION:
        raise ValueError('версия приложения в пакете не совпадает с локальной')
    from chrono import db as dbmod
    if ratings_bytes:
        # Рейтинги — общий кэш экземпляра, а не таблица соревнования.
        # Раньше пакет вёз только competition.db, поэтому локальная копия
        # оставалась без рейтингов.
        tmp_ratings = dbmod.RATINGS_DB + '.new'
        os.makedirs(os.path.dirname(dbmod.RATINGS_DB) or '.', exist_ok=True)
        with open(tmp_ratings, 'wb') as f:
            f.write(ratings_bytes)
        try:
            probe = sqlite3.connect(tmp_ratings)
            try:
                check = probe.execute('PRAGMA integrity_check').fetchone()[0]
            finally:
                probe.close()
            if check != 'ok':
                raise ValueError('файл рейтингов повреждён')
            try:
                os.replace(tmp_ratings, dbmod.RATINGS_DB)
            except PermissionError:
                src = sqlite3.connect(tmp_ratings)
                dst = sqlite3.connect(dbmod.RATINGS_DB)
                try:
                    with dst:
                        src.backup(dst)
                finally:
                    src.close()
                    dst.close()
                try:
                    os.remove(tmp_ratings)
                except OSError:
                    pass
        finally:
            if os.path.exists(tmp_ratings):
                try:
                    os.remove(tmp_ratings)
                except OSError:
                    pass
    db_path = dbmod.DB_PATH
    os.makedirs(os.path.dirname(db_path) or '.', exist_ok=True)
    tmp = db_path + '.new'
    with open(tmp, 'wb') as f:
        f.write(db_bytes)
    try:
        os.replace(tmp, db_path)
    except PermissionError:
        src = sqlite3.connect(tmp)
        dst = sqlite3.connect(db_path)
        try:
            with dst:
                src.backup(dst)
        finally:
            src.close()
            dst.close()
        try:
            os.remove(tmp)
        except OSError:
            pass
    with open(os.path.join(DATA_DIR, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    for c in registry.get('competitions', []):
        c.pop('sync_sent_at', None)
        c.pop('sync_note', None)
    # локальные настройки экземпляра не должны теряться при установке копии
    current = dbmod._registry_load()
    for key in ('sync_role', 'remote_url'):
        if current.get(key):
            registry[key] = current[key]
    dbmod._registry_save(registry)
    init_db(db_path)
    try:
        from chrono.settings import _settings_cache
        _settings_cache.clear()
    except Exception:
        pass
    return manifest


def push_local(remote, username, password):
    remote = (remote or get_remote_url() or DEFAULT_REMOTE).strip().rstrip('/')
    mpath = os.path.join(DATA_DIR, 'manifest.json')
    if not os.path.exists(mpath):
        return False, 'Нет манифеста локальной копии'
    manifest = json.load(open(mpath, encoding='utf-8'))
    slug = manifest.get('slug', '')
    version = manifest.get('version', 0)
    token = manifest.get('token', '')
    if not slug or not password:
        return False, 'Укажите пароль администратора'
    from chrono import db as dbmod
    dbdata = _db_bytes(dbmod.DB_PATH)
    url = (f"{remote}/api/sync/import?slug={urllib.parse.quote(slug)}"
           f"&token={urllib.parse.quote(token)}&version={version}")
    req = urllib.request.Request(
        url, data=dbdata, method='POST',
        headers={'Content-Type': 'application/octet-stream',
                 'X-App-Version': VERSION,
                 **_auth_headers(username, password)})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode('utf-8')).get('error')
        except Exception:
            msg = f'HTTP {e.code}'
        return False, f'Не удалось отдать БД: {msg}'
    except Exception as e:
        return False, f'Нет связи с сервером: {e}'
    if not result.get('ok'):
        return False, result.get('error', 'Ошибка импорта')
    manifest['synced_at'] = datetime.now().isoformat(timespec='seconds')
    with open(mpath, 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    # после возврата версии на сервер локальная копия только для чтения
    reg = dbmod._registry_load()
    for c in reg.get('competitions', []):
        if c.get('slug') == slug:
            c['read_only'] = True
            c['sync_sent_at'] = manifest['synced_at']
            c['sync_note'] = 'Отправлено на сервер — только чтение'
            break
    dbmod._registry_save(reg)
    return True, 'БД принята сервером. Локальная копия теперь только для чтения'


def sync_pull():
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    remote = _remote_base()
    slug = (request.form.get('slug') or '').strip()
    password = request.form.get('password') or ''
    if not slug or not password:
        flash('Укажите соревнование и пароль администратора', 'error')
        return redirect(url_for('sync_page'))
    try:
        zipdata = remote_export(remote, slug, request.form.get('username', ''), password)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode('utf-8')).get('error')
        except Exception:
            msg = f'HTTP {e.code}'
        flash(f'Не удалось забрать БД: {msg}', 'error')
        return redirect(url_for('sync_page'))
    except Exception as e:
        flash(f'Нет связи с сервером: {e}', 'error')
        return redirect(url_for('sync_page'))
    try:
        manifest = install_package(zipdata)
    except Exception as e:
        flash(f'Пакет повреждён: {e}', 'error')
        return redirect(url_for('sync_page'))
    session['comp'] = slug
    flash(f'Локальная копия загружена: {manifest.get("name", slug)} v{manifest.get("version")}', 'success')
    return redirect(url_for('sync_page'))


def _local_counts():
    from chrono import db as dbmod
    con = sqlite3.connect(dbmod.DB_PATH)
    try:
        out = {}
        for key, table in (('participants', 'participants'), ('categories', 'categories'),
                           ('heats', 'heats'), ('races', 'races'), ('laps', 'laps')):
            try:
                out[key] = con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
            except sqlite3.Error:
                out[key] = 0
        return out
    finally:
        con.close()


def sync_preview():
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    manifest = None
    mpath = os.path.join(DATA_DIR, 'manifest.json')
    if os.path.exists(mpath):
        try:
            manifest = json.load(open(mpath, encoding='utf-8'))
        except Exception:
            manifest = None
    if not manifest:
        flash('Нет локальной копии для отправки', 'error')
        return redirect(url_for('sync_page'))
    return render_template('sync_preview.html', manifest=manifest,
                           counts=_local_counts(), current_version=VERSION,
                           remote_url=request.form.get('remote_url') or get_remote_url())


def sync_push():
    """Совместимость со старым /sync/push."""
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    ok, message = push_local(_remote_base(),
                             request.form.get('username', ''),
                             request.form.get('password', ''))
    flash(message, 'success' if ok else 'error')
    return redirect(url_for('sync_page'))


def sync_status_local():
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    remote = _remote_base()
    slug = (request.form.get('slug') or '').strip()
    password = request.form.get('password') or ''
    try:
        data = _remote_json(remote + '/api/sync/status', {'slug': slug, 'password': password})
        if data.get('ok'):
            session['sync_last_status'] = data
            session['sync_remote_url'] = remote
            flash(f"Сервер: {data['state']}, версия {data['version']}", 'success')
        else:
            flash(data.get('error', 'Ошибка'), 'error')
    except Exception as e:
        flash(f'Нет связи с сервером: {e}', 'error')
    return redirect(url_for('sync_page'))


def sync_unfreeze_local():
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    data = _remote_json(_remote_base() + '/api/sync/unfreeze', {
        'slug': request.form.get('slug', ''), 'password': request.form.get('password', ''),
        'reason': request.form.get('reason', '')})
    flash('Соревнование разморожено' if data.get('ok') else data.get('error', 'Ошибка'),
          'success' if data.get('ok') else 'error')
    return redirect(url_for('sync_page'))


def sync_rollback_local():
    if not _manage_ok():
        return redirect(url_for('manage_page'))
    data = _remote_json(_remote_base() + '/api/sync/rollback', {
        'slug': request.form.get('slug', ''), 'password': request.form.get('password', ''),
        'backup': request.form.get('backup', '')})
    flash('Откат выполнен' if data.get('ok') else data.get('error', 'Ошибка'),
          'success' if data.get('ok') else 'error')
    return redirect(url_for('sync_page'))


RULES = [
    ('/sync', 'sync_page', sync_page, ['GET']),
    # старые локальные маршруты оставлены для совместимости; в интерфейсе их нет
    ('/sync/pull', 'sync_pull', sync_pull, ['POST']),
    ('/sync/preview', 'sync_preview', sync_preview, ['GET', 'POST']),
    ('/sync/push', 'sync_push', sync_push, ['POST']),
    ('/api/sync/competitions', 'sync_competitions', sync_competitions, ['POST']),
    ('/api/sync/export', 'sync_export', sync_export, ['POST']),
    ('/api/sync/import', 'sync_import', sync_import, ['POST']),
    ('/api/sync/unfreeze', 'sync_unfreeze', sync_unfreeze, ['POST']),
    ('/api/sync/rollback', 'sync_rollback', sync_rollback, ['POST']),
    ('/api/sync/status', 'sync_status', sync_status, ['POST']),
]
