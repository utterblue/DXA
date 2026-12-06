"""闹钟、倒计时与定时提醒。"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import services
from ..db import get_conn, now_iso
from ..deps import current_user, write_log
from ..schemas import ReminderRequest

router = APIRouter(prefix="/api/v1/reminders", tags=["reminders"])


@router.get("")
def list_reminders(status: Optional[str] = Query(default=None), user=Depends(current_user)):
    sql = "SELECT * FROM reminders WHERE user_id=?"
    params: list = [user["id"]]
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY due_at"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


@router.post("")
def create_reminder(body: ReminderRequest, user=Depends(current_user)):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "提醒内容不能为空")
    if body.due_at:
        try:
            due = datetime.fromisoformat(body.due_at)
        except ValueError as exc:
            raise HTTPException(400, "时间格式应为 ISO 8601，例如 2026-12-06T07:30:00") from exc
    else:
        due = services.parse_due_time(text, user.get("city") or "北京")
        if not due:
            raise HTTPException(400, "无法解析提醒时间，请指定 due_at 或在文本中写明时间")
    reminder_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO reminders (id,user_id,kind,text,due_at,repeat_rule,status,created_at,fired_at) "
            "VALUES (?,?,?,?,?,?,'pending',?,'')",
            (reminder_id, user["id"], body.kind or "reminder", text[:300],
             due.isoformat(timespec="seconds"), (body.repeat_rule or "")[:10], now_iso()),
        )
    write_log(user["id"], f"创建提醒 {text}", "", "reminder", text, 0, "success",
              {"due_at": due.isoformat(timespec="seconds")})
    return {"id": reminder_id, "text": text, "due_at": due.isoformat(timespec="seconds"),
            "kind": body.kind, "status": "pending"}


@router.get("/due")
def due_reminders(mark: bool = Query(default=True), user=Depends(current_user)):
    now = datetime.now().astimezone()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE user_id=? AND status='pending' ORDER BY due_at",
            (user["id"],),
        ).fetchall()
    due = []
    for row in rows:
        try:
            due_at = datetime.fromisoformat(row["due_at"])
        except (ValueError, TypeError):
            continue
        if due_at.tzinfo is None:
            due_at = due_at.astimezone()
        if due_at <= now:
            due.append(dict(row))
    if mark and due:
        with get_conn() as conn:
            for item in due:
                conn.execute(
                    "UPDATE reminders SET status='fired',fired_at=? WHERE id=?",
                    (now_iso(), item["id"]),
                )
    return due


@router.delete("/{reminder_id}")
def delete_reminder(reminder_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM reminders WHERE id=? AND user_id=?", (reminder_id, user["id"])
        )
    if cur.rowcount == 0:
        raise HTTPException(404, "提醒不存在")
    return {"ok": True}


@router.delete("")
def clear_reminders(user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM reminders WHERE user_id=? AND status='pending'", (user["id"],)
        )
    return {"ok": True, "deleted": cur.rowcount}


@router.post("/{reminder_id}/snooze")
def snooze(reminder_id: str, minutes: int = Query(default=5, ge=1, le=120), user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM reminders WHERE id=? AND user_id=?", (reminder_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "提醒不存在")
        due = datetime.now().astimezone().replace(microsecond=0)
        from datetime import timedelta
        due = due + timedelta(minutes=minutes)
        conn.execute(
            "UPDATE reminders SET status='pending',due_at=?,fired_at='' WHERE id=?",
            (due.isoformat(timespec="seconds"), reminder_id),
        )
    return {"ok": True, "due_at": due.isoformat(timespec="seconds")}
