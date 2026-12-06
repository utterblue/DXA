"""场景联动：内置场景 + 用户自定义场景。"""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException

from .. import devices
from ..db import get_conn, now_iso
from ..deps import current_user, write_log
from ..schemas import SceneRequest

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])


@router.get("")
def list_scenes(user=Depends(current_user)):
    return devices.get_scenes(user["id"])


@router.post("")
def create_scene(body: SceneRequest, user=Depends(current_user)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "场景名称不能为空")
    if not body.actions:
        raise HTTPException(400, "场景至少包含一个设备动作")
    invalid = [a for a in body.actions if not devices.find_device(str(a.get("device_id") or ""))]
    if invalid:
        raise HTTPException(400, "场景中存在未知设备")
    scene_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO scenes (id,user_id,name,actions,builtin,created_at) VALUES (?,?,?,?,0,?)",
            (scene_id, user["id"], name[:60],
             json.dumps(body.actions[:30], ensure_ascii=False)[:4000], now_iso()),
        )
    return {"id": scene_id, "name": name, "actions": body.actions, "builtin": False}


@router.put("/{scene_id}")
def update_scene(scene_id: str, body: SceneRequest, user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM scenes WHERE id=? AND user_id=?", (scene_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "场景不存在")
        if row["builtin"]:
            raise HTTPException(400, "内置场景不支持修改，可新建自定义场景")
        conn.execute(
            "UPDATE scenes SET name=?,actions=? WHERE id=?",
            (body.name.strip()[:60], json.dumps(body.actions[:30], ensure_ascii=False)[:4000], scene_id),
        )
    return {"id": scene_id, "name": body.name, "actions": body.actions, "builtin": False}


@router.delete("/{scene_id}")
def delete_scene(scene_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT builtin FROM scenes WHERE id=? AND user_id=?", (scene_id, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "场景不存在")
        if row["builtin"]:
            raise HTTPException(400, "内置场景不能删除")
        conn.execute("DELETE FROM scenes WHERE id=? AND user_id=?", (scene_id, user["id"]))
    return {"ok": True}


@router.post("/{scene_id}/execute")
def execute_scene(scene_id: str, user=Depends(current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM scenes WHERE id=? AND user_id=?", (scene_id, user["id"])
        ).fetchone()
    if not row:
        raise HTTPException(404, "场景不存在")
    actions = json.loads(row["actions"] or "[]")
    results = []
    for action in actions:
        outcome = devices.control_device(
            user["id"], action.get("device_id", ""), action.get("action", "on"), action.get("value")
        )
        results.append(outcome)
    ok_count = len([r for r in results if r.get("ok")])
    summary = f"{row['name']}执行完成，{ok_count}/{len(actions)} 个设备响应"
    write_log(user["id"], f"执行场景 {row['name']}", "", "scene", summary, 0,
              "success" if ok_count else "failed", {"results": results})
    return {"ok": ok_count > 0, "scene": row["name"], "executed": ok_count,
            "total": len(actions), "results": results, "message": summary}
