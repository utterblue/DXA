"""指令历史、统计与导出。"""
from __future__ import annotations

import csv
import io
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from ..db import get_conn
from ..deps import current_user

router = APIRouter(prefix="/api/v1/history", tags=["history"])


@router.get("")
def history(
    limit: int = Query(50, ge=1, le=500),
    intent: Optional[str] = None,
    keyword: Optional[str] = None,
    user=Depends(current_user),
):
    sql = "SELECT * FROM command_logs WHERE user_id=?"
    params: list[Any] = [user["id"]]
    if intent:
        sql += " AND intent=?"
        params.append(intent)
    if keyword:
        sql += " AND (recognized_text LIKE ? OR answer LIKE ?)"
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


@router.delete("")
def clear_history(user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM command_logs WHERE user_id=?", (user["id"],))
        deleted = cur.rowcount
    return {"ok": True, "deleted": deleted}


@router.get("/export")
def export_history(user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT created_at,intent,recognized_text,answer,status,latency_ms FROM command_logs "
            "WHERE user_id=? ORDER BY created_at DESC", (user["id"],),
        ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["时间", "意图", "指令", "回答", "状态", "耗时(ms)"])
    for row in rows:
        writer.writerow([row["created_at"], row["intent"], row["recognized_text"],
                         row["answer"], row["status"], row["latency_ms"]])
    data = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        io.BytesIO(data.encode("utf-8")), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="dxa-history.csv"'},
    )
