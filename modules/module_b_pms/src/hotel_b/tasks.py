"""Transactional task dispatch. Acknowledgement only confirms receipt."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException


# Jiaxing uses UTC+08:00. Keep deployments independent of OS timezone data.
LOCAL = timezone(timedelta(hours=8))
LEASE_SECONDS = 15
PUBLIC = """task_id, event_id, kind, target, room_no, status, created_at,
            claimed_at, expires_at, received_at"""


def now() -> datetime:
    return datetime.now(LOCAL)


def dispatch(conn, event_id: str, kind: str, order: dict) -> None:
    cleaning = kind == "prepare_room"
    conn.execute("""
        INSERT INTO tasks(task_id,event_id,order_id,kind,target,room_no,status,created_at)
        VALUES(?,?,?,?,?,?,'pending',?)
    """, (uuid4().hex, event_id, order["order_id"], kind,
          "housekeeping" if cleaning else "reception",
          order["room_no"] if cleaning else None, now().isoformat()))


def cancel(conn, order_id: str, *, undelivered_only: bool = False) -> None:
    sql = """UPDATE tasks SET status='cancelled', claim_token=NULL, expires_at=NULL
             WHERE order_id=? AND status NOT IN ('failed','cancelled')"""
    if undelivered_only:
        sql += " AND status IN ('pending','claimed')"
    conn.execute(sql, (order_id,))


def list_tasks(conn) -> list[dict]:
    rows = conn.execute(f"SELECT {PUBLIC} FROM tasks ORDER BY rowid DESC")
    tasks = [dict(row) for row in rows]
    current = now().isoformat()
    for task in tasks:
        if task["status"] == "claimed" and task["expires_at"] <= current:
            task["status"] = "pending"
    return tasks


def claim(conn, target: str | None) -> dict | None:
    # The caller holds a write transaction for selection and lease assignment.
    current = now()
    row = conn.execute("""
        SELECT task_id FROM tasks
        WHERE (status='pending' OR (status='claimed' AND expires_at<=?))
          AND (? IS NULL OR target=?) ORDER BY rowid LIMIT 1
    """, (current.isoformat(), target, target)).fetchone()
    if row is None:
        return None
    expires = current + timedelta(seconds=LEASE_SECONDS)
    conn.execute("""
        UPDATE tasks SET status='claimed',claim_token=?,claimed_at=?,expires_at=?
        WHERE task_id=?
    """, (uuid4().hex, current.isoformat(), expires.isoformat(), row["task_id"]))
    return dict(conn.execute(f"SELECT {PUBLIC},claim_token FROM tasks WHERE task_id=?",
                             (row["task_id"],)).fetchone())


def acknowledge(conn, task_id: str, token: str, success: bool) -> dict:
    row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "task_not_found")
    result = "acknowledged" if success else "failed"
    current = now().isoformat()
    if row["claim_token"] != token:
        raise HTTPException(409, "invalid_claim")
    if row["status"] != result:
        if row["status"] != "claimed" or row["expires_at"] <= current:
            raise HTTPException(409, "invalid_claim")
        conn.execute("UPDATE tasks SET status=?,received_at=?,expires_at=NULL WHERE task_id=?",
                     (result, current, task_id))
    return {"task_id": task_id, "status": result}
