"""corkfloat-15 巡页：扣留页 / 装柜页 / 客诉页 / 总览页 / 登录页。

在真实起栈（SQLite 临时库）上逐页抓取 API 与静态资源，验证五页可达、
装柜页口径由服务端下发、未结案扣留不会在页面上被刷成可放。
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["CORKFLOAT_DB"] = _tmp.name

from app import app  # noqa: E402
from backend.db import bootstrap  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


@pytest.fixture(scope="module")
def client():
    bootstrap()
    with TestClient(app) as c:
        yield c


def _login(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def test_login_page_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "软木塞浮选分选" in r.text
    assert "/static/js/views/hold_desk.js" in r.text
    assert "/static/js/views/load_desk.js" in r.text


def test_dashboard_page(client):
    h = _login(client)
    d = client.get("/api/dashboard", headers=h).json()["data"]
    assert d["open_holds"] >= 1
    assert d["releases"] == 0
    assert d["stages"][-1]["code"] == "load"
    assert d["stages"][-2]["code"] == "hold"


def test_complaint_page(client):
    h = _login(client)
    items = client.get("/api/complaints", headers=h).json()["items"]
    assert {x["complaint_code"] for x in items} >= {"CMP-001", "CMP-002"}
    assert any(x["status"] == "受理中" for x in items)


def test_hold_page(client):
    h = _login(client)
    holds = client.get("/api/holds", headers=h).json()["items"]
    assert {x["hold_code"] for x in holds} >= {"HOLD-001", "HOLD-002"}
    board = client.get("/api/loads/board", headers=h).json()["items"]
    blocked = [s for s in board if not s["loadable"]]
    assert blocked and all("未结案" in s["blocked_reason"] for s in blocked)


def test_load_page(client):
    h = _login(client)
    board = client.get("/api/loads/board", headers=h).json()["items"]
    # 服务端下发的 loadable 与 loadable 字段文案一致
    for s in board:
        assert s["loadable"] is (s["open_holds"] == 0)
    loads = client.get("/api/loads", headers=h).json()
    assert loads["items"] == []
    assert client.get("/api/doors", headers=h).json()["items"] == []


def test_static_assets_served(client):
    for asset in (
        "/static/js/app.js",
        "/static/js/api.js",
        "/static/js/views/hold_desk.js",
        "/static/js/views/load_desk.js",
        "/static/css/app.css",
    ):
        r = client.get(asset)
        assert r.status_code == 200, asset
        assert len(r.content) > 0


def test_frontend_does_not_hardcode_loadable():
    """装柜页不得在前端把未结案刷成可放：只从 API loadable 读取。"""
    js = (FRONTEND / "js" / "views" / "load_desk.js").read_text(encoding="utf-8")
    assert "loadable" in js
    assert re.search(r"if \(!st \|\| !st\.loadable \|\| !st\.release_hold_id\)", js), (
        "提交前须用服务端 loadable 与 release_hold_id 二次校验"
    )
    hold_js = (FRONTEND / "js" / "views" / "hold_desk.js").read_text(encoding="utf-8")
    assert ".loadBoard()" in hold_js


def test_api_routes_registered(client):
    paths = {r.path for r in app.routes}
    for p in (
        "/api/complaints",
        "/api/holds",
        "/api/holds/{hold_id}/close",
        "/api/loads",
        "/api/loads/board",
        "/api/loads/release",
        "/api/loads/intercept",
        "/api/loads/intercepts/{intercept_id}/apply",
        "/api/doors",
    ):
        assert p in paths, p
