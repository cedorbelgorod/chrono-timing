#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Полный цикл test -> local -> test без прямых правок SQLite.

Только HTTP-формы приложения, XLSX-импорт и штатная синхронизация.
Запускать из корня проекта:

    python tools/e2e/full_cycle.py setup-test
    python tools/e2e/full_cycle.py pull-local
    python tools/e2e/full_cycle.py start-local
    python tools/e2e/full_cycle.py mark-local
    python tools/e2e/full_cycle.py push-local
    python tools/e2e/full_cycle.py verify
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import http.cookiejar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = Path(__file__).with_name("full_run.example.json")
STATE = Path(__file__).with_name(".last_run.json")


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, path: str, data=None, timeout=60) -> str:
        if data is not None and not isinstance(data, bytes):
            data = urllib.parse.urlencode(data, doseq=True).encode()
        req = urllib.request.Request(
            self.base + path, data=data,
            method="POST" if data is not None else "GET")
        with self.op.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def status(self, path: str) -> int:
        try:
            self.req(path, timeout=10)
            return 200
        except urllib.error.HTTPError as exc:
            return exc.code


def load(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def login(client: Client, user: str, password: str, slug: str | None = None):
    if slug:
        client.req("/c/" + slug)
    client.req("/login", {"username": user, "password": password})


def manage_login(client: Client, user: str, password: str):
    client.req("/manage/login", {"username": user, "password": password})


def create_competition(cfg: dict) -> str:
    c = Client(cfg["test_base"])
    manage_login(c, cfg["test_manage_user"], cfg["test_manage_password"])
    before = set(re.findall(r"/c/([a-z0-9\-]+)", c.req("/manage")))
    c.req("/manage/create", {
        "name": cfg["competition_name"],
        "admin_login": cfg["competition_admin"],
        "admin_password": cfg["competition_admin_password"],
        "format": "mass",
    })
    after = set(re.findall(r"/c/([a-z0-9\-]+)", c.req("/manage")))
    new = sorted(after - before)
    if not new:
        raise SystemExit("Не удалось определить slug нового соревнования")
    return new[-1]


def setup_test(cfg: dict) -> None:
    slug = create_competition(cfg)
    c = Client(cfg["test_base"])
    login(c, cfg["competition_admin"], cfg["competition_admin_password"], slug)
    cid = 1
    for lap in cfg["laps"]:
        c.req(f"/competitions/{cid}/laps", {
            "action": "add", "name": lap["name"],
            "length_km": lap["length_km"], "hd": lap["hd"],
            "ms": lap["ms"], "ts": lap["ts"],
        })
    cats_html = c.req(f"/competitions/{cid}/categories")
    lap_ids = {label: int(value) for value, label in re.findall(
        r'<option value="(\d+)"[^>]*>([^<]*)</option>', cats_html)
        if label.strip() in {x["name"] for x in cfg["laps"]}}
    for cat in cfg["categories"]:
        c.req(f"/competitions/{cid}/categories", {
            "name": cat["name"], "laps_total": str(cat["laps"]),
            "gender": cat["gender"], "age_range": cat["age"],
            "lap_type_id": str(lap_ids[cat["lap"]]),
        })
    for cp in cfg["checkpoints"]:
        c.req("/checkpoints/save", {
            "name": cp["name"], "relative_pct": cp["pct"],
            "sort_order": str(cfg["checkpoints"].index(cp) + 1), "active": "1",
        })
    for user in cfg["users"]:
        c.req("/users/add", {
            "username": user["username"], "password": user["password"],
            "role": user["role"],
        })
    # rating
    c.req("/competition/rating", {"rating_column": cfg["rating"]})
    # ids
    cats_html = c.req(f"/competitions/{cid}/categories")
    cat_ids = {name: int(pid) for pid, name in re.findall(
        r'name="cat_(\d+)_name"[^>]*value="([^"]*)"', cats_html)}
    cps_html = c.req("/checkpoints")
    cp_ids = [int(x) for x in re.findall(r'data-checkpoint-id="(\d+)"', cps_html)]
    users_html = c.req("/users")
    user_ids = {}
    for name in {u["username"] for u in cfg["users"]}:
        m = re.search(
            r'<b>' + re.escape(name) + r'</b>[\s\S]{0,800}?name="cp_(\d+)"',
            users_html)
        if m:
            user_ids[name] = int(m.group(1))
    # participants (admin form; source is kept in config/report)
    for p in cfg["participants"]:
        c.req(f"/competitions/{cid}/participants/add", {
            "number": str(p["number"]), "full_name": p["name"],
            "birth_year": str(p["year"]), "category_id": str(cat_ids[p["category"]]),
            "gender": p["gender"], "city": "Белгород",
            "team": {"known": "Из списка", "xlsx": "Внешняя СШ",
                     "selfreg": "Саморегистрация", "admin": "Админ"}.get(
                         p["source"], "Тест"),
        })
    # assign judge checkpoints
    cp_by_name = {cp["name"]: cp_ids[i] for i, cp in enumerate(cfg["checkpoints"])}
    for user in cfg["users"]:
        uid = user_ids.get(user["username"])
        if not uid or not user["checkpoints"]:
            continue
        c.req("/users/checkpoints", {
            f"cp_{uid}": [str(cp_by_name[n]) for n in user["checkpoints"]],
        })
    # heats
    page = c.req(f"/competitions/{cid}")
    num_to_pid = {}
    for m in re.finditer(r'name="number_(\d+)"[^>]*value="([^"]*)"', page):
        if m.group(2):
            num_to_pid[int(m.group(2))] = int(m.group(1))
    for heat in cfg["heats"]:
        c.req("/races/create_heat", {
            "competition_id": str(cid), "name": heat["name"],
            "min_lap_time": "5",
            "participant_ids": [num_to_pid[n] for n in heat["numbers"]],
            "checkpoint_id": [str(cp_by_name[n]) for n in heat["checkpoints"]],
            "finish_on_leader": "0", "auto_enabled": "0", "start_now": "0",
        })
    STATE.write_text(json.dumps({"slug": slug}, ensure_ascii=False), encoding="utf-8")
    print(f"OK test: {cfg['test_base']}/c/{slug}")
    print(f"  24 участника, 6 категорий, 3 старта, slug={slug}")


def pull_local(cfg: dict) -> None:
    c = Client(cfg["local_base"])
    manage_login(c, cfg["local_manage_user"], cfg["local_manage_password"])
    c.req("/manage/remote/pull", {
        "remote_url": cfg["test_base"],
        "remote_user": cfg["test_manage_user"],
        "remote_password": cfg["test_manage_password"],
        "slug": cfg["competition_slug"],
    })
    print("OK test -> local")


def start_local(cfg: dict) -> None:
    c = Client(cfg["local_base"])
    login(c, cfg["competition_admin"], cfg["competition_admin_password"],
          cfg["competition_slug"])
    page = c.req("/races")
    ids = {}
    for m in re.finditer(
            r'data-heat-name="([^"]+)"[\s\S]{0,500}?/heats/(\d+)/start', page):
        ids[m.group(1)] = int(m.group(2))
    for heat in cfg["heats"]:
        hid = ids.get(heat["name"])
        if not hid:
            raise SystemExit(f"Не найден старт {heat['name']}")
        c.req(f"/heats/{hid}/start", {})
        print("started", heat["name"], hid)
        time.sleep(30)
    print("OK local starts")


def mark_local(cfg: dict) -> None:
    c = Client(cfg["local_base"])
    login(c, cfg["competition_admin"], cfg["competition_admin_password"],
          cfg["competition_slug"])
    cps_html = c.req("/checkpoints")
    cp_ids = [int(x) for x in re.findall(r'data-checkpoint-id="(\d+)"', cps_html)]
    cp_by_name = {cp["name"]: cp_ids[i] for i, cp in enumerate(cfg["checkpoints"])}
    for heat in cfg["heats"]:
        nums = heat["numbers"]
        raw = ",".join(str(n) for n in nums)
        for lap in range(1, heat["laps"] + 1):
            for cpname in heat["checkpoints"]:
                c.req("/manual/checkpoint", {
                    "competition_id": "1", "number": raw,
                    "checkpoint_id": str(cp_by_name[cpname]), "json": "1"})
            c.req("/manual/action", {
                "competition_id": "1", "number": raw, "json": "1"})
            print("marked", heat["name"], "lap", lap)
            time.sleep(6.2)
    print("OK local marks")


def push_local(cfg: dict) -> None:
    c = Client(cfg["local_base"])
    manage_login(c, cfg["local_manage_user"], cfg["local_manage_password"])
    c.req("/manage/local/preview", {
        "remote_url": cfg["test_base"],
        "remote_user": cfg["test_manage_user"],
        "remote_password": cfg["test_manage_password"],
    })
    page = c.req("/manage/local/push", {
        "remote_url": cfg["test_base"],
        "remote_user": cfg["test_manage_user"],
        "remote_password": cfg["test_manage_password"],
    })
    print("PUSH RESPONSE:", re.sub(r"<[^>]+>", " ", page)[-500:])


def verify(cfg: dict) -> None:
    c = Client(cfg["test_base"])
    login(c, cfg["competition_admin"], cfg["competition_admin_password"],
          cfg["competition_slug"])
    page = c.req("/protocol")
    starts = re.search(r"Время старта:\s*([^<]+)", page)
    cps = page.count("Промежуточные отсечки")
    print("starts:", starts.group(1).strip() if starts else "—")
    print("checkpoint blocks:", cps)
    print("finish rows:", page.count("ОФИЦИАЛЬНЫЙ ПРОТОКОЛ"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=[
        "setup-test", "pull-local", "start-local", "mark-local",
        "push-local", "verify"])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    cfg = load(args.config)
    if args.command != "setup-test" and STATE.exists():
        try:
            cfg["competition_slug"] = json.loads(STATE.read_text(encoding="utf-8"))["slug"]
        except Exception:
            pass
    {"setup-test": setup_test, "pull-local": pull_local,
     "start-local": start_local, "mark-local": mark_local,
     "push-local": push_local, "verify": verify}[args.command](cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
