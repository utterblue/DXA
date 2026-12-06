"""自定义技能（AI 训练计划式问答）。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException

from ..db import get_conn, now_iso
from ..deps import current_user
from ..schemas import SkillRequest

router = APIRouter(prefix="/api/v1/skills", tags=["skills"])


@router.get("")
def list_skills(user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM custom_skills WHERE user_id=? ORDER BY created_at DESC", (user["id"],)
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("")
def create_skill(body: SkillRequest, user=Depends(current_user)):
    question = body.question.strip()
    answer = body.answer.strip()
    if not question or not answer:
        raise HTTPException(400, "问题和答案不能为空")
    if len(question) > 300 or len(answer) > 2000:
        raise HTTPException(413, "问题或答案过长")
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM custom_skills WHERE user_id=? AND question=?", (user["id"], question)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE custom_skills SET answer=?,enabled=?,updated_at=? WHERE id=?",
                (answer, 1 if body.enabled else 0, now_iso(), existing["id"]),
            )
            skill_id = existing["id"]
        else:
            skill_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO custom_skills (id,user_id,question,answer,enabled,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (skill_id, user["id"], question, answer, 1 if body.enabled else 0, now_iso(), now_iso()),
            )
    return {"id": skill_id, "question": question, "answer": answer, "enabled": body.enabled}


@router.put("/{skill_id}")
def update_skill(skill_id: str, body: SkillRequest, user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM custom_skills WHERE id=? AND user_id=?", (skill_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "技能不存在")
        conn.execute(
            "UPDATE custom_skills SET question=?,answer=?,enabled=?,updated_at=? WHERE id=?",
            (body.question.strip()[:300], body.answer.strip()[:2000],
             1 if body.enabled else 0, now_iso(), skill_id),
        )
    return {"ok": True, "id": skill_id}


@router.delete("/{skill_id}")
def delete_skill(skill_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM custom_skills WHERE id=? AND user_id=?", (skill_id, user["id"]))
    if cur.rowcount == 0:
        raise HTTPException(404, "技能不存在")
    return {"ok": True}
