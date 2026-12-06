"""客诉扣留与装柜放行的不变量、锁与柜门台账。

主链路「客诉扣留未结案禁放行装柜」的落库择一（本仓取甲方案为准、乙方案为拦截匣外壳）：

- 甲：扣留结案与装柜放行在同一写事务中校验；未结案则放行失败，正式装柜单不增。
- 乙：未结案放行请求可收进「扣留拦截匣」（loading_intercepts），正式装柜单不增；
  结案后由 `apply_intercept` 在原子事务里转正。
- 任一时刻一柜至多一条有效正式装柜单，一扣留至多一条正式装柜单（唯一索引兜底）。
- 锁键 `hold-load-lock`（扣留装柜锁）：同柜/同扣留放行串行化，防争用双放双成。
- 柜门台账只认绑定有效正式装柜单的记录，伪造「已放行」不生效。

真结案三要素：`closed=1` + 状态「已结案」+ 结案时间非空；任一缺失视为未结案。
扣留对垛位生效：只要垛位存在任一未结案扣留，该垛位整体不可装柜。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from backend.policy import audit
from backend.rules import RuleError

HOLD_LOAD_LOCK = "hold-load-lock"
LOCK_STALE_SECONDS = 120

_LOCK_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.RLock] = {}


def _stale_since(since: str) -> bool:
    """持有人异常退出留下的锁：超过 TTL 视为陈旧，可被接管（唯一索引仍兜底）。"""
    try:
        ts = datetime.strptime(str(since), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return True
    return (datetime.now(timezone.utc) - ts).total_seconds() > LOCK_STALE_SECONDS


def _keyed_lock(lock_key: str) -> threading.RLock:
    with _LOCK_GUARD:
        lk = _KEY_LOCKS.get(lock_key)
        if lk is None:
            lk = threading.RLock()
            _KEY_LOCKS[lock_key] = lk
        return lk


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- 状态判定


def hold_is_closed(hold: dict[str, Any] | None) -> bool:
    """真结案三要素，防「假已结案」。"""
    if not hold:
        return False
    if not int(hold.get("closed") or 0):
        return False
    if hold.get("status") != "已结案":
        return False
    if not str(hold.get("closed_at") or "").strip():
        return False
    return True


def hold_for_hold_id(conn: sqlite3.Connection, hold_id: int) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM production_holds WHERE id=?", (hold_id,)).fetchone()
    return dict(r) if r else None


def holds_for_stack(conn: sqlite3.Connection, stack_id: int) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM production_holds WHERE stack_id=? ORDER BY id", (stack_id,)
        ).fetchall()
    ]


def open_holds_for_stack(conn: sqlite3.Connection, stack_id: int) -> list[dict[str, Any]]:
    """该垛位所有实质未结案的扣留（含假结案行）。"""
    return [h for h in holds_for_stack(conn, stack_id) if not hold_is_closed(h)]


def stack_loadable(conn: sqlite3.Connection, stack_id: int) -> bool:
    """装柜页口径：垛位可装柜当且仅当无任何未结扣留。"""
    return len(open_holds_for_stack(conn, stack_id)) == 0


def latest_closed_hold_for_stack(conn: sqlite3.Connection, stack_id: int) -> dict[str, Any] | None:
    """该垛位最近一条实质已结案扣留（供装柜页选单）。"""
    for h in reversed(holds_for_stack(conn, stack_id)):
        if hold_is_closed(h):
            return h
    return None


def load_board(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """装柜页数据。loadable 与 release_hold_id 均由服务端判定，客户端不得自行改口。"""
    stacks = conn.execute("SELECT * FROM finish_stacks ORDER BY id").fetchall()
    out: list[dict[str, Any]] = []
    for s in stacks:
        sd = dict(s)
        open_holds = open_holds_for_stack(conn, int(sd["id"]))
        closed = latest_closed_hold_for_stack(conn, int(sd["id"]))
        active = active_release_for_stack(conn, int(sd["id"]))
        sd["open_holds"] = len(open_holds)
        sd["open_hold_codes"] = [h["hold_code"] for h in open_holds]
        sd["release_hold_id"] = int(closed["id"]) if (closed and not open_holds) else None
        sd["loadable"] = len(open_holds) == 0 and sd["release_hold_id"] is not None
        if sd["loadable"]:
            sd["blocked_reason"] = ""
        elif open_holds:
            sd["blocked_reason"] = "客诉扣留未结案，禁止放行装柜"
        else:
            sd["blocked_reason"] = "无已结案扣留，禁止装柜放行"
        sd["active_release"] = active
        out.append(sd)
    return out


def active_release_for_container(conn: sqlite3.Connection, container_code: str) -> dict[str, Any] | None:
    """有效正式单判定：formal=1 且状态已放行。"""
    r = conn.execute(
        """
        SELECT * FROM loading_releases
        WHERE container_code=? AND status='已放行' AND formal=1
        ORDER BY id DESC LIMIT 1
        """,
        (container_code,),
    ).fetchone()
    return dict(r) if r else None


def _query_valid_release(conn: sqlite3.Connection, column: str, value: Any) -> dict[str, Any] | None:
    if column not in ("hold_id", "stack_id"):
        raise ValueError(column)
    r = conn.execute(
        f"""
        SELECT * FROM loading_releases
        WHERE {column}=? AND status='已放行' AND formal=1
        ORDER BY id DESC LIMIT 1
        """,
        (value,),
    ).fetchone()
    return dict(r) if r else None


def active_release_for_hold(conn: sqlite3.Connection, hold_id: int) -> dict[str, Any] | None:
    return _query_valid_release(conn, "hold_id", hold_id)


def active_release_for_stack(conn: sqlite3.Connection, stack_id: int) -> dict[str, Any] | None:
    """某垛位是否有有效正式装柜单（用于装柜页展示与防重）。"""
    return _query_valid_release(conn, "stack_id", stack_id)


def formal_release_count(conn: sqlite3.Connection, hold_id: int) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM loading_releases WHERE hold_id=? AND formal=1",
            (hold_id,),
        ).fetchone()["c"]
    )


# ---------------------------------------------------------------- 锁


def acquire_hold_load_lock(conn: sqlite3.Connection, holder: str, note: str = "") -> None:
    """拿「扣留装柜锁」。BEGIN IMMEDIATE 下查-写原子，跨连接同样串行；独立提交后再开业务事务。"""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (HOLD_LOAD_LOCK,)).fetchone()
        if row and row["holder"] != holder and not _stale_since(row["since"]):
            raise RuleError(f"扣留装柜锁已被 {row['holder']} 占用")
        conn.execute(
            """
            INSERT INTO flow_locks(lock_key, holder, note, since)
            VALUES(?,?,?,?)
            ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, note=excluded.note, since=excluded.since
            """,
            (HOLD_LOAD_LOCK, holder, note, _now()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def release_hold_load_lock(conn: sqlite3.Connection, holder: str) -> None:
    try:
        if conn.in_transaction:
            conn.commit()
        row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (HOLD_LOAD_LOCK,)).fetchone()
        if row and row["holder"] == holder:
            conn.execute("DELETE FROM flow_locks WHERE lock_key=?", (HOLD_LOAD_LOCK,))
            conn.commit()
    except sqlite3.Error:
        pass


@contextmanager
def hold_load_guard(conn: sqlite3.Connection, holder: str, note: str = "") -> Iterator[None]:
    """进程内键锁 + 库内行锁：同键串行化，跨连接由 BEGIN IMMEDIATE 兜底。"""
    lk = _keyed_lock(HOLD_LOAD_LOCK)
    lk.acquire()
    try:
        acquire_hold_load_lock(conn, holder, note)
        try:
            yield
        finally:
            release_hold_load_lock(conn, holder)
    finally:
        lk.release()


# ---------------------------------------------------------------- 内部助手


def _run_write_txn(conn: sqlite3.Connection, fn):
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = fn()
        conn.commit()
        return result
    except sqlite3.IntegrityError as e:
        conn.rollback()
        # 唯一索引兜底：跨进程并发时第二个写者在此被拒
        raise RuleError("并发放行冲突，已拒绝重复正式装柜单") from e
    except Exception:
        conn.rollback()
        raise


def _assert_inputs(load_code: str, container_code: str, grains: int) -> None:
    if not str(load_code).strip():
        raise RuleError("装柜单号不能为空")
    if not str(container_code).strip():
        raise RuleError("柜号不能为空")
    if int(grains) <= 0:
        raise RuleError("装柜粒数须大于零")


def _assert_releasable(conn: sqlite3.Connection, hold_id: int) -> dict[str, Any]:
    hold = hold_for_hold_id(conn, hold_id)
    if not hold:
        raise RuleError("扣留单不存在")
    if not hold_is_closed(hold):
        raise RuleError("客诉扣留未结案，禁止放行装柜")
    blockers = open_holds_for_stack(conn, int(hold["stack_id"]))
    if blockers:
        codes = ",".join(str(h["hold_code"]) for h in blockers)
        raise RuleError(f"垛位仍有未结案扣留（{codes}），禁止放行装柜")
    return hold


def _insert_formal_release(
    conn: sqlite3.Connection,
    *,
    load_code: str,
    hold: dict[str, Any],
    container_code: str,
    grains: int,
    operator: str,
) -> dict[str, Any]:
    """事务内：查重、写正式装柜单、开柜门。调用方负责事务边界。"""
    dup = conn.execute("SELECT id FROM loading_releases WHERE load_code=?", (load_code,)).fetchone()
    if dup:
        raise RuleError("装柜单号重复")
    if active_release_for_container(conn, container_code):
        raise RuleError("该柜已有有效装柜单，禁止重复放行")
    if active_release_for_hold(conn, int(hold["id"])):
        raise RuleError("该扣留已有正式装柜单，禁止重复放行")
    conn.execute(
        """
        INSERT INTO loading_releases(load_code, hold_id, stack_id, container_code,
          grains, status, formal, released_at, operator)
        VALUES(?,?,?,?,?, '已放行', 1, ?, ?)
        """,
        (load_code, hold["id"], hold["stack_id"], container_code, int(grains), _now(), operator),
    )
    row = dict(conn.execute("SELECT * FROM loading_releases WHERE load_code=?", (load_code,)).fetchone())
    _open_door(conn, container_code=container_code, load_id=row["id"], operator=operator)
    return row


def _open_door(
    conn: sqlite3.Connection,
    *,
    container_code: str,
    load_id: int,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """柜门放行：须绑定有效正式装柜单，且柜号一致。调用方负责事务边界。"""
    release = conn.execute("SELECT * FROM loading_releases WHERE id=?", (load_id,)).fetchone()
    if not release or release["status"] != "已放行" or not int(release["formal"]):
        raise RuleError("柜门放行须绑定有效正式装柜单")
    if release["container_code"] != container_code:
        raise RuleError("柜门柜号与装柜单不一致")
    conn.execute(
        """
        INSERT INTO container_doors(container_code, load_id, opened, state, at, operator, note)
        VALUES(?,?,1, '已放行', ?, ?, ?)
        """,
        (container_code, load_id, _now(), operator, note),
    )
    return dict(conn.execute("SELECT * FROM container_doors ORDER BY id DESC LIMIT 1").fetchone())


# ---------------------------------------------------------------- 放行 / 拦截


def release_load(
    conn: sqlite3.Connection,
    *,
    load_code: str,
    hold_id: int,
    container_code: str,
    grains: int,
    operator: str,
) -> dict[str, Any]:
    """装柜放行。未结案 → 失败且正式装柜单不增；已结案 → 原子放行并开柜门。"""
    _assert_inputs(load_code, container_code, grains)
    with hold_load_guard(conn, operator, f"放行 {load_code}"):
        result = _run_write_txn(
            conn,
            lambda: _insert_formal_release(
                conn,
                load_code=load_code,
                hold=_assert_releasable(conn, hold_id),
                container_code=container_code,
                grains=grains,
                operator=operator,
            ),
        )
    audit(conn, operator, "load_release", load_code, f"柜{container_code} 扣留{hold_id}")
    return result


def intercept_load(
    conn: sqlite3.Connection,
    *,
    hold_id: int,
    container_code: str,
    grains: int,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """乙方案：未结案放行请求进「扣留拦截匣」，正式装柜单不增。"""
    if not str(container_code).strip():
        raise RuleError("柜号不能为空")
    if int(grains) <= 0:
        raise RuleError("装柜粒数须大于零")
    hold = hold_for_hold_id(conn, hold_id)
    if not hold:
        raise RuleError("扣留单不存在")
    if hold_is_closed(hold) and not open_holds_for_stack(conn, int(hold["stack_id"])):
        raise RuleError("扣留已结案，请直接放行装柜")
    if int(hold["closed"]) and hold.get("status") != "已结案":
        raise RuleError("扣留结案状态不可信，须重新结案")
    conn.execute(
        """
        INSERT INTO loading_intercepts(hold_id, stack_id, container_code, grains,
          status, requested_at, operator, note)
        VALUES(?,?,?,?, '拦截中', ?, ?, ?)
        """,
        (hold_id, hold["stack_id"], container_code, int(grains), _now(), operator, note),
    )
    conn.commit()
    audit(conn, operator, "load_intercept", container_code, f"扣留{hold_id} 待结案")
    return dict(conn.execute("SELECT * FROM loading_intercepts ORDER BY id DESC LIMIT 1").fetchone())


def apply_intercept(
    conn: sqlite3.Connection, *, intercept_id: int, load_code: str, operator: str
) -> dict[str, Any]:
    """结案后由拦截匣原子转正：正式装柜单 + 柜门放行同事务。"""
    if not str(load_code).strip():
        raise RuleError("装柜单号不能为空")
    itc = conn.execute("SELECT * FROM loading_intercepts WHERE id=?", (intercept_id,)).fetchone()
    if not itc:
        raise RuleError("拦截匣记录不存在")
    if itc["status"] != "拦截中":
        raise RuleError("拦截匣记录已处理")

    with hold_load_guard(conn, operator, f"转正 {load_code}"):
        def _do() -> dict[str, Any]:
            itc2 = conn.execute("SELECT * FROM loading_intercepts WHERE id=?", (intercept_id,)).fetchone()
            if not itc2 or itc2["status"] != "拦截中":
                raise RuleError("拦截匣记录已处理")
            hold = _assert_releasable(conn, int(itc2["hold_id"]))
            row = _insert_formal_release(
                conn,
                load_code=load_code,
                hold=hold,
                container_code=itc2["container_code"],
                grains=int(itc2["grains"]),
                operator=operator,
            )
            conn.execute("UPDATE loading_intercepts SET status='已转正' WHERE id=?", (intercept_id,))
            return row

        result = _run_write_txn(conn, _do)
    audit(conn, operator, "load_release", load_code, f"拦截匣{intercept_id}转正")
    return result


def list_releases(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM loading_releases ORDER BY id DESC").fetchall()]


def list_intercepts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM loading_intercepts ORDER BY id DESC").fetchall()]


# ---------------------------------------------------------------- 柜门台账


def door_state(conn: sqlite3.Connection, container_code: str) -> str:
    """只认绑定有效正式装柜单的柜门记录；伪造台账一律按关闭。"""
    r = conn.execute(
        """
        SELECT d.state FROM container_doors d
        JOIN loading_releases r ON r.id=d.load_id
        WHERE d.container_code=? AND r.status='已放行' AND r.formal=1
        ORDER BY d.id DESC LIMIT 1
        """,
        (container_code,),
    ).fetchone()
    return str(r["state"]) if r else "关闭"


def door_opened(conn: sqlite3.Connection, container_code: str) -> bool:
    return door_state(conn, container_code) == "已放行"


def list_doors(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT d.*, r.status AS release_status, r.formal AS release_formal,
               CASE WHEN d.opened=1 AND r.status='已放行' AND r.formal=1
                    THEN 1 ELSE 0 END AS valid_opened
        FROM container_doors d
        LEFT JOIN loading_releases r ON r.id=d.load_id
        ORDER BY d.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]
