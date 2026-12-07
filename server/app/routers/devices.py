"""设备授权、发现、控制、状态查询与上报。"""
from __future__ import annotations

import json
import secrets
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import devices
from ..db import get_conn, now_iso
from ..deps import current_user, write_log
from ..schemas import DeviceAuthRequest, DeviceControlRequest, DeviceReportRequest
from ..security import encrypt_credential

router = APIRouter(prefix="/api/v1/device", tags=["device"])


@router.get("/qr")
def device_qr(user=Depends(current_user)):
    """生成扫码授权会话，落库保存，多副本部署也能共享。"""
    code = "DXA-" + secrets.token_hex(8).upper()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO device_auth_sessions (code,user_id,expires_at,used,created_at) "
            "VALUES (?,?,?,0,?)", (code, user["id"], int(time.time()) + 300, now_iso())
        )
    return {
        "code": code,
        "expires_in": 300,
        "mode": "demo",
        "instruction": "打开米家 App → 我的 → 更多设置 → 添加设备授权，输入该授权码；"
                       "接入米家官方 OAuth 后将改为扫码直接授权。",
        "qr_payload": f"dxa://device-auth?code={code}",
    }


@router.post("/auth")
def device_auth(body: DeviceAuthRequest, user=Depends(current_user)):
    code = (body.code or "").strip()
    if not code:
        raise HTTPException(400, "授权码无效")
    with get_conn() as conn:
        session = conn.execute(
            "SELECT * FROM device_auth_sessions WHERE code=?", (code,)
        ).fetchone()
        if not session:
            raise HTTPException(400, "授权码无效或已过期")
        if session["user_id"] != user["id"]:
            raise HTTPException(403, "授权码不属于当前账号")
        if session["used"] or session["expires_at"] < int(time.time()):
            raise HTTPException(400, "授权码已使用或已过期")
        conn.execute("UPDATE device_auth_sessions SET used=1 WHERE code=?", (code,))

        expires = f"{now_iso()[:10]}T23:59:59+00:00"
        if devices.demo_enabled():
            for index, device in enumerate(devices.DEVICE_CATALOG.values()):
                conn.execute(
                    "INSERT OR REPLACE INTO device_auth (id,user_id,device_id,name,room,token_cipher,expires_at,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, user["id"], device["id"], device["name"], device["room"],
                     encrypt_credential(f"mock-token-{code}-{index}"), expires, now_iso()),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO user_device_acl (user_id,device_id,source,created_at) "
                    "VALUES (?,?,'demo',?)", (user["id"], device["id"], now_iso())
                )
    devices.ensure_user_devices(user["id"])
    scope = "demo+home-assistant" if devices.demo_enabled() else "home-assistant"
    return {"authorized": True, "devices": devices.get_devices(user["id"]), "scope": scope}


@router.post("/discover")
def discover(user=Depends(current_user)):
    """局域网发现：真实实现使用 mDNS/SSDP，这里返回目录内可见设备。"""
    devices.ensure_user_devices(user["id"])
    found = devices.get_devices(user["id"])
    write_log(user["id"], "扫描局域网设备", "", "device_scan",
              f"发现 {len(found)} 个设备", 0, "success", {"count": len(found)})
    return {"count": len(found), "devices": found}


@router.get("/list")
def device_list(user=Depends(current_user)):
    return devices.get_devices(user["id"])


@router.get("/status")
def device_status(device_id: Optional[str] = Query(default=None), user=Depends(current_user)):
    all_devices = devices.get_devices(user["id"])
    if device_id:
        target = next((d for d in all_devices if d["id"] == device_id), None)
        if not target:
            raise HTTPException(404, "未找到该设备")
        return target
    offline = [d["name"] for d in all_devices if not d["online"]]
    low_battery = [f"{d['name']}({d['state'].get('battery')}%)" for d in all_devices
                   if d["state"].get("battery") is not None and d["state"]["battery"] < 20]
    return {
        "total": len(all_devices),
        "online": len([d for d in all_devices if d["online"]]),
        "offline": offline,
        "low_battery": low_battery,
        "devices": all_devices,
    }


@router.post("/control")
def device_control(body: DeviceControlRequest, user=Depends(current_user)):
    # 含 HA 设备在内的所有设备都走统一 ACL；核心层还会再校验一次。
    if not devices.is_device_allowed(user["id"], body.device_id):
        raise HTTPException(403, "设备未授权给当前账号")
    result = devices.control_device(user["id"], body.device_id, body.action, body.value)
    write_log(user["id"], f"控制 {body.device_id} {body.action} {body.value or ''}", "", "device",
              result.get("message", ""), 0, "success" if result["ok"] else "failed", result)
    if not result["ok"]:
        raise HTTPException(400, result["message"])
    return result


@router.post("/report")
def device_report(body: DeviceReportRequest, user=Depends(current_user)):
    if not devices.is_device_allowed(user["id"], body.device_id):
        raise HTTPException(403, "设备未授权给当前账号")
    payload = {
        "device_id": body.device_id, "action": body.action, "value": body.value,
        "status": body.status, "detail": body.detail,
    }
    write_log(user["id"], f"上报 {body.device_id} {body.action}", "", "device_report",
              body.detail or body.status, 0, body.status, payload)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload FROM device_states WHERE user_id=? AND device_id=?",
            (user["id"], body.device_id),
        ).fetchone()
    if row and body.value is not None:
        state = json.loads(row["payload"] or "{}")
        if body.action in ("on", "off"):
            state["on"] = body.action == "on"
        with get_conn() as conn:
            conn.execute(
                "UPDATE device_states SET payload=?,updated_at=? WHERE user_id=? AND device_id=?",
                (json.dumps(state, ensure_ascii=False), now_iso(), user["id"], body.device_id),
            )
    return {"ok": True}
