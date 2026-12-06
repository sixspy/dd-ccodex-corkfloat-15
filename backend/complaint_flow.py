"""客诉受理与扣留开立/结案。

corkfloat-15 主链路：客诉扣留未结案禁放行装柜。

- 客诉受理只登记，不动垛位。
- 每条客诉可开立一条扣留（一家一留）；扣留标记目标垛位不可装柜。
- 扣留结案是解禁唯一来源：结案前任何装柜放行必须失败，且不得新增正式装柜单。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.policy import audit
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_complaints(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM complaints ORDER BY id DESC").fetchall()]


def open_complaint(
    conn: sqlite3.Connection,
    *,
    complaint_code: str,
    customer: str,
    stack_id: int,
    subject: str = "",
    severity: str = "一般",
    operator: str,
) -> dict[str, Any]:
    if not complaint_code.strip():
        raise RuleError("客诉单号不能为空")
    if not str(customer).strip():
        raise RuleError("客诉客户不能为空")
    stack = conn.execute("SELECT * FROM finish_stacks WHERE id=?", (stack_id,)).fetchone()
    if not stack:
        raise RuleError("客诉指向的成品垛位不存在")
    dup = conn.execute("SELECT id FROM complaints WHERE complaint_code=?", (complaint_code,)).fetchone()
    if dup:
        raise RuleError("客诉单号重复")
    conn.execute(
        """
        INSERT INTO complaints(complaint_code, customer, stack_id, subject, severity,
          status, opened_at, operator)
        VALUES(?,?,?,?,?, '受理中', ?, ?)
        """,
        (complaint_code, customer, stack_id, subject, severity, _now(), operator),
    )
    conn.commit()
    audit(conn, operator, "complaint_open", complaint_code, f"垛{stack_id} {severity}")
    return dict(conn.execute("SELECT * FROM complaints WHERE complaint_code=?", (complaint_code,)).fetchone())


def open_hold(
    conn: sqlite3.Connection,
    *,
    hold_code: str,
    complaint_id: int,
    reason: str = "",
    note: str = "",
    operator: str,
) -> dict[str, Any]:
    """由客诉开立扣留：垛位进入不可装柜状态。"""
    if not hold_code.strip():
        raise RuleError("扣留单号不能为空")
    complaint = conn.execute("SELECT * FROM complaints WHERE id=?", (complaint_id,)).fetchone()
    if not complaint:
        raise RuleError("客诉单不存在")
    if complaint["status"] != "受理中":
        raise RuleError("客诉非受理中，不得开立扣留")
    dup = conn.execute("SELECT id FROM production_holds WHERE hold_code=?", (hold_code,)).fetchone()
    if dup:
        raise RuleError("扣留单号重复")
    live = conn.execute(
        "SELECT id FROM production_holds WHERE complaint_id=? AND closed=0", (complaint_id,)
    ).fetchone()
    if live:
        raise RuleError("该客诉已有未结扣留")
    conn.execute(
        """
        INSERT INTO production_holds(hold_code, complaint_id, stack_id, reason,
          status, closed, created_at, operator, note)
        VALUES(?,?,?,?, '扣留中', 0, ?, ?, ?)
        """,
        (hold_code, complaint_id, complaint["stack_id"], reason, _now(), operator, note),
    )
    conn.commit()
    audit(conn, operator, "hold_open", hold_code, f"客诉{complaint['complaint_code']} 垛{complaint['stack_id']}")
    return dict(conn.execute("SELECT * FROM production_holds WHERE hold_code=?", (hold_code,)).fetchone())


def close_hold(
    conn: sqlite3.Connection,
    *,
    hold_id: int,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """扣留结案：关闭扣留并结客诉。落库顺序为「先关扣留、再结客诉」，单事务。"""
    hold = conn.execute("SELECT * FROM production_holds WHERE id=?", (hold_id,)).fetchone()
    if not hold:
        raise RuleError("扣留单不存在")
    if int(hold["closed"]):
        raise RuleError("扣留已结案")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE production_holds SET closed=1, status='已结案', closed_at=?, note=? WHERE id=?",
            (_now(), note, hold_id),
        )
        complaint_id = hold["complaint_id"]
        if complaint_id is not None:
            conn.execute(
                "UPDATE complaints SET status='已结案', closed_at=? WHERE id=? AND status='受理中'",
                (_now(), complaint_id),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    audit(conn, operator, "hold_close", hold["hold_code"], note[:80])
    return dict(conn.execute("SELECT * FROM production_holds WHERE id=?", (hold_id,)).fetchone())


def list_holds(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM production_holds ORDER BY id DESC").fetchall()]
