"""问答主链路、多轮上下文与反馈。"""
from __future__ import annotations

import time
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import assistant, services
from ..db import get_conn
from ..deps import (
    append_message, current_user, ensure_conversation, recent_messages, write_log,
)
from ..schemas import FeedbackRequest, QueryRequest

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])


@router.post("/query")
def query(body: QueryRequest, user=Depends(current_user)):
    started = time.perf_counter()
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "指令不能为空")
    if len(text) > 2000:
        raise HTTPException(413, "指令过长（上限 2000 字）")

    conversation_id = ensure_conversation(user["id"], body.conversation_id or "")
    stored = recent_messages(conversation_id, limit=10)
    history = stored or [dict(item) for item in (body.history or [])][-8:]

    skill_answer = assistant.match_custom_skill(user["id"], text)
    if skill_answer:
        outcome = {
            "answer": skill_answer, "intent": "custom_skill",
            "result": {"source": "custom_skill"}, "actions": [],
            "media_action": None, "reminder": None, "memo": None,
            "suggestions": [], "child_mode": bool(user.get("child_mode")),
        }
    else:
        outcome = assistant.answer(user, text, history)

    latency = int((time.perf_counter() - started) * 1000)
    log_id = write_log(
        user["id"], text, text, outcome["intent"], outcome["answer"], latency,
        "success", outcome["result"], conversation_id, body.speaker or "",
    )
    append_message(conversation_id, user["id"], "user", text, outcome["intent"])
    append_message(conversation_id, user["id"], "assistant", outcome["answer"], outcome["intent"])

    return {
        "text": outcome["answer"],
        "intent": outcome["intent"],
        "intent_label": services.INTENT_LABELS.get(outcome["intent"], outcome["intent"]),
        "result": outcome["result"],
        "latency_ms": latency,
        "audio_url": "/api/v1/voice/synthesize?text=" + quote(outcome["answer"][:300]),
        "actions": outcome["actions"],
        "media_action": outcome["media_action"],
        "reminder": outcome["reminder"],
        "memo": outcome["memo"],
        "suggestions": outcome["suggestions"],
        "child_mode": outcome["child_mode"],
        "conversation_id": conversation_id,
        "log_id": log_id,
        "need_local_device_control": outcome["intent"] == "device",
    }


@router.get("/suggestions")
def suggestions(city: Optional[str] = Query(default=None), user=Depends(current_user)):
    return {"items": assistant._suggestions("qa", city or user.get("city") or "北京")}


@router.get("/conversations")
def conversations(limit: int = 20, user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id,title,created_at,updated_at FROM conversations WHERE user_id=? "
            "ORDER BY updated_at DESC LIMIT ?", (user["id"], max(1, min(limit, 100))),
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/conversations/{conversation_id}")
def conversation_detail(conversation_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        owner = conn.execute(
            "SELECT id FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"])
        ).fetchone()
    if not owner:
        raise HTTPException(404, "会话不存在")
    return {"id": conversation_id, "messages": recent_messages(conversation_id, limit=100)}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        conn.execute("DELETE FROM messages WHERE conversation_id=? AND user_id=?", (conversation_id, user["id"]))
        cur = conn.execute("DELETE FROM conversations WHERE id=? AND user_id=?", (conversation_id, user["id"]))
    return {"ok": True, "deleted": cur.rowcount}


@router.post("/feedback")
def feedback(body: FeedbackRequest, user=Depends(current_user)):
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE command_logs SET feedback=? WHERE id=? AND user_id=?",
            ("helpful" if body.helpful else "unhelpful", body.log_id, user["id"]),
        )
    if cur.rowcount == 0:
        raise HTTPException(404, "指令记录不存在")
    return {"ok": True}
