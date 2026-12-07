"""共享依赖：当前用户、公开资料序列化、指令日志与告警。"""
from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from fastapi import Header, HTTPException

from .db import get_conn, now_iso
from .security import token_claims


def public_user(row) -> dict:
    data = dict(row)
    phone = data.get("phone") or ""
    return {
        "id": data["id"],
        "username": data["username"],
        "phone": (phone[:3] + "****" + phone[-4:]) if len(phone) >= 7 else phone,
        "city": data["city"],
        "city_code": data.get("city_code") or "",
        "common_places": json.loads(data.get("common_places") or "[]"),
        "language": data["language"],
        "voice": data["voice"],
        "topmost": bool(data["topmost"]),
        "child_mode": bool(data.get("child_mode", 0)),
        "wake_word": data.get("wake_word") or "小爱同学",
        "hotkey": data.get("hotkey") or "Alt+V",
        "dnd_start": data.get("dnd_start") or "",
        "dnd_end": data.get("dnd_end") or "",
        "voiceprints": json.loads(data.get("voiceprints") or "[]"),
        "created_at": data["created_at"],
    }


def user_by_id(user_id: str):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "缺少访问令牌")
    claims = token_claims(authorization.split(" ", 1)[1].strip())
    if not claims:
        raise HTTPException(401, "访问令牌无效或已过期")
    row = user_by_id(str(claims.get("sub", "")))
    if not row:
        raise HTTPException(401, "用户不存在")
    if int(claims.get("ver", 0)) != int(row["token_version"] or 0):
        raise HTTPException(401, "访问令牌已被吊销，请重新登录")
    return dict(row)


def write_log(user_id: str, raw: str, recognized: str, intent: str, answer: str,
              latency_ms: int, status: str, result: dict,
              conversation_id: str = "", speaker: str = "") -> str:
    log_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO command_logs (id,user_id,raw_text,recognized_text,intent,answer,"
            "latency_ms,status,result_json,created_at,conversation_id,speaker,feedback) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'')",
            (log_id, user_id, raw[:2000], recognized[:2000], intent, answer[:4000],
             latency_ms, status, json.dumps(result, ensure_ascii=False)[:4000],
             now_iso(), conversation_id[:40], speaker[:40]),
        )
    return log_id


def add_alert(level: str, message: str, source: str = "system", user_id: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO alerts (id,user_id,level,source,message,resolved,created_at) "
            "VALUES (?,?,?,?,?,0,?)",
            (uuid.uuid4().hex, user_id, level, source, message[:1000], now_iso()),
        )


def ensure_conversation(user_id: str, conversation_id: str) -> str:
    """返回可用的会话 ID；不存在则新建。"""
    if conversation_id:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE conversations SET updated_at=? WHERE id=?", (now_iso(), conversation_id)
                )
                return conversation_id
    new_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO conversations (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
            (new_id, user_id, "", now_iso(), now_iso()),
        )
    return new_id


def append_message(conversation_id: str, user_id: str, role: str, content: str, intent: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id,conversation_id,user_id,role,content,intent,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, conversation_id, user_id, role, content[:4000], intent[:40], now_iso()),
        )


def recent_messages(conversation_id: str, limit: int = 10) -> list[dict[str, Any]]:
    if not conversation_id:
        return []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT role,content,intent FROM messages WHERE conversation_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?", (conversation_id, limit)
        ).fetchall()
    return [dict(r) for r in reversed(rows)]
