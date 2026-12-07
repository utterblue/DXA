"""运维接口：总览、日志、告警与 Prometheus 指标。"""
from __future__ import annotations

import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse

from .. import config, homeassistant, services, settings
from ..db import get_conn, now_iso
from ..deps import add_alert, current_user
from .. import devices

router = APIRouter(prefix="/api/v1/admin", tags=["ops"])
START_TIME = time.time()


def _is_admin(user: dict) -> bool:
    """管理员身份来自数据库显式字段，不再靠用户名/注册顺序推断。"""
    if bool(user.get("is_admin")) or user.get("username") == config.ADMIN_USERNAME:
        return True
    # 兼容旧库：没有任何显式管理员时，仍沿用“最早注册账号”兜底。
    with get_conn() as conn:
        row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user.get("id"),)).fetchone()
        if row and row["is_admin"]:
            return True
        admins = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0]
        if admins:
            return False
        earliest = conn.execute("SELECT id FROM users ORDER BY created_at ASC LIMIT 1").fetchone()
    return bool(earliest and earliest["id"] == user.get("id"))


def _require_admin(user: dict) -> None:
    if not _is_admin(user):
        raise HTTPException(403, "需要管理员权限")


def _audit(actor: str, action: str, target: str = "", detail: str = "") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO audit_logs (id,actor,action,target,detail,created_at) VALUES (?,?,?,?,?,?)",
            (time.time_ns().__str__(), actor, action, target[:100], detail[:500], now_iso()),
        )


@router.get("/capabilities")
def capabilities(user=Depends(current_user)):
    sms_cfg = settings.get("sms")
    asr_cfg = settings.get("asr")
    traffic_cfg = settings.get("traffic")
    return {
        "version": config.APP_VERSION,
        "llm": services.llm_configured(),
        "asr": services.asr_configured(),
        "asr_engine": services.asr_engine(),
        "tts": services.tts_configured(),
        "tts_engine": services.tts_engine(),
        "sms": bool((sms_cfg.get("provider") and sms_cfg.get("api_key")) or sms_cfg.get("dev_mode")),
        "sms_dev_mode": bool(sms_cfg.get("dev_mode")),
        "traffic": bool(traffic_cfg.get("api") and traffic_cfg.get("api_key")),
        "ha": homeassistant.is_enabled(),
        "ha_devices": len(homeassistant.load_devices()) if homeassistant.is_enabled() else 0,
        "demo_devices": len(devices.DEVICE_CATALOG) if devices.demo_enabled() else 0,
        "admin": _is_admin(user),
        "builtin_scenes": len(devices.BUILTIN_SCENES),
        "devices": len(devices.get_devices(user["id"])),
    }


@router.get("/overview")
def overview(user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM command_logs").fetchone()[0]
        success = conn.execute("SELECT COUNT(*) FROM command_logs WHERE status='success'").fetchone()[0]
        avg = conn.execute("SELECT AVG(latency_ms) FROM command_logs").fetchone()[0] or 0
        p95 = conn.execute(
            "SELECT latency_ms FROM command_logs ORDER BY latency_ms LIMIT 1 "
            "OFFSET (SELECT CAST(COUNT(*) * 0.95 AS INTEGER) FROM command_logs)"
        ).fetchone()
        intents = conn.execute(
            "SELECT intent, COUNT(*) AS n FROM command_logs GROUP BY intent ORDER BY n DESC"
        ).fetchall()
        today = conn.execute(
            "SELECT COUNT(*) FROM command_logs WHERE created_at >= ?", (now_iso()[:10],)
        ).fetchone()[0]
    return {
        "users": users, "commands": total, "commands_today": today,
        "success_rate": round(success / total * 100, 1) if total else 0,
        "avg_latency_ms": round(avg, 1),
        "p95_latency_ms": p95["latency_ms"] if p95 else 0,
        "intents": [dict(r) for r in intents],
        "uptime_seconds": int(time.time() - START_TIME),
    }


@router.get("/logs")
def logs(limit: int = Query(100, ge=1, le=1000), user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT l.id,l.created_at,u.username,l.intent,l.recognized_text,l.status,l.latency_ms "
            "FROM command_logs l LEFT JOIN users u ON u.id=l.user_id "
            "ORDER BY l.created_at DESC LIMIT ?", (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/alerts")
def alerts(include_resolved: bool = False, user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM alerts WHERE (? = 1 OR resolved = 0) ORDER BY created_at DESC LIMIT 100",
            (1 if include_resolved else 0,),
        ).fetchall()
    result = [dict(r) for r in rows]
    # 动态检查：服务端能力缺失与设备异常
    if not services.llm_configured():
        result.append({"id": "cap-llm", "level": "info", "source": "config",
                       "message": "未配置大模型 API，开放问答将使用规则降级", "created_at": now_iso()})
    if not (config.ASR_API_BASE and config.ASR_API_KEY):
        result.append({"id": "cap-asr", "level": "info", "source": "config",
                       "message": "未配置 ASR，语音输入不可用（客户端仍支持文字输入）", "created_at": now_iso()})
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM command_logs WHERE created_at >= ? GROUP BY status",
            (now_iso()[:10],),
        ).fetchall()
    total_today = sum(r["n"] for r in rows)
    failed_today = sum(r["n"] for r in rows if r["status"] != "success")
    if total_today >= 5 and failed_today / total_today > 0.3:
        result.append({"id": "alert-failure-rate", "level": "warning", "source": "metrics",
                       "message": f"今日失败率 {failed_today / total_today * 100:.0f}%，请检查外部依赖",
                       "created_at": now_iso()})
    return result


@router.post("/alerts")
def create_alert(level: str = Query(default="info"), message: str = Query(...), user=Depends(current_user)):
    _require_admin(user)
    add_alert(level, message, "manual", user["id"])
    return {"ok": True}


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: str, user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        conn.execute("UPDATE alerts SET resolved=1 WHERE id=?", (alert_id,))
    return {"ok": True}


@router.get("/users")
def list_users(user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id,username,is_admin,token_version,created_at FROM users ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


@router.put("/users/{user_id}/role")
def set_user_role(user_id: str, is_admin: bool, user=Depends(current_user)):
    """显式授予/收回管理员角色，写入审计日志。"""
    _require_admin(user)
    with get_conn() as conn:
        target = conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(404, "用户不存在")
        admins = conn.execute(
            "SELECT COUNT(*) FROM users WHERE is_admin=1 AND id<>?", (user_id,)
        ).fetchone()[0]
        if admins == 0 and not is_admin:
            raise HTTPException(400, "至少保留一名管理员")
        conn.execute("UPDATE users SET is_admin=?, token_version=token_version+1 WHERE id=?",
                     (1 if is_admin else 0, user_id))
    _audit(user["id"], "set_role", user_id, f"is_admin={is_admin}")
    return {"ok": True, "user_id": user_id, "is_admin": bool(is_admin)}


@router.get("/audit")
def audit_logs(limit: int = Query(100, ge=1, le=500), user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(user=Depends(current_user)):
    _require_admin(user)
    with get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM command_logs").fetchone()[0]
        success = conn.execute("SELECT COUNT(*) FROM command_logs WHERE status='success'").fetchone()[0]
        latency = conn.execute("SELECT AVG(latency_ms) FROM command_logs").fetchone()[0] or 0
        errors = total - success
    lines = [
        "# HELP dxa_users_total 注册用户总数",
        "# TYPE dxa_users_total gauge",
        f"dxa_users_total {users}",
        "# HELP dxa_commands_total 指令总数",
        "# TYPE dxa_commands_total counter",
        f"dxa_commands_total {total}",
        "# HELP dxa_commands_failed_total 失败指令数",
        "# TYPE dxa_commands_failed_total counter",
        f"dxa_commands_failed_total {errors}",
        "# HELP dxa_command_latency_ms_avg 平均响应耗时",
        "# TYPE dxa_command_latency_ms_avg gauge",
        f"dxa_command_latency_ms_avg {round(latency, 2)}",
        "# HELP dxa_uptime_seconds 进程运行时长",
        "# TYPE dxa_uptime_seconds gauge",
        f"dxa_uptime_seconds {int(time.time() - START_TIME)}",
        "",
    ]
    return "\n".join(lines)
