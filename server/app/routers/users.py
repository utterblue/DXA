"""用户资料与个人统计。"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException

from .. import regions
from ..db import get_conn
from ..deps import current_user, public_user, user_by_id
from ..schemas import ProfileUpdate

router = APIRouter(prefix="/api/v1/user", tags=["user"])


@router.get("/profile")
def get_profile(user=Depends(current_user)):
    return public_user(user_by_id(user["id"]))


@router.put("/profile")
def put_profile(body: ProfileUpdate, user=Depends(current_user)):
    fields, values = [], []
    # 城市以省/市/县区编码为准；老数据只传名称时尽量匹配到坐标，但保留原显示名
    if body.city_code is not None or body.city is not None:
        text = (body.city or "").strip()
        if body.city_code:
            loc = regions.resolve(body.city_code)
            if not loc:
                raise HTTPException(400, "城市编码无效，请重新选择省/市/县区")
            label, code = loc.get("label") or text, loc.get("code") or ""
        elif not text:
            raise HTTPException(400, "请选择所在城市")
        else:
            loc = regions.best_match(text)
            if loc and text in (loc.get("district"), loc.get("label")):
                label, code = loc.get("label") or text, loc.get("code") or ""
            else:
                label, code = text, (loc.get("code") if loc else "")
        fields.append("city=?")
        values.append(str(label)[:80])
        fields.append("city_code=?")
        values.append(str(code)[:12])
    simple = {
        "language": (body.language, 40),
        "voice": (body.voice, 40), "wake_word": (body.wake_word, 40),
        "hotkey": (body.hotkey, 40), "dnd_start": (body.dnd_start, 5),
        "dnd_end": (body.dnd_end, 5),
    }
    for column, (value, limit) in simple.items():
        if value is not None:
            fields.append(f"{column}=?")
            values.append(str(value).strip()[:limit])
    if body.common_places is not None:
        fields.append("common_places=?")
        values.append(json.dumps(body.common_places[:10], ensure_ascii=False)[:1000])
    if body.topmost is not None:
        fields.append("topmost=?")
        values.append(1 if body.topmost else 0)
    if body.child_mode is not None:
        fields.append("child_mode=?")
        values.append(1 if body.child_mode else 0)
    if body.voiceprints is not None:
        fields.append("voiceprints=?")
        values.append(json.dumps(body.voiceprints[:8], ensure_ascii=False)[:4000])
    if fields:
        with get_conn() as conn:
            conn.execute(f"UPDATE users SET {','.join(fields)} WHERE id=?", values + [user["id"]])
    return public_user(user_by_id(user["id"]))


@router.get("/stats")
def stats(user=Depends(current_user)):
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM command_logs WHERE user_id=?", (user["id"],)).fetchone()[0]
        success = conn.execute(
            "SELECT COUNT(*) FROM command_logs WHERE user_id=? AND status='success'", (user["id"],)
        ).fetchone()[0]
        avg = conn.execute(
            "SELECT AVG(latency_ms) FROM command_logs WHERE user_id=?", (user["id"],)
        ).fetchone()[0] or 0
        intents = conn.execute(
            "SELECT intent, COUNT(*) AS n FROM command_logs WHERE user_id=? GROUP BY intent ORDER BY n DESC",
            (user["id"],),
        ).fetchall()
        pending_reminders = conn.execute(
            "SELECT COUNT(*) FROM reminders WHERE user_id=? AND status='pending'", (user["id"],)
        ).fetchone()[0]
        memos = conn.execute(
            "SELECT COUNT(*) FROM memos WHERE user_id=? AND done=0", (user["id"],)
        ).fetchone()[0]
        devices = conn.execute("SELECT COUNT(*) FROM device_states WHERE user_id=?", (user["id"],)).fetchone()[0]
    return {
        "commands": total,
        "success_rate": round(success / total * 100, 1) if total else 0,
        "avg_latency_ms": round(avg, 1),
        "intents": [dict(r) for r in intents],
        "pending_reminders": pending_reminders,
        "open_memos": memos,
        "devices": devices,
    }


@router.delete("/account")
def delete_account(user=Depends(current_user)):
    """注销账号并清理个人数据，满足隐私要求中的“可删除”。"""
    uid = user["id"]
    with get_conn() as conn:
        for table in ("command_logs", "device_auth", "device_states", "custom_skills",
                      "reminders", "memos", "scenes", "media_state", "refresh_tokens",
                      "messages", "conversations"):
            conn.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
        conn.execute("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True}
