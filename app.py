"""corkfloat · 软木塞浮选分选台 FastAPI 入口。"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import (
    aperture_flow,
    blank_flow,
    complaint_flow,
    cork_ref,
    density_stub,
    float_seal_flow,
    hold_load_flow,
    identity,
    mutex,
    optic_stub,
    reports_svc,
    ship_flow,
    stack_flow,
    steam_flow,
    store,
)
from backend.db import bootstrap, db_path
from backend.rules import RuleError

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"

app = FastAPI(title="软木塞浮选分选台", version="1.0.0")

# 每个工作线程一枚独立 SQLite 连接：装柜放行等写路径在事务/锁上互不共享句柄。
# key = (库路径, 线程 id)，库路径变化（测试换库）时自然隔离。
_conn_lock = threading.Lock()
_conns: dict[tuple[str, int], sqlite3.Connection] = {}


def conn() -> sqlite3.Connection:
    key = (str(db_path()), threading.get_ident())
    with _conn_lock:
        c = _conns.get(key)
        if c is None:
            c = bootstrap()
            _conns[key] = c
        return c


def reset_connections() -> None:
    """测试换库时清空线程局部连接池。"""
    with _conn_lock:
        for c in _conns.values():
            try:
                c.close()
            except Exception:
                pass
        _conns.clear()


@app.on_event("startup")
def _startup() -> None:
    conn()


def _token(authorization: str | None = None, x_token: str | None = None) -> str | None:
    if x_token:
        return x_token
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def _user(authorization: str | None = None, x_token: str | None = None, write: bool = False):
    try:
        return identity.require(_token(authorization, x_token), write=write)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.exception_handler(RuleError)
async def _rule_err(_: Request, exc: RuleError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.exception_handler(PermissionError)
async def _perm_err(_: Request, exc: PermissionError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=401)


class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def api_login(body: LoginBody):
    try:
        return {"ok": True, **identity.login(conn(), body.username, body.password)}
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.post("/api/logout")
def api_logout(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    identity.logout(_token(authorization, x_token))
    return {"ok": True}


@app.get("/api/me")
def api_me(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    u = identity.current(_token(authorization, x_token))
    if not u:
        raise HTTPException(401, "未登录")
    return {"ok": True, "user": u}


@app.get("/api/health")
def api_health():
    n = conn().execute("SELECT COUNT(*) AS c FROM cork_blanks").fetchone()["c"]
    return {"ok": True, "blanks": n, "product": "corkfloat", "port_hint": 13540}


@app.get("/api/dashboard")
def api_dashboard(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "data": reports_svc.dashboard(conn())}


@app.get("/api/handbook")
def api_handbook(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "data": reports_svc.handbook(conn())}


@app.get("/api/ref/density")
def api_ref_density(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "bands": cork_ref.DENSITY_BANDS}


@app.get("/api/ref/aperture")
def api_ref_aperture(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "table": cork_ref.NOMINAL_APERTURE_TABLE[:60]}


@app.get("/api/blanks")
def api_list_blanks(authorization: str | None = Header(None), x_token: str | None = Header(None), status: str | None = None):
    _user(authorization, x_token)
    return {"ok": True, "items": blank_flow.list_blanks(conn(), status)}


class BlankRegister(BaseModel):
    batch_code: str
    forest_lot: str
    grain_count: int
    nominal_mm: float
    note: str = ""
    origin_year: int = 2024


@app.post("/api/blanks")
def api_register_blank(
    body: BlankRegister,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = blank_flow.register_blank(
        conn(),
        batch_code=body.batch_code,
        forest_lot=body.forest_lot,
        grain_count=body.grain_count,
        nominal_mm=body.nominal_mm,
        operator=u["username"],
        note=body.note,
        origin_year=body.origin_year,
    )
    return {"ok": True, "item": item}


@app.post("/api/blanks/{blank_id}/ready")
def api_blank_ready(
    blank_id: int,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    return {"ok": True, "item": blank_flow.promote_blank_status(conn(), blank_id, u["username"])}


@app.get("/api/blanks/{blank_id}")
def api_blank_detail(
    blank_id: int,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    _user(authorization, x_token)
    return {"ok": True, "data": reports_svc.blank_report(conn(), blank_id)}


@app.get("/api/tanks")
def api_tanks(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": float_seal_flow.list_tanks(conn())}


class FloatOpen(BaseModel):
    run_code: str
    blank_id: int
    tank_id: int


@app.post("/api/float/runs")
def api_float_open(
    body: FloatOpen,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = float_seal_flow.open_float_run(
        conn(), run_code=body.run_code, blank_id=body.blank_id, tank_id=body.tank_id, operator=u["username"]
    )
    return {"ok": True, "item": item}


class SealDraft(BaseModel):
    seal_code: str
    run_id: int
    measured_rd: float
    density_grade: str
    note: str = ""


@app.post("/api/float/seals")
def api_seal_draft(
    body: SealDraft,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = float_seal_flow.record_seal_draft(
        conn(),
        seal_code=body.seal_code,
        run_id=body.run_id,
        measured_rd=body.measured_rd,
        density_grade=body.density_grade,
        operator=u["username"],
        note=body.note,
    )
    return {"ok": True, "item": item}


@app.post("/api/float/seals/{seal_id}/finalize")
def api_seal_final(
    seal_id: int,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    return {"ok": True, "item": float_seal_flow.finalize_seal(conn(), seal_id, u["username"])}


@app.get("/api/float/seals")
def api_list_seals(
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
    blank_id: int | None = None,
):
    _user(authorization, x_token)
    return {"ok": True, "items": float_seal_flow.list_seals(conn(), blank_id)}


class PickDraft(BaseModel):
    pick_code: str
    blank_id: int
    target_mm: float
    measured_mm: float
    ovality_pct: float


@app.post("/api/aperture/picks")
def api_pick_draft(
    body: PickDraft,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = aperture_flow.create_pick_draft(
        conn(),
        pick_code=body.pick_code,
        blank_id=body.blank_id,
        target_mm=body.target_mm,
        measured_mm=body.measured_mm,
        ovality_pct=body.ovality_pct,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


@app.post("/api/aperture/picks/{pick_id}/formal")
def api_pick_formal(
    pick_id: int,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    return {"ok": True, "item": aperture_flow.promote_pick_formal(conn(), pick_id, u["username"])}


@app.get("/api/aperture/picks")
def api_list_picks(
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
    blank_id: int | None = None,
):
    _user(authorization, x_token)
    return {"ok": True, "items": aperture_flow.list_picks(conn(), blank_id)}


class SteamOpen(BaseModel):
    batch_code: str
    blank_id: int
    pick_id: int
    minutes: int = Field(ge=15)
    temp_c: float = Field(ge=95)
    note: str = ""


@app.post("/api/steam/batches")
def api_steam_open(
    body: SteamOpen,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = steam_flow.open_steam_batch(
        conn(),
        batch_code=body.batch_code,
        blank_id=body.blank_id,
        pick_id=body.pick_id,
        minutes=body.minutes,
        temp_c=body.temp_c,
        operator=u["username"],
        note=body.note,
    )
    return {"ok": True, "item": item}


@app.post("/api/steam/batches/{batch_id}/close")
def api_steam_close(
    batch_id: int,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    return {"ok": True, "item": steam_flow.close_steam_batch(conn(), batch_id, u["username"])}


@app.get("/api/steam/batches")
def api_list_steam(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": steam_flow.list_steam(conn())}


class StackPlace(BaseModel):
    stack_code: str
    blank_id: int
    steam_batch_id: int
    bay_code: str
    grain_total: int


@app.post("/api/stacks")
def api_stack_place(
    body: StackPlace,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = stack_flow.place_stack(
        conn(),
        stack_code=body.stack_code,
        blank_id=body.blank_id,
        steam_batch_id=body.steam_batch_id,
        bay_code=body.bay_code,
        grain_total=body.grain_total,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


@app.get("/api/stacks")
def api_list_stacks(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": stack_flow.list_stacks(conn())}


class ShipBody(BaseModel):
    order_code: str
    stack_id: int
    grains_out: int
    customer: str


@app.post("/api/ship/orders")
def api_ship(
    body: ShipBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = ship_flow.ship_deduct(
        conn(),
        order_code=body.order_code,
        stack_id=body.stack_id,
        grains_out=body.grains_out,
        customer=body.customer,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


@app.get("/api/ship/orders")
def api_ship_list(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": ship_flow.list_orders(conn())}


# ---------------------------------------------------------------- 客诉扣留 / 装柜放行


class ComplaintOpen(BaseModel):
    complaint_code: str
    customer: str
    stack_id: int
    subject: str = ""
    severity: str = "一般"


@app.post("/api/complaints")
def api_complaint_open(
    body: ComplaintOpen,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = complaint_flow.open_complaint(
        conn(),
        complaint_code=body.complaint_code,
        customer=body.customer,
        stack_id=body.stack_id,
        subject=body.subject,
        severity=body.severity,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


@app.get("/api/complaints")
def api_complaints(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": complaint_flow.list_complaints(conn())}


class HoldOpen(BaseModel):
    hold_code: str
    complaint_id: int
    reason: str = ""
    note: str = ""


@app.post("/api/holds")
def api_hold_open(
    body: HoldOpen,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = complaint_flow.open_hold(
        conn(),
        hold_code=body.hold_code,
        complaint_id=body.complaint_id,
        reason=body.reason,
        note=body.note,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


@app.post("/api/holds/{hold_id}/close")
def api_hold_close(
    hold_id: int,
    body: dict | None = None,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    note = str((body or {}).get("note", ""))
    return {
        "ok": True,
        "item": complaint_flow.close_hold(conn(), hold_id=hold_id, operator=u["username"], note=note),
    }


@app.get("/api/holds")
def api_holds(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    items = complaint_flow.list_holds(conn())
    for it in items:
        # 页面口径以真结案为准，避免假已结案在扣留页被显示成「已结案」
        it["closed_effective"] = 1 if hold_load_flow.hold_is_closed(it) else 0
    return {"ok": True, "items": items}


class ReleaseBody(BaseModel):
    load_code: str
    hold_id: int
    container_code: str
    grains: int


@app.post("/api/loads/release")
def api_load_release(
    body: ReleaseBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = hold_load_flow.release_load(
        conn(),
        load_code=body.load_code,
        hold_id=body.hold_id,
        container_code=body.container_code,
        grains=body.grains,
        operator=u["username"],
    )
    return {"ok": True, "item": item}


class InterceptBody(BaseModel):
    hold_id: int
    container_code: str
    grains: int
    note: str = ""


@app.post("/api/loads/intercept")
def api_load_intercept(
    body: InterceptBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = hold_load_flow.intercept_load(
        conn(),
        hold_id=body.hold_id,
        container_code=body.container_code,
        grains=body.grains,
        note=body.note,
        operator=u["username"],
    )
    return {"ok": True, "item": item, "intercepted": True}


class ApplyInterceptBody(BaseModel):
    intercept_id: int
    load_code: str


@app.post("/api/loads/intercepts/{intercept_id}/apply")
def api_apply_intercept(
    intercept_id: int,
    body: ApplyInterceptBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    item = hold_load_flow.apply_intercept(
        conn(), intercept_id=intercept_id, load_code=body.load_code, operator=u["username"]
    )
    return {"ok": True, "item": item}


@app.get("/api/loads")
def api_loads(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {
        "ok": True,
        "items": hold_load_flow.list_releases(conn()),
        "intercepts": hold_load_flow.list_intercepts(conn()),
    }


@app.get("/api/loads/board")
def api_load_board(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": hold_load_flow.load_board(conn())}


@app.get("/api/doors")
def api_doors(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": hold_load_flow.list_doors(conn())}


@app.get("/api/stubs/density")
def api_stub_density(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "data": density_stub.stub_status(conn())}


@app.post("/api/stubs/density/probe")
def api_stub_density_probe(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token, write=True)
    density_stub.probe_live(conn())
    return {"ok": True}


@app.get("/api/stubs/optic")
def api_stub_optic(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "data": optic_stub.stub_status(conn())}


@app.post("/api/stubs/optic/capture")
def api_stub_optic_cap(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token, write=True)
    optic_stub.capture_aperture(conn())
    return {"ok": True}


@app.get("/api/locks")
def api_locks(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": mutex.list_locks(conn())}


class LockBody(BaseModel):
    lock_key: str
    note: str = ""


@app.post("/api/locks/acquire")
def api_lock_acquire(
    body: LockBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    return {"ok": True, "item": mutex.acquire(conn(), body.lock_key, u["username"], body.note)}


@app.post("/api/locks/release")
def api_lock_release(
    body: LockBody,
    authorization: str | None = Header(None),
    x_token: str | None = Header(None),
):
    u = _user(authorization, x_token, write=True)
    mutex.release(conn(), body.lock_key, u["username"])
    return {"ok": True}


@app.get("/api/search")
def api_search(q: str, authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": store.search_blanks(conn(), q)}


@app.get("/api/yard/summary")
def api_yard(authorization: str | None = Header(None), x_token: str | None = Header(None)):
    _user(authorization, x_token)
    return {"ok": True, "items": reports_svc.yard_summary(conn())}


@app.get("/")
def index_page():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")