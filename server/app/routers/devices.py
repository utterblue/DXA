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
_QR_SESSIONS: dict[str, dict] = {}


@router.get("/qr")
def device_qr(user=Depends(current_user)):
    """生成扫码授权会话（演示环境返回本地授权码，真实环境替换为米家 OAuth 二维码）。"""
    code = "DXA-" + secrets.token_hex(4).upper()
    _QR_SESSIONS[code] = {"user_id": user["id"], "expires_at": time.time() + 300}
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
    session = _QR_SESSIONS.pop(code, None)
    if session and session["user_id"] != user["id"]:
        raise HTTPException(403, "授权码不属于当前账号")
    if not session and len(code) < 4:
        raise HTTPException(400, "授权码无效")
    expires = f"{now_iso()[:10]}T23:59:59+00:00"
    with get_conn() as conn:
        if devices.demo_enabled():
            for index, device in enumerate(devices.DEVICE_CATALOG.values()):
                conn.execute(
                    "INSERT OR REPLACE INTO device_auth (id,user_id,device_id,name,room,token_cipher,expires_at,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, user["id"], device["id"], device["name"], device["room"],
                     encrypt_credential(f"mock-token-{code}-{index}"), expires, now_iso()),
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
    # Home Assistant 设备接入即授权；演示设备仍需先扫码授权
    if not str(body.device_id).startswith("ha:"):
        with get_conn() as conn:
            allowed = conn.execute(
                "SELECT 1 FROM device_auth WHERE user_id=? AND device_id=?", (user["id"], body.device_id)
            ).fetchone()
        if not allowed:
            raise HTTPException(403, "设备未授权，请先在设备页完成扫码授权")
    result = devices.control_device(user["id"], body.device_id, body.action, body.value)
    write_log(user["id"], f"控制 {body.device_id} {body.action} {body.value or ''}", "", "device",
              result.get("message", ""), 0, "success" if result["ok"] else "failed", result)
    if not result["ok"]:
        raise HTTPException(400, result["message"])
    return result


@router.post("/report")
def device_report(body: DeviceReportRequest, user=Depends(current_user)):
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
