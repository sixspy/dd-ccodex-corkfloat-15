"""corkfloat-15 · 客诉扣留未结案禁放行装柜。

夹具「扣留未结却装柜」：未结案扣留下任何放行都必须失败 / 进拦截匣，且正式装柜单不增。
甲（结案事件与装柜放行同事务）与乙（放行进拦截匣、结案后原子放行）两条落库路径都覆盖。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["CORKFLOAT_DB"] = _tmp.name

from app import app  # noqa: E402
from backend.db import bootstrap  # noqa: E402


@pytest.fixture(scope="module")
def client():
    bootstrap()
    with TestClient(app) as c:
        yield c


def _login(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    assert r.status_code == 200
    return {"X-Token": r.json()["token"]}


def _releases(client: TestClient, h: dict) -> list:
    return client.get("/api/loads", headers=h).json()["items"]


def _board(client: TestClient, h: dict) -> list:
    return client.get("/api/loads/board", headers=h).json()["items"]


def _holds(client: TestClient, h: dict) -> list:
    return client.get("/api/holds", headers=h).json()["items"]


def test_seed_hold_blocks_load(client):
    """种子 HOLD-001（扣留中）对应 SK-001 不可装柜；HOLD-002（已结案）对应 SK-002 可装柜。"""
    h = _login(client)
    board = _board(client, h)
    by_stack = {s["id"]: s for s in board}
    assert by_stack[1]["loadable"] is False
    assert "扣留未结案" in by_stack[1]["blocked_reason"]
    assert by_stack[2]["loadable"] is True
    assert by_stack[2]["release_hold_id"] == 2
    for d in client.get("/api/doors", headers=h).json()["items"]:
        assert d["valid_opened"] == 0, "种子不得带已放行柜门"


def test_open_complaint_and_hold_then_load_blocked(client):
    h = _login(client)
    # 在可装柜垛位 2 上开一条新客诉并扣留
    r = client.post(
        "/api/complaints",
        headers=h,
        json={
            "complaint_code": "CMP-F15-A",
            "customer": "香槟厂C004",
            "stack_id": 2,
            "subject": "二次投诉",
            "severity": "严重",
        },
    )
    assert r.status_code == 200, r.text
    cid = r.json()["item"]["id"]
    r = client.post("/api/holds", headers=h, json={"hold_code": "HOLD-F15-A", "complaint_id": cid})
    assert r.status_code == 200, r.text
    hid = r.json()["item"]["id"]

    # 未结案：甲方案直放失败，正式装柜单不增
    before = len(_releases(client, h))
    r = client.post(
        "/api/loads/release",
        headers=h,
        json={"load_code": "LOAD-F15-A", "hold_id": hid, "container_code": "CTR-F15-A", "grains": 100},
    )
    assert r.status_code == 400, r.text
    assert "未结案" in r.json()["error"]
    assert len(_releases(client, h)) == before

    # 未结案：装柜页口径不可放
    board = {s["id"]: s for s in _board(client, h)}
    assert board[2]["loadable"] is False

    # 结案后才允许
    assert client.post(f"/api/holds/{hid}/close", headers=h).status_code == 200
    board = {s["id"]: s for s in _board(client, h)}
    assert board[2]["loadable"] is True
    r = client.post(
        "/api/loads/release",
        headers=h,
        json={"load_code": "LOAD-F15-A2", "hold_id": hid, "container_code": "CTR-F15-A", "grains": 100},
    )
    assert r.status_code == 200, r.text
    assert client.get("/api/doors", headers=h).json()["items"][0]["valid_opened"] == 1


def test_intercept_box_no_formal_release(client):
    """乙方案：未结案请求进拦截匣，正式装柜单为零。"""
    h = _login(client)
    holds = [x for x in _holds(client, h) if not x["closed"]]
    assert holds, "需要一条未结案扣留"
    hid = holds[0]["id"]
    before = len(_releases(client, h))
    r = client.post(
        "/api/loads/intercept",
        headers=h,
        json={"hold_id": hid, "container_code": "CTR-F15-B", "grains": 50, "note": "未结案"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["item"]["status"] == "拦截中"
    assert len(_releases(client, h)) == before, "正式装柜单不得因拦截而增加"

    # 未结案前转正也必须失败
    iid = r.json()["item"]["id"]
    r2 = client.post(
        f"/api/loads/intercepts/{iid}/apply",
        headers=h,
        json={"intercept_id": iid, "load_code": "LOAD-F15-B"},
    )
    assert r2.status_code == 400
    assert "未结案" in r2.json()["error"]
    assert len(_releases(client, h)) == before


def test_stacked_holds_block_until_all_closed(client):
    """垛位级禁装：结一条扣留，但同垛仍有 HOLD-001 未结，拦截匣转正仍失败。"""
    h = _login(client)
    before = len(_releases(client, h))
    r = client.post(
        "/api/complaints",
        headers=h,
        json={"complaint_code": "CMP-F15-C", "customer": "出口桶装C002", "stack_id": 1, "subject": "第三次"},
    )
    assert r.status_code == 200
    cid = r.json()["item"]["id"]
    r = client.post("/api/holds", headers=h, json={"hold_code": "HOLD-F15-C", "complaint_id": cid})
    assert r.status_code == 200
    hid = r.json()["item"]["id"]
    r = client.post(
        "/api/loads/intercept",
        headers=h,
        json={"hold_id": hid, "container_code": "CTR-F15-C", "grains": 80},
    )
    assert r.status_code == 200
    iid = r.json()["item"]["id"]
    client.post(f"/api/holds/{hid}/close", headers=h)
    r = client.post(
        f"/api/loads/intercepts/{iid}/apply",
        headers=h,
        json={"intercept_id": iid, "load_code": "LOAD-F15-C"},
    )
    assert r.status_code == 400
    assert "未结案扣留" in r.json()["error"]
    assert len(_releases(client, h)) == before


def test_closed_hold_intercept_atomic_release(client):
    """乙方案结案后由拦截匣原子转正：装柜单 + 柜门同事务。"""
    h = _login(client)
    before = len(_releases(client, h))
    r = client.post(
        "/api/complaints",
        headers=h,
        json={"complaint_code": "CMP-F15-D", "customer": "香槟厂C007", "stack_id": 2, "subject": "第四次"},
    )
    assert r.status_code == 200
    cid = r.json()["item"]["id"]
    r = client.post("/api/holds", headers=h, json={"hold_code": "HOLD-F15-D", "complaint_id": cid})
    assert r.status_code == 200
    hid = r.json()["item"]["id"]
    r = client.post(
        "/api/loads/intercept",
        headers=h,
        json={"hold_id": hid, "container_code": "CTR-F15-D", "grains": 60},
    )
    assert r.status_code == 200
    iid = r.json()["item"]["id"]
    assert client.post(f"/api/holds/{hid}/close", headers=h).status_code == 200
    r = client.post(
        f"/api/loads/intercepts/{iid}/apply",
        headers=h,
        json={"intercept_id": iid, "load_code": "LOAD-F15-D"},
    )
    assert r.status_code == 200, r.text
    assert len(_releases(client, h)) == before + 1
    doors = client.get("/api/doors", headers=h).json()["items"]
    assert any(d["container_code"] == "CTR-F15-D" and d["valid_opened"] == 1 for d in doors)
    assert client.get("/api/loads", headers=h).json()["intercepts"][0]["status"] == "已转正"


def test_viewer_cannot_release(client):
    h = _login(client)
    hv = {"X-Token": client.post("/api/login", json={"username": "viewer", "password": "float-demo"}).json()["token"]}
    holds = [x for x in _holds(client, h) if x["closed"]]
    hid = holds[0]["id"]
    r = client.post(
        "/api/loads/release",
        headers=hv,
        json={"load_code": "LOAD-VIEW", "hold_id": hid, "container_code": "CTR-VIEW", "grains": 10},
    )
    assert r.status_code == 401
