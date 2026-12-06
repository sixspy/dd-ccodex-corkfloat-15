"""corkfloat-15 · 争用脚本 race_cf_f15_hold。

并发打「装柜放行」，验证扣留装柜锁 + 唯一索引收敛为「只成一单」：
- 同柜多请求 → 正式装柜单恰 1 条、柜门恰开 1 次；
- 同扣留多请求 → 同上。

用法（进程内，默认，临时库，不碰现网数据）：
    .venv/bin/python scripts/race_cf_f15_hold.py
    .venv/bin/python scripts/race_cf_f15_hold.py --rounds 5 --workers 16

用法（打到已起栈的现网服务，会先建一条客诉扣留并结案）：
    .venv/bin/python scripts/race_cf_f15_hold.py --base-url http://127.0.0.1:13540
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]


class Http:
    """最小 HTTP 客户端；进程内模式可注入 call_fn 直接打 TestClient。"""

    def __init__(
        self,
        base_url: str = "",
        call_fn: Callable[[str, str, dict | None], tuple[int, dict]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = ""
        self._call_fn = call_fn

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        if self._call_fn is not None:
            return self._call_fn(method, path, body)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Content-Type": "application/json",
                **({"X-Token": self.token} if self.token else {}),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def login(self, user: str = "corker", password: str = "float-demo") -> None:
        code, data = self.call("POST", "/api/login", {"username": user, "password": password})
        if code != 200:
            raise SystemExit(f"登录失败: {code} {data}")
        self.token = data["token"]


def prepare_target(http: Http, tag: str) -> tuple[int, int]:
    """在最新垛位上受理客诉 → 开扣留 → 结案，返回 (stack_id, closed_hold_id)。"""
    code, stacks = http.call("GET", "/api/stacks")
    if code != 200 or not stacks.get("items"):
        raise SystemExit("无成品垛位，无法准备争用场景")
    stack_id = int(stacks["items"][-1]["id"])
    complaint_code = f"CMP-RACE-{tag}"
    hold_code = f"HOLD-RACE-{tag}"
    code, c = http.call(
        "POST",
        "/api/complaints",
        {"complaint_code": complaint_code, "customer": "争用演练", "stack_id": stack_id},
    )
    if code != 200:
        raise SystemExit(f"受理客诉失败: {code} {c}")
    cid = int(c["item"]["id"])
    code, h = http.call("POST", "/api/holds", {"hold_code": hold_code, "complaint_id": cid})
    if code != 200:
        raise SystemExit(f"开扣留失败: {code} {h}")
    hid = int(h["item"]["id"])
    code, closed = http.call("POST", f"/api/holds/{hid}/close", {"note": "争用场景准备"})
    if code != 200:
        raise SystemExit(f"结案失败: {code} {closed}")
    return stack_id, hid


def formal_for_hold(http: Http, hold_id: int) -> int:
    code, data = http.call("GET", "/api/loads")
    if code != 200:
        raise SystemExit(f"读装柜单失败: {code} {data}")
    return len(
        [r for r in data.get("items", []) if int(r["hold_id"]) == hold_id and int(r["formal"]) == 1]
    )


def door_opens(http: Http, container: str) -> int:
    code, data = http.call("GET", "/api/doors")
    if code != 200:
        raise SystemExit(f"读柜门失败: {code} {data}")
    return len(
        [
            d
            for d in data.get("items", [])
            if d["container_code"] == container and int(d.get("valid_opened") or 0) == 1
        ]
    )


def race_release(http: Http, hold_id: int, tag: str, workers: int) -> int:
    container = f"CTR-RACE-{tag}"
    barrier = threading.Barrier(workers)

    def fire(i: int) -> int:
        barrier.wait()
        code, _ = http.call(
            "POST",
            "/api/loads/release",
            {
                "load_code": f"LOAD-RACE-{tag}-{i}",
                "hold_id": hold_id,
                "container_code": container,
                "grains": 10,
            },
        )
        return code

    with ThreadPoolExecutor(max_workers=workers) as ex:
        codes = list(ex.map(fire, range(workers)))

    ok = len([c for c in codes if c == 200])
    print(f"  并发 {workers}: 2xx={ok} 非2xx={workers - ok}")
    print(f"  该扣留正式装柜单 = {formal_for_hold(http, hold_id)}")
    print(f"  柜门有效放行 = {door_opens(http, container)}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="扣留未结却装柜 · 争用收敛脚本")
    ap.add_argument("--base-url", default="", help="在线服务地址；留空则进程内起临时库")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    if args.base_url:
        http = Http(args.base_url)
        http.login()
    else:
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        os.environ["CORKFLOAT_DB"] = path
        sys.path.insert(0, str(ROOT))
        from fastapi.testclient import TestClient

        from app import app

        client = TestClient(app)

        def call_fn(method: str, p: str, body: dict | None = None):
            r = client.request(method, p, headers={"X-Token": http.token}, json=body)
            return r.status_code, r.json()

        http = Http(call_fn=call_fn)
        http.login()
        print(f"临时库 {path}")

    failures = 0
    for r in range(args.rounds):
        tag = f"{int(time.time() * 1000)}-{r}"
        stack_id, hold_id = prepare_target(http, tag)
        print(f"第 {r + 1} 轮 · 垛位 {stack_id} · 结案扣留 {hold_id}")
        ok = race_release(http, hold_id, tag, args.workers)
        if ok != 1 or formal_for_hold(http, hold_id) != 1:
            failures += 1
            print("  ✗ 未收敛（应恰成一单）")
        else:
            print("  ✓ 只成一单")

    if failures:
        print(f"FAIL: {failures}/{args.rounds} 轮未收敛")
        return 1
    print(f"PASS: {args.rounds} 轮并发均只成一单")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
