"""媒体播放状态与播放控制。"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException

from ..db import get_conn, now_iso
from ..deps import current_user, write_log
from ..schemas import MediaCommandRequest

router = APIRouter(prefix="/api/v1/media", tags=["media"])


def _state(user_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM media_state WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            conn.execute(
                "INSERT INTO media_state (user_id,track,playlist,playing,volume,position,updated_at) "
                "VALUES (?,'','[]',0,60,0,?)", (user_id, now_iso()),
            )
            return {"track": "", "playlist": [], "playing": False, "volume": 60, "position": 0}
    return {
        "track": row["track"], "playlist": json.loads(row["playlist"] or "[]"),
        "playing": bool(row["playing"]), "volume": row["volume"],
        "position": row["position"], "updated_at": row["updated_at"],
    }


@router.get("/state")
def get_state(user=Depends(current_user)):
    return _state(user["id"])


@router.post("/state")
def set_state(body: MediaCommandRequest, user=Depends(current_user)):
    state = _state(user["id"])
    action = body.action
    playlist = state["playlist"]
    track = state["track"]
    playing = state["playing"]
    volume = state["volume"]
    position = state["position"]

    if action == "play":
        playing = True
    elif action == "pause":
        playing = False
    elif action == "next":
        if playlist:
            index = playlist.index(track) if track in playlist else -1
            track = playlist[(index + 1) % len(playlist)]
            position = 0
        playing = bool(track)
    elif action == "prev":
        if playlist:
            index = playlist.index(track) if track in playlist else 0
            track = playlist[(index - 1) % len(playlist)]
            position = 0
        playing = bool(track)
    elif action == "volume":
        try:
            volume = max(0, min(100, int(body.value)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "音量必须是 0~100 的整数") from exc
    elif action == "select":
        if body.track:
            track = body.track
            position = 0
            playing = True
    elif action == "playlist":
        playlist = [str(t)[:200] for t in (body.value or [])][:200]
        if track not in playlist:
            track = playlist[0] if playlist else ""
    elif action == "position":
        try:
            position = max(0, int(body.value))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "播放位置无效") from exc
    else:
        raise HTTPException(400, f"不支持的播放动作：{action}")

    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO media_state (user_id,track,playlist,playing,volume,position,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (user["id"], track, json.dumps(playlist, ensure_ascii=False), 1 if playing else 0,
             volume, position, now_iso()),
        )
    if action in ("play", "pause", "next", "prev", "volume"):
        write_log(user["id"], f"媒体 {action}", "", "media", action, 0, "success",
                  {"action": action, "track": track})
    return {"track": track, "playlist": playlist, "playing": playing,
            "volume": volume, "position": position}
