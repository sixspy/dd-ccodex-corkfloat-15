"""corkfloat-15 · 假已结案 / 假可装柜 / 假柜门已放 三类幻象。

- 假已结案：closed=1 但状态未结或结案时间空 → 仍视为未结案，禁止放行。
- 假可装柜：装柜页/客户端声称可放，服务端 board 必须按真结案重算，未结案刷不成可放。
- 假柜门已放：柜门台账伪造 opened=1 但未绑定有效正式装柜单 → 不生效。
"""
from __future__ import annotations

import os
import tempfile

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
    assert r.status_code == 200
    return {"X-Token": r.json()["token"]}


def _make_hold(client, h, *, complaint_code, hold_code, stack_id) -> tuple[int, int]:
    c = client.post(
        "/api/complaints",
        headers=h,
        json={"complaint_code": complaint_code, "customer": "测试客户", "stack_id": stack_id},
    )
    assert c.status_code == 200, c.text
    cid = c.json()["item"]["id"]
    r = client.post("/api/holds", headers=h, json={"hold_code": hold_code, "complaint_id": cid})
    assert r.status_code == 200, r.text
    return cid, r.json()["item"]["id"]


def test_fake_closed_flag_alone_does_not_unlock(client):
    """假已结案：只置 closed=1，不改状态与时间 → 放行失败。"""
    h = _login(client)
    _, hid = _make_hold(client, h, complaint_code="CMP-MG-1", hold_code="HOLD-MG-1", stack_id=2)
    c = conn()
    c.execute("UPDATE production_holds SET closed=1 WHERE id=?", (hid,))
    c.commit()

    board = {s["id"]: s for s in client.get("/api/loads/board", headers=h).json()["items"]}
    assert board[2]["loadable"] is False, "假 closed 不得刷成可装柜"

    before = len(client.get("/api/loads", headers=h).json()["items"])
    r = client.post(
        "/api/loads/release",
        headers=h,
        json={"load_code": "LOAD-MG-1", "hold_id": hid, "container_code": "CTR-MG-1", "grains": 10},
    )
    assert r.status_code == 400
    assert "未结案" in r.json()["error"]
    assert len(client.get("/api/loads", headers=h).json()["items"]) == before

    # 装柜页也不接受拦截匣之外的放行
    r2 = client.post(
        "/api/loads/intercept",
        headers=h,
        json={"hold_id": hid, "container_code": "CTR-MG-1", "grains": 10},
    )
    assert r2.status_code in (200, 400)
    assert len(client.get("/api/loads", headers=h).json()["items"]) == before


def test_fake_closed_with_blank_time_still_held(client):
    """假已结案：closed=1 + 状态已结案，但结案时间空 → 仍拦截。"""
    h = _login(client)
    _, hid = _make_hold(client, h, complaint_code="CMP-MG-2", hold_code="HOLD-MG-2", stack_id=2)
    c = conn()
    c.execute(
        "UPDATE production_holds SET closed=1, status='已结案', closed_at='' WHERE id=?", (hid,)
    )
    c.commit()
    board = {s["id"]: s for s in client.get("/api/loads/board", headers=h).json()["items"]}
    assert board[2]["loadable"] is False
    r = client.post(
        "/api/loads/release",
        headers=h,
        json={"load_code": "LOAD-MG-2", "hold_id": hid, "container_code": "CTR-MG-2", "grains": 10},
    )
    assert r.status_code == 400


def test_fake_release_row_is_not_trusted(client):
    """假可装柜：即便库里出现一条 formal=0 的「放行」行，也不计为正式装柜。"""
    h = _login(client)
    _, hid = _make_hold(client, h, complaint_code="CMP-MG-3", hold_code="HOLD-MG-3", stack_id=2)
    c = conn()
    c.execute(
        """
        INSERT INTO loading_releases(load_code, hold_id, stack_id, container_code, grains,
          status, formal, released_at, operator)
        VALUES('LOAD-FAKE', ?, 2, 'CTR-FAKE', 10, '已放行', 0, '2024-08-01T00:00:00Z', 'shadow')
        """,
        (hid,),
    )
    c.commit()
    items = client.get("/api/loads", headers=h).json()["items"]
    formal = [x for x in items if int(x["formal"]) == 1]
    assert not any(x["load_code"] == "LOAD-FAKE" for x in formal)
    r = client.post(
        "/api/loads/release",
        headers=h,
        json={"load_code": "LOAD-MG-3", "hold_id": hid, "container_code": "CTR-FAKE", "grains": 10},
    )
    assert r.status_code == 400, "假放行行不得占住柜号"


def test_fake_open_door_not_effective(client):
    """假柜门已放：container_doors 写入 opened=1 但无有效正式装柜单 → door_state 仍关闭。"""
    h = _login(client)
    c = conn()
    c.execute(
        """
        INSERT INTO container_doors(container_code, load_id, opened, state, at, operator, note)
        VALUES('CTR-DOOR-FAKE', NULL, 1, '已放行', '2024-08-01T00:00:00Z', 'shadow', '')
        """
    )
    c.commit()
    doors = client.get("/api/doors", headers=h).json()["items"]
    row = next(d for d in doors if d["container_code"] == "CTR-DOOR-FAKE")
    assert row["valid_opened"] == 0

    from backend import hold_load_flow

    assert hold_load_flow.door_state(c, "CTR-DOOR-FAKE") == "关闭"
