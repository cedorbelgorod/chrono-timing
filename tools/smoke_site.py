# -*- coding: utf-8 -*-
"""Smoke-проверка развёрнутого стенда (test.hrono.cedor.ru или production).

Запуск:
    python tools/smoke_site.py https://test.hrono.cedor.ru
    python tools/smoke_site.py https://hrono.cedor.ru --expect-version 1.4.1
"""
import argparse
import json
import sys
import urllib.error
import urllib.request


def get(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'chrono-smoke/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def post_json(url, payload, timeout=20):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method='POST',
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def check(results, name, fn):
    try:
        detail = fn()
        results.append((True, name, detail))
    except Exception as exc:  # noqa: BLE001
        results.append((False, name, f'{type(exc).__name__}: {exc}'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('base', nargs='?', default='https://test.hrono.cedor.ru')
    parser.add_argument('--expect-version')
    args = parser.parse_args()
    base = args.base.rstrip('/')
    results = []

    def root():
        status, body = get(base + '/')
        assert status == 200, status
        assert 'Хронометраж' in body.decode('utf-8', 'replace')
        return status

    def manage():
        status, body = get(base + '/manage')
        assert status == 200, status
        assert 'Управление соревнованиями' in body.decode('utf-8', 'replace')
        return status

    def update():
        status, body = get(base + '/api/update/check')
        data = json.loads(body.decode())
        assert status == 200
        assert data.get('latest'), data
        if args.expect_version:
            assert data['current'] == args.expect_version, data['current']
        return f"current={data['current']} latest={data['latest']}"

    def latest():
        status, body = get(base + '/releases/latest.json')
        data = json.loads(body.decode())
        assert status == 200
        win = data['windows']
        assert win['url'].startswith(base + '/releases/'), win['url']
        status, pkg = get(win['url'], timeout=60)
        assert status == 200
        assert len(pkg) == win['size'], (len(pkg), win['size'])
        return f"v{data['version']} windows={len(pkg)}b"

    def sync_list():
        status, data = post_json(base + '/api/sync/competitions', {})
        assert status == 200
        assert data.get('ok') is True, data
        assert isinstance(data.get('items'), list)
        return f"items={len(data['items'])}"

    check(results, 'GET /', root)
    check(results, 'GET /manage', manage)
    check(results, 'GET /api/update/check', update)
    check(results, 'GET /releases/latest.json + пакет', latest)
    check(results, 'POST /api/sync/competitions (без пароля)', sync_list)

    ok = True
    for passed, name, detail in results:
        print(('  OK  ' if passed else ' FAIL ') + name + ' — ' + str(detail))
        ok = ok and passed
    print('ИТОГ:', 'OK' if ok else 'ЕСТЬ ОШИБКИ')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
