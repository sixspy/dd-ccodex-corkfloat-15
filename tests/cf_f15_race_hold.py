"""corkfloat-15 · 争用双放双成。

并发两条放行请求命中同一柜/同一扣留时，只允许一条成（正式装柜单恰为 1，柜门恰开 1）。
锁「扣留装柜锁」+ 唯一索引双兜底；乙方案的拦截匣转正同样受此约束。
"""
from __future__ import annotations

import os
import tempfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["CORKFLOAT_DB"] = _tmp.name

from app import app, conn  # noqa: E402
from backend.db import bootstrap  # noqa: E402


@pytest.fixture(scope="module")
def client():
    bootstrap()
    with TestClient(app) as c:
        yield c


def _login(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    return {"X-Token": r.json()["token"]}


def _closed_hold_on_stack_2(client, h, tag: str) -> int:
    c = client.post(
        "/api/complaints",
        headers=h,
        json={"complaint_code": f"CMP-RC-{tag}", "customer": "测试客户", "stack_id": 2},
    )
    assert c.status_code == 200, c.text
    cid = c.json()["item"]["id"]
    r = client.post("/api/holds", headers=h, json={"hold_code": f"HOLD-RC-{tag}", "complaint_id": cid})
    assert r.status_code == 200, r.text
    hid = r.json()["item"]["id"]
    assert client.post(f"/api/holds/{hid}/close", headers=h).status_code == 200
    return hid


def _formal_for_hold(client, h, hold_id: int) -> int:
    items = client.get("/api/loads", headers=h).json()["items"]
    return len([x for x in items if x["hold_id"] == hold_id and int(x["formal"]) == 1])


def _door_opens(client, h, container: str) -> int:
    doors = client.get("/api/doors", headers=h).json()["items"]
    return len([d for d in doors if d["container_code"] == container and d["valid_opened"] == 1])


def test_race_same_container_only_one_wins(client):
    """两请求同柜不同单号：正式单恰 1，柜门恰开 1。"""
    h = _login(client)
    hid = _closed_hold_on_stack_2(client, h, "A")
    before = _formal_for_hold(client, h, hid)

    def fire(code: str):
        return client.post(
            "/api/loads/release",
            headers=h,
            json={"load_code": code, "hold_id": hid, "container_code": "CTR-RC-A", "grains": 20},
        )

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(fire, [f"LOAD-RC-A{i}" for i in range(8)]))

    ok = [r for r in results if r.status_code == 200]
    assert len(ok) == 1, [r.status_code for r in results]
    assert _formal_for_hold(client, h, hid) == before + 1
    assert _door_opens(client, h, "CTR-RC-A") == 1


def test_race_same_hold_different_containers_only_one_wins(client):
    """同扣留不同柜：一扣留一正式单，只成一。"""
    h = _login(client)
    hid = _closed_hold_on_stack_2(client, h, "B")
    before = _formal_for_hold(client, h, hid)

    def fire(i: int):
        return client.post(
            "/api/loads/release",
            headers=h,
            json={"load_code": f"LOAD-RC-B{i}", "hold_id": hid, "container_code": f"CTR-RC-B{i}", "grains": 20},
        )

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(fire, range(8)))

    assert len([r for r in results if r.status_code == 200]) == 1, [r.status_code for r in results]
    assert _formal_for_hold(client, h, hid) == before + 1


def test_race_apply_intercept_only_one_wins(client):
    """结案后的拦截匣并发转正：只成一条。"""
    h = _login(client)
    hid = _closed_hold_on_stack_2(client, h, "C")
    itc = client.post(
        "/api/loads/intercept",
        headers=h,
        json={"hold_id": hid, "container_code": "CTR-RC-C", "grains": 20},
    )
    # 该扣留已结案，拦截会拒绝；改为直接造一条拦截行
    intercept_id = None
    if itc.status_code == 200:
        intercept_id = itc.json()["item"]["id"]
    else:
        c = conn()
        c.execute(
            """
            INSERT INTO loading_intercepts(hold_id, stack_id, container_code, grains,
              status, requested_at, operator, note)
            VALUES(?, 2, 'CTR-RC-C', 20, '拦截中', '2024-08-01T00:00:00Z', 'corker', '')
            """,
            (hid,),
        )
        c.commit()
        r = c.execute("SELECT id FROM loading_intercepts ORDER BY id DESC LIMIT 1").fetchone()
        intercept_id = r["id"]

    def fire(i: int):
        return client.post(
            f"/api/loads/intercepts/{intercept_id}/apply",
            headers=h,
            json={"intercept_id": intercept_id, "load_code": f"LOAD-RC-C{i}"},
        )

    before = _formal_for_hold(client, h, hid)
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(fire, range(8)))
    assert len([r for r in results if r.status_code == 200]) == 1, [r.status_code for r in results]
    assert _formal_for_hold(client, h, hid) == before + 1
    assert _door_opens(client, h, "CTR-RC-C") == 1
