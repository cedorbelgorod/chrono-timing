#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PERF-16 — матрица нагрузочных тестов «Хронометраж».

Гоняет 3 профиля (зрители/участники/судьи) по ~60 с и снимает метрики:
запросы, ошибки, p50/p95/p99 отдельно для зрителей и судей, байты по сети
(gzip) и долю 304. После каждого профиля — load average, free -m и
`docker stats --no-stream` контейнера через plink.

Зависимостей нет: только стандартная библиотека (http.client, threads).

Пример:
    python tools/load_matrix.py \
        --base-url http://test.hrono.cedor.ru --slug perf16-load \
        --profiles 10/100/5,30/200/10,50/300/10 --duration 60 \
        --plink "C:\\Program Files\\PuTTY\\plink.exe" \
        --ssh hrono@192.168.88.48 --ssh-password xMZabNr2xkSEX22b \
        --hostkey SHA256:lUwuTFFfw+8RiWc9Z6hzputuql/f3KLi4bkG0ddudtw \
        --json load-matrix.json

Соответствие «участники → старт» задаётся --target-map, по умолчанию:
    100=heat:1,cat:1;200=heat:4,cat:1;300=heat:5,cat:1
(стенд test, соревнование perf16-load, засев tools-скриптом seed_load.py).
"""
import argparse
import http.client
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit

DEFAULT_PROFILES = '10/100/5,30/200/10,50/300/10'
DEFAULT_TARGET_MAP = '100=heat:1,cat:1;200=heat:4,cat:1;300=heat:5,cat:1'
USER_AGENT = 'chrono-load-matrix/1.0'


# --------------------------------------------------------------------------- #
# HTTP-сессия с keep-alive и cookie (без внешних зависимостей)
# --------------------------------------------------------------------------- #
class Session:
    def __init__(self, scheme, host, port, timeout=30.0):
        self.scheme = scheme
        self.host = host
        self.port = port
        self.timeout = timeout
        self.conn = None
        self.cookies = {}

    def _connect(self):
        cls = http.client.HTTPSConnection if self.scheme == 'https' else http.client.HTTPConnection
        self.conn = cls(self.host, self.port, timeout=self.timeout)

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def _cookie_header(self):
        return '; '.join(f'{k}={v}' for k, v in self.cookies.items())

    def request(self, method, path, body=None, headers=None):
        """Возвращает dict: status, ms, bytes, gzip, etag, body, headers, error."""
        hdrs = {
            'User-Agent': USER_AGENT,
            'Accept-Encoding': 'gzip',
            'Accept': 'text/html,application/json;q=0.9,*/*;q=0.8',
            'Connection': 'keep-alive',
        }
        if headers:
            hdrs.update(headers)
        if self.cookies:
            hdrs['Cookie'] = self._cookie_header()
        if body is not None:
            hdrs.setdefault('Content-Type', 'application/x-www-form-urlencoded')
        started = time.perf_counter()
        try:
            if self.conn is None:
                self._connect()
            self.conn.request(method, path, body=body, headers=hdrs)
            resp = self.conn.getresponse()
            data = resp.read()
            elapsed = (time.perf_counter() - started) * 1000.0
            raw_headers = resp.getheaders()
            for k, v in raw_headers:
                if k.lower() == 'set-cookie':
                    self._absorb_cookie(v)
            lower = {k.lower(): v for k, v in raw_headers}
            result = {
                'status': resp.status,
                'ms': elapsed,
                'bytes': len(data),
                'gzip': lower.get('content-encoding', '').lower() == 'gzip',
                'etag': lower.get('etag'),
                'cache_control': lower.get('cache-control', ''),
                'x_response_time': lower.get('x-response-time', ''),
                'body': data,
                'error': None,
            }
            return result
        except Exception as ex:  # сеть/таймаут/обрыв keep-alive — одна переподключка
            self.close()
            try:
                started = time.perf_counter()
                self._connect()
                self.conn.request(method, path, body=body, headers=hdrs)
                resp = self.conn.getresponse()
                data = resp.read()
                elapsed = (time.perf_counter() - started) * 1000.0
                raw_headers = resp.getheaders()
                for k, v in raw_headers:
                    if k.lower() == 'set-cookie':
                        self._absorb_cookie(v)
                lower = {k.lower(): v for k, v in raw_headers}
                return {
                    'status': resp.status,
                    'ms': elapsed,
                    'bytes': len(data),
                    'gzip': lower.get('content-encoding', '').lower() == 'gzip',
                    'etag': lower.get('etag'),
                    'cache_control': lower.get('cache-control', ''),
                    'x_response_time': lower.get('x-response-time', ''),
                    'body': data,
                    'error': None,
                }
            except Exception as ex2:
                self.close()
                return {
                    'status': 0, 'ms': (time.perf_counter() - started) * 1000.0,
                    'bytes': 0, 'gzip': False, 'etag': None, 'cache_control': '',
                    'x_response_time': '', 'body': b'',
                    'error': f'{type(ex2).__name__}: {ex2}',
                }

    def _absorb_cookie(self, raw):
        first = raw.split(';', 1)[0]
        if '=' in first:
            name, value = first.split('=', 1)
            self.cookies[name.strip()] = value.strip()


def make_session(url):
    parts = urlsplit(url)
    scheme = parts.scheme or 'http'
    return Session(scheme, parts.hostname, parts.port or (443 if scheme == 'https' else 80))


# --------------------------------------------------------------------------- #
# Метрики
# --------------------------------------------------------------------------- #
def percentile(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (p / 100.0)
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


class Collector:
    def __init__(self):
        self.lock = threading.Lock()
        self.records = []

    def add(self, rec):
        with self.lock:
            self.records.append(rec)

    def summary(self):
        with self.lock:
            recs = list(self.records)
        ok = [r for r in recs if not r['error'] and r['status'] < 400]
        errors = [r for r in recs if r['error'] or r['status'] >= 400]
        lat = [r['ms'] for r in ok]
        total_bytes = sum(r['bytes'] for r in recs)
        n304 = sum(1 for r in recs if r['status'] == 304)
        cond_n = sum(1 for r in recs if r['endpoint'] == 'results-304')
        gzip_n = sum(1 for r in recs if r['gzip'])
        xrt = [float(r['x_response_time'][:-2]) for r in recs
               if r['x_response_time'].endswith('ms')]
        by_status = {}
        for r in recs:
            key = r['status'] if not r['error'] else 'ERR'
            by_status[key] = by_status.get(key, 0) + 1
        by_endpoint = {}
        for r in recs:
            e = by_endpoint.setdefault(r['endpoint'], {'n': 0, 'err': 0, 'ms': []})
            e['n'] += 1
            if r['error'] or r['status'] >= 400:
                e['err'] += 1
            else:
                e['ms'].append(r['ms'])
        endpoints = {}
        for name, e in sorted(by_endpoint.items(), key=lambda kv: -kv[1]['n']):
            endpoints[name] = {
                'n': e['n'], 'errors': e['err'],
                'p50': round(percentile(e['ms'], 50), 1),
                'p95': round(percentile(e['ms'], 95), 1),
                'p99': round(percentile(e['ms'], 99), 1),
            }
        return {
            'requests': len(recs),
            'ok': len(ok),
            'errors': len(errors),
            'accepted': sum(1 for r in recs if r.get('accepted') is True),
            'marks': sum(1 for r in recs if r.get('accepted') is not None),
            'error_rate': round(100.0 * len(errors) / len(recs), 2) if recs else 0.0,
            'p50': round(percentile(lat, 50), 1),
            'p95': round(percentile(lat, 95), 1),
            'p99': round(percentile(lat, 99), 1),
            'mean': round(statistics.fmean(lat), 1) if lat else 0.0,
            'max': round(max(lat), 1) if lat else 0.0,
            'bytes_total': total_bytes,
            'bytes_per_req': round(total_bytes / len(recs), 0) if recs else 0,
            'gzip_share': round(100.0 * gzip_n / len(recs), 1) if recs else 0.0,
            'n304': n304,
            'n304_share': round(100.0 * n304 / len(recs), 1) if recs else 0.0,
            'conditional_requests': cond_n,
            'n304_share_conditional': round(100.0 * n304 / cond_n, 1) if cond_n else 0.0,
            'x_response_time_ms_avg': round(statistics.fmean(xrt), 2) if xrt else None,
            'statuses': by_status,
            'endpoints': endpoints,
        }


# --------------------------------------------------------------------------- #
# Нагрузочные воркеры
# --------------------------------------------------------------------------- #
def viewer_worker(base, slug, targets, coll, etags, lock, deadline, think):
    session = make_session(base)
    idx = 0
    try:
        while time.time() < deadline:
            idx += 1
            kind = random.choices(
                ['results', 'chart', 'hub', 'live', 'cond'],
                weights=[45, 20, 15, 10, 10])[0]
            target = random.choice(targets) if targets else ''
            q = ('?target=' + quote(target)) if target else ''
            if kind == 'results':
                path = f'/p/{slug}/results{q}'
                res = session.request('GET', path)
                endpoint = 'results'
                if res['etag']:
                    with lock:
                        etags[path] = res['etag']
            elif kind == 'cond':
                path = f'/p/{slug}/results{q}'
                with lock:
                    tag = etags.get(path)
                headers = {'If-None-Match': tag} if tag else None
                res = session.request('GET', path, headers=headers)
                endpoint = 'results-304'
                if res['etag']:
                    with lock:
                        etags[path] = res['etag']
            elif kind == 'chart':
                path = f'/p/{slug}/results/chart{q}'
                res = session.request('GET', path)
                endpoint = 'chart'
            elif kind == 'hub':
                path = f'/p/{slug}'
                res = session.request('GET', path)
                endpoint = 'hub'
            else:
                path = f'/p/{slug}/live'
                res = session.request('GET', path)
                endpoint = 'live'
            coll.add({'role': 'viewer', 'endpoint': endpoint, **strip_body(res)})
            time.sleep(random.uniform(*think))
    finally:
        session.close()


def judge_worker(base, slug, coll, deadline, think, cid, numbers):
    session = make_session(base)
    try:
        # сессия судьи: выбор соревнования + логин admin/admin
        session.request('GET', f'/c/{slug}')
        session.request('POST', '/login',
                        body=f'username=admin&password=admin&next=%2Fmanual',
                        headers={'Content-Type': 'application/x-www-form-urlencoded'})
        accepted = 0
        while time.time() < deadline:
            action = random.choices(['active', 'races', 'mark'],
                                    weights=[40, 30, 30])[0]
            mark_ok = None
            if action == 'active':
                res = session.request('GET', f'/manual/active?cid={cid}')
                endpoint = 'manual-active'
            elif action == 'races':
                res = session.request('GET', f'/races/data?cid={cid}')
                endpoint = 'races-data'
            else:
                number = random.choice(numbers)
                res = session.request(
                    'POST', '/manual/action',
                    body=f'competition_id={cid}&number={number}&json=1',
                    headers={'Content-Type': 'application/x-www-form-urlencoded'})
                endpoint = 'manual-action'
                mark_ok = False
                if res['status'] == 200:
                    try:
                        if json.loads(res['body'].decode('utf-8')).get('ok'):
                            accepted += 1
                            mark_ok = True
                    except (ValueError, UnicodeDecodeError):
                        pass
            coll.add({'role': 'judge', 'endpoint': endpoint,
                      'accepted': mark_ok, **strip_body(res)})
            time.sleep(random.uniform(*think))
    finally:
        session.close()


def strip_body(res):
    out = dict(res)
    out.pop('body', None)
    return out


# --------------------------------------------------------------------------- #
# Метрики сервера через plink
# --------------------------------------------------------------------------- #
def parse_ssh_metrics(text):
    out = {}
    m = re.search(r'load average:\s*([0-9.,]+),\s*([0-9.,]+),\s*([0-9.,]+)', text)
    if m:
        out['load1'], out['load5'], out['load15'] = [float(x.replace(',', '.')) for x in m.groups()]
    m = re.search(r'Mem:\s+(\d+)\s+(\d+)\s+(\d+)', text)
    if m:
        out['mem_total_mb'] = int(m.group(1))
        out['mem_used_mb'] = int(m.group(2))
        out['mem_free_mb'] = int(m.group(3))
    lines = text.splitlines()
    for line in lines:
        if line.strip().startswith('Mem:'):
            parts = line.split()
            if len(parts) >= 7:
                out['mem_available_mb'] = int(parts[6])
    m = re.search(r'chrono-test\s+([0-9.]+)%\s+([0-9.]+)MiB\s*/\s*([0-9.]+)GiB', text)
    if m:
        out['container_cpu_pct'] = float(m.group(1))
        out['container_mem_mib'] = float(m.group(2))
        out['container_mem_limit_gib'] = float(m.group(3))
    return out


def ssh_metrics(args):
    if not args.plink or not args.ssh:
        return {}
    user, _, host = args.ssh.partition('@')
    cmd = args.ssh_command or 'uptime; free -m; docker stats --no-stream chrono-test'
    argv = [args.plink, '-ssh', '-l', user or 'root', '-pw', args.ssh_password or '',
            '-batch']
    if args.hostkey:
        argv += ['-hostkey', args.hostkey]
    argv += [host, cmd]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=40)
        text = (proc.stdout or '') + (proc.stderr or '')
        data = parse_ssh_metrics(text)
        if not data:
            data['raw'] = text.strip()[:2000]
        return data
    except Exception as ex:
        return {'error': f'{type(ex).__name__}: {ex}'}


# --------------------------------------------------------------------------- #
# Профиль
# --------------------------------------------------------------------------- #
def parse_profiles(raw):
    profiles = []
    for item in raw.split(','):
        item = item.strip()
        if not item:
            continue
        viewers, participants, judges = [int(x) for x in item.split('/')]
        profiles.append({'viewers': viewers, 'participants': participants, 'judges': judges})
    return profiles


def parse_target_map(raw):
    mapping = {}
    for chunk in raw.split(';'):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, _, targets = chunk.partition('=')
        values = [t.strip() for t in targets.split(',')]
        if values == ['']:
            values = []
        mapping[int(key.strip())] = values
    return mapping


def warmup(base, slug, targets, etags, lock):
    session = make_session(base)
    try:
        session.request('GET', f'/p/{slug}')
        for target in targets:
            q = ('?target=' + quote(target)) if target else ''
            res = session.request('GET', f'/p/{slug}/results{q}')
            if res['etag']:
                with lock:
                    etags[f'/p/{slug}/results{q}'] = res['etag']
            session.request('GET', f'/p/{slug}/results/chart{q}')
        session.request('GET', f'/p/{slug}/live')
    finally:
        session.close()


def run_profile(args, profile, targets):
    base = args.base_url.rstrip('/')
    duration = args.duration
    viewer_coll = Collector()
    judge_coll = Collector()
    etags = {}
    lock = threading.Lock()

    print(f"\n=== профиль {profile['viewers']}/{profile['participants']}/{profile['judges']} "
          f"(зрители/участники/судьи), {duration} с ===", flush=True)
    print(f"targets: {targets or ['<по умолчанию>']}", flush=True)

    server_before = ssh_metrics(args)
    warmup(base, args.slug, targets, etags, lock)

    numbers = getattr(args, 'judge_number_list', None) or list(range(1, 21))
    deadline = time.time() + duration
    threads = []
    for _ in range(profile['viewers']):
        t = threading.Thread(target=viewer_worker, daemon=True, args=(
            base, args.slug, targets, viewer_coll, etags, lock, deadline, args.viewer_think))
        t.start()
        threads.append(t)
    for _ in range(profile['judges']):
        t = threading.Thread(target=judge_worker, daemon=True, args=(
            base, args.slug, judge_coll, deadline, args.judge_think, args.cid, numbers))
        t.start()
        threads.append(t)
    started = time.time()
    for t in threads:
        t.join()
    elapsed = time.time() - started
    server_after = ssh_metrics(args)

    viewers = viewer_coll.summary()
    judges = judge_coll.summary()
    result = {
        'profile': profile,
        'duration_sec': round(elapsed, 1),
        'targets': targets,
        'viewers': viewers,
        'judges': judges,
        'server_before': server_before,
        'server_after': server_after,
    }
    print(f"зрители: {viewers['requests']} запр., ошибок {viewers['errors']}, "
          f"p50 {viewers['p50']} / p95 {viewers['p95']} / p99 {viewers['p99']} мс, "
          f"gzip {viewers['bytes_per_req']} Б/запрос, 304 {viewers['n304_share']}% "
          f"(условных {viewers['conditional_requests']}, из них 304 "
          f"{viewers['n304_share_conditional']}%)")
    print(f"судьи:   {judges['requests']} запр., ошибок {judges['errors']}, "
          f"p50 {judges['p50']} / p95 {judges['p95']} / p99 {judges['p99']} мс, "
          f"отметок {judges['marks']} принято {judges['accepted']}")
    if server_after:
        print(f"сервер:  load {server_after.get('load1')}/{server_after.get('load5')}/"
              f"{server_after.get('load15')}, "
              f"RAM {server_after.get('mem_used_mb')}/{server_after.get('mem_total_mb')} МБ, "
              f"контейнер {server_after.get('container_mem_mib')} МиБ "
              f"CPU {server_after.get('container_cpu_pct')}%")
    return result


def md_table(results):
    lines = [
        '| Профиль (зрит./уч./судьи) | Роль | Запросов | Ошибок | p50, мс | p95, мс | p99, мс | Байт/запрос | 304, % |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for r in results:
        p = r['profile']
        name = f"{p['viewers']}/{p['participants']}/{p['judges']}"
        for role, key in (('зрители', 'viewers'), ('судьи', 'judges')):
            s = r[key]
            lines.append(
                f"| {name} | {role} | {s['requests']} | {s['errors']} | {s['p50']} | "
                f"{s['p95']} | {s['p99']} | {s['bytes_per_req']} | {s['n304_share']} |")
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='PERF-16 матрица нагрузочных тестов')
    ap.add_argument('--base-url', default='http://test.hrono.cedor.ru')
    ap.add_argument('--slug', default='perf16-load')
    ap.add_argument('--cid', type=int, default=1)
    ap.add_argument('--profiles', default=DEFAULT_PROFILES)
    ap.add_argument('--target-map', default=DEFAULT_TARGET_MAP)
    ap.add_argument('--duration', type=int, default=60)
    ap.add_argument('--cooldown', type=int, default=0,
                    help='пауза между профилями, с (чтобы load average успел спасть)')
    ap.add_argument('--viewer-think', type=float, nargs=2, default=(0.4, 0.8),
                    metavar=('MIN', 'MAX'))
    ap.add_argument('--judge-think', type=float, nargs=2, default=(0.6, 1.0),
                    metavar=('MIN', 'MAX'))
    ap.add_argument('--judge-numbers', default='',
                    help='номера для POST-отметок, напр. 1-20')
    ap.add_argument('--plink', default=os.environ.get('PLINK', ''))
    ap.add_argument('--ssh', default='', help='hrono@192.168.88.48')
    ap.add_argument('--ssh-password', default=os.environ.get('CHRONO_SSH_PW', ''))
    ap.add_argument('--hostkey', default=os.environ.get('CHRONO_HOSTKEY', ''))
    ap.add_argument('--ssh-command', default=None)
    ap.add_argument('--json', default='')
    ap.add_argument('--seed', type=int, default=1612)
    args = ap.parse_args(argv)

    random.seed(args.seed)
    numbers = []
    raw_numbers = (args.judge_numbers or '').strip()
    if re.fullmatch(r'\d+-\d+', raw_numbers):
        lo, hi = [int(x) for x in raw_numbers.split('-')]
        numbers = list(range(lo, hi + 1))
    elif raw_numbers:
        numbers = [int(x) for x in raw_numbers.split(',') if x.strip()]
    if not numbers:
        numbers = list(range(1, 21))
    args.judge_number_list = numbers

    profiles = parse_profiles(args.profiles)
    target_map = parse_target_map(args.target_map)

    print(f"Стенд: {args.base_url}  соревнование: {args.slug}  cid={args.cid}")
    print(f"Профили: {[(p['viewers'], p['participants'], p['judges']) for p in profiles]}")
    results = []
    for index, profile in enumerate(profiles):
        targets = target_map.get(profile['participants'], [])
        results.append(run_profile(args, profile, targets))
        if index < len(profiles) - 1 and args.cooldown > 0:
            print(f'... пауза {args.cooldown} с перед следующим профилем', flush=True)
            time.sleep(args.cooldown)

    table = md_table(results)
    print('\n' + table + '\n')
    if args.json:
        payload = {
            'generated_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
            'base_url': args.base_url,
            'slug': args.slug,
            'duration_sec': args.duration,
            'profiles': results,
        }
        with open(args.json, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f'JSON: {args.json}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
