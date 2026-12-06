"""备忘与日程。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from ..db import get_conn, now_iso
from ..deps import current_user
from ..schemas import MemoRequest

router = APIRouter(prefix="/api/v1/memos", tags=["memos"])


@router.get("")
def list_memos(done: bool = Query(default=False), user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM memos WHERE user_id=? AND done=? ORDER BY created_at DESC LIMIT 200",
            (user["id"], 1 if done else 0),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("")
def create_memo(body: MemoRequest, user=Depends(current_user)):
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "备忘内容不能为空")
    memo_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO memos (id,user_id,content,due_at,done,created_at) VALUES (?,?,?,?,0,?)",
            (memo_id, user["id"], content[:1000], (body.due_at or "")[:40], now_iso()),
        )
    return {"id": memo_id, "content": content, "due_at": body.due_at or "", "done": False}


@router.put("/{memo_id}")
def update_memo(memo_id: str, body: MemoRequest, user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM memos WHERE id=? AND user_id=?", (memo_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "备忘不存在")
        done = row["done"] if body.done is None else (1 if body.done else 0)
        conn.execute(
            "UPDATE memos SET content=?,due_at=?,done=? WHERE id=?",
            ((body.content or row["content"])[:1000], body.due_at or row["due_at"], done, memo_id),
        )
    return {"ok": True, "id": memo_id, "done": bool(done)}


@router.delete("/{memo_id}")
def delete_memo(memo_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM memos WHERE id=? AND user_id=?", (memo_id, user["id"]))
    if cur.rowcount == 0:
        raise HTTPException(404, "备忘不存在")
    return {"ok": True}
