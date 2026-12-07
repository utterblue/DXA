"""系统配置：第三方能力（大模型/ASR/TTS/短信/路况）与 Home Assistant 接入。

密钥只写不读：GET 只返回“是否已配置”，PUT 传空串表示保持原值，传 __CLEAR__ 表示清除。
所有写操作要求管理员（首个注册账号或 DXA_ADMIN_USER）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from .. import devices, homeassistant, services, settings
from ..deps import current_user
from .ops import _is_admin, _require_admin

router = APIRouter(prefix="/api/v1/admin", tags=["settings"])


@router.get("/settings")
def read_settings(user=Depends(current_user)):
    _require_admin(user)
    return {
        "groups": settings.all_public(),
        "order": ["llm", "asr", "tts", "sms", "traffic", "ha", "devices"],
        "capabilities": {
            "llm": services.llm_configured(),
            "asr": services.asr_configured(),
            "asr_engine": services.asr_engine(),
            "tts": services.tts_configured(),
            "ha": homeassistant.is_enabled(),
            "ha_devices": len(homeassistant.load_devices()) if homeassistant.is_enabled() else 0,
        },
    }


@router.put("/settings/{group}")
def write_settings(group: str, body: dict[str, Any], user=Depends(current_user)):
    _require_admin(user)
    if group not in settings.GROUP_SPECS:
        raise HTTPException(404, "未知的配置分组")
    settings.save(group, body or {})
    return {"ok": True, "group": group, "values": settings.public(group)}


@router.post("/settings/{group}/test")
def test_settings(group: str, user=Depends(current_user)):
    """就地验证配置是否真的能用，避免“填了但没生效”。"""
    _require_admin(user)
    if group == "llm":
        text = services.call_llm("只回复四个字：配置正常")
        return {"ok": bool(text), "message": text or "调用失败：请检查接口地址、Key、模型名与网络"}
    if group == "tts":
        audio, _media, source = services.synthesize("语音合成测试，配置正常")
        ok = source in ("provider", "edge", "cache") and len(audio) > 800
        label = {
            "provider": "第三方接口", "edge": "内置免费 Edge 语音", "cache": "本地缓存",
        }.get(source, source)
        if not ok:
            return {"ok": False, "message": "合成失败：当前返回的是内置占位音，请检查接口地址与 Key"}
        message = "合成成功（%.1f KB，来源 %s）" % (len(audio) / 1024, label)
        if source == "edge" and services._TTS_LAST_ERROR:
            message += "；第三方接口不可用，已自动降级（%s）" % services._TTS_LAST_ERROR[:90]
        return {"ok": True, "message": message}
    if group == "asr":
        engine = services.asr_engine()
        if engine == "none":
            return {"ok": False, "message": "语音识别未配置：请填写接口地址与 API Key（推荐硅基流动 SenseVoiceSmall）"}
        label = "第三方接口"
        # 先合成一句再识别回来，真实验证整条链路，不用等用户现场录音
        try:
            audio, _media, source = services.synthesize("打开客厅的灯")
            text = "" if source == "placeholder" else services.transcribe(audio, "asr-test.mp3")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"{label}识别失败：{exc}"}
        if not text:
            return {"ok": False, "message": f"{label}返回空结果，请检查音频链路或稍后重试"}
        return {"ok": True, "message": f"{label}可用，回环识别结果：{text[:60]}"}
    if group == "sms":
        cfg = settings.get("sms")
        if cfg.get("provider") and cfg.get("api_key"):
            return {"ok": True, "message": "已配置短信网关（未发送测试短信，避免产生费用）"}
        if cfg.get("dev_mode"):
            return {"ok": True, "message": "开发模式：验证码会随接口返回，不实际发短信"}
        return {"ok": False, "message": "既未配置网关也未开启开发模式，手机验证码登录不可用"}
    if group == "traffic":
        data = services.get_traffic("北京", "三环")
        ok = data.get("source") == "provider"
        return {"ok": ok, "message": "路况接口可用" if ok else
                "未接上路况接口，当前按时间段给出估算（%s）" % data.get("error", "")[:80]}
    if group == "ha":
        try:
            info = homeassistant.test_connection()
        except homeassistant.HAError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"连接成功：{info.get('message')}"}
    return {"ok": True, "message": "该分组无需测试"}


@router.post("/settings/ha/sync")
def sync_home_assistant(user=Depends(current_user)):
    _require_admin(user)
    if not homeassistant.is_enabled():
        raise HTTPException(400, "请先填写 Home Assistant 地址与长期访问令牌，并勾选启用")
    try:
        result = homeassistant.sync_entities()
    except homeassistant.HAError as exc:
        raise HTTPException(400, str(exc)) from exc
    # 同步后必须把实体分配出去，否则设备管理里看不到（1.6.0 的 ACL 没有分配入口）。
    result["assigned"] = _grant_ha_devices()
    return result


def _grant_ha_devices() -> int:
    """把当前已同步的 HA 实体分配给现有账号，返回新增的授权条数。"""
    from ..db import get_conn, now_iso

    items = homeassistant.load_devices()
    if not items:
        return 0
    with get_conn() as conn:
        users = [row["id"] for row in conn.execute("SELECT id FROM users").fetchall()]
        granted = 0
        stamp = now_iso()
        for user_id in users:
            for device in items:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO user_device_acl (user_id,device_id,source,created_at) "
                    "VALUES (?,?,'ha',?)", (user_id, device["id"], stamp)
                )
                granted += cur.rowcount
    return granted


@router.get("/settings/ha/entities")
def list_ha_entities(user=Depends(current_user)):
    _require_admin(user)
    items = homeassistant.load_devices() if homeassistant.is_enabled() else []
    return {"count": len(items), "items": items}


@router.put("/users/{user_id}/devices/{device_id}")
def assign_user_device(user_id: str, device_id: str, user=Depends(current_user)):
    """管理员把设备（尤其是 HA 实体）显式分配给某个用户。"""
    _require_admin(user)
    from ..db import get_conn

    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone():
            raise HTTPException(404, "用户不存在")
    source = "ha" if str(device_id).startswith("ha:") else "demo"
    if not devices.assign_device(user_id, device_id, source):
        raise HTTPException(404, "设备不存在")
    _audit_device(user["id"], "assign_device", user_id, device_id)
    return {"ok": True, "user_id": user_id, "device_id": device_id, "source": source}


@router.delete("/users/{user_id}/devices/{device_id}")
def revoke_user_device(user_id: str, device_id: str, user=Depends(current_user)):
    """管理员收回设备归属，立即生效于控制、场景与语音入口。"""
    _require_admin(user)
    if not devices.unassign_device(user_id, device_id):
        raise HTTPException(404, "该用户未持有此设备")
    _audit_device(user["id"], "revoke_device", user_id, device_id)
    return {"ok": True, "user_id": user_id, "device_id": device_id}


def _audit_device(actor: str, action: str, target: str, detail: str) -> None:
    from ..db import get_conn, now_iso
    import uuid

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO audit_logs (id,actor,action,target,detail,created_at) VALUES (?,?,?,?,?,?)",
            (uuid.uuid4().hex, actor, action, target, detail, now_iso()),
        )
