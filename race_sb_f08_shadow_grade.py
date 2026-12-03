#!/usr/bin/env python3
"""saltbrine-08 并发双请求脚本：争用「分级对账锁」双改绿栏。

用法（先起服务）：
    SALTBRINE_BASE=http://127.0.0.1:13140 python3 race_sb_f08_shadow_grade.py

脚本以两个并发线程同时签发正式分级证（都会尝试刷新绿栏累计）。
甲路径正确性口径下，分级对账锁须保证：
  - 恰好一个请求成功（200），另一个被锁拒绝（409 / RECON_LOCK_CONTENTION）；
  - 两个都成功即判事故（退出码 2）。
本脚本只读环境、不污染既有库；建议指向一次性测试库。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("SALTBRINE_BASE", "http://127.0.0.1:13140").rstrip("/")
USERNAME = os.environ.get("SALTBRINE_USER", "salter")
PASSWORD = os.environ.get("SALTBRINE_PASS", "brine-demo")


def _request(method: str, path: str, token: str | None = None, body: dict | None = None):
    url = BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Saltbrine-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8"))
        except Exception:
            payload = {}
        return e.code, payload


def login() -> str:
    status, body = _request(
        "POST", "/api/auth/login", body={"username": USERNAME, "password": PASSWORD}
    )
    if status != 200:
        raise RuntimeError(f"登录失败 {status}: {body}")
    return body["token"]


def _make_seal(token: str, pool: str) -> int:
    """走完整链路造一张已封存快照，返回 brine_seal_id。"""
    _, evap = _request(
        "POST",
        "/api/evap/readings/manual",
        token,
        {
            "pool_code": pool,
            "brix_value": 21.0,
            "surface_temp_c": 30.0,
        },
    )
    evap_id = evap["item"]["id"]
    status, seal = _request(
        "POST", "/api/seal/create", token, {"evap_reading_id": evap_id, "witness": "竞态脚本"}
    )
    if status != 200:
        raise RuntimeError(f"封存失败 {status}: {seal}")
    return seal["item"]["id"]


def issue_grade(token: str, seal_id: int, net_ton: float) -> dict:
    status, body = _request(
        "POST",
        "/api/crystal/issue",
        token,
        {
            "brine_seal_id": seal_id,
            "grade_class": "优级",
            "net_ton": net_ton,
            "moisture_pct": 0.18,
        },
    )
    return {"status": status, "body": body}


def main() -> int:
    token = login()
    seal_a = _make_seal(token, "ZF-RACE-SA")
    seal_b = _make_seal(token, "ZF-RACE-SB")
    barrier = threading.Barrier(2)

    def worker(seal_id: int, ton: float) -> dict:
        barrier.wait()
        return issue_grade(token, seal_id, ton)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, seal_a, 5.0)
        f2 = pool.submit(worker, seal_b, 7.0)
        r1, r2 = f1.result(), f2.result()

    print("请求A:", json.dumps(r1, ensure_ascii=False))
    print("请求B:", json.dumps(r2, ensure_ascii=False))

    wins = [r for r in (r1, r2) if r["status"] == 200]
    losses = [r for r in (r1, r2) if r["status"] != 200]

    if len(wins) == 1 and len(losses) == 1:
        code = (losses[0]["body"].get("detail") or {}).get("code")
        if code == "RECON_LOCK_CONTENTION":
            print("结果: 分级对账锁生效，一成一败，绿栏无双计。")
            return 0
        print(f"结果: 败因码异常: {code}")
        return 3

    print("结果: 双改绿栏皆成，分级对账锁失效（事故复现）。")
    return 2


if __name__ == "__main__":
    sys.exit(main())
