"""DXA 服务端入口：FastAPI + SQLite，提供账号、问答、设备与运维接口。"""
from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Body, Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from . import config, services
from .db import get_conn, init_db, now_iso
from .schemas import (
    DeviceAuthRequest, DeviceControlRequest, DeviceReportRequest, LoginRequest,
    ProfileUpdate, QueryRequest, RefreshRequest, RegisterRequest, SkillRequest,
)
from .security import (
    create_access_token, decode_access_token, decrypt_credential, encrypt_credential,
    hash_password, new_refresh_token, verify_password,
)

MOCK_DEVICES: dict[str, dict[str, Any]] = {
    "light-living": {"id": "light-living", "name": "客厅主灯", "room": "客厅", "type": "light", "on": True, "brightness": 78},
    "ac-living": {"id": "ac-living", "name": "客厅空调", "room": "客厅", "type": "ac", "on": True, "temperature": 26, "mode": "制冷"},
    "air-bedroom": {"id": "air-bedroom", "name": "空气净化器", "room": "卧室", "type": "purifier", "on": True, "mode": "自动"},
    "robot-living": {"id": "robot-living", "name": "扫地机器人", "room": "客厅", "type": "robot", "on": False, "battery": 86},
    "tv-living": {"id": "tv-living", "name": "小米电视", "room": "客厅", "type": "tv", "on": False, "status": "离线"},
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="DXA Server", version="1.0.0", description="DXA 桌面语音助手服务端", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- 公共 helpers ----------

def _public_user(row) -> dict:
    return {
        "id": row["id"], "username": row["username"], "city": row["city"],
        "common_places": json.loads(row["common_places"]), "language": row["language"],
        "voice": row["voice"], "topmost": bool(row["topmost"]), "created_at": row["created_at"],
    }


def _user_by_id(user_id: str):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "缺少访问令牌")
    user_id = decode_access_token(authorization.split(" ", 1)[1].strip())
    if not user_id:
        raise HTTPException(401, "访问令牌无效或已过期")
    row = _user_by_id(user_id)
    if not row:
        raise HTTPException(401, "用户不存在")
    return dict(row)


def _write_log(user_id: str, raw: str, recognized: str, intent: str,
               answer: str, latency_ms: int, status: str, result: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO command_logs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, user_id, raw[:2000], recognized[:2000], intent,
             answer[:4000], latency_ms, status, json.dumps(result, ensure_ascii=False)[:4000], now_iso()),
        )


def _control_device(device_id: str, action: str, value: Any) -> dict:
    device = MOCK_DEVICES.get(device_id)
    if not device:
        return {"ok": False, "message": "未找到该设备"}
    if action in ("on", "open", "打开"):
        device["on"] = True
    elif action in ("off", "close", "关闭"):
        device["on"] = False
    elif action in ("set", "调", "set_temperature", "set_brightness"):
        key = "temperature" if device["type"] == "ac" else "brightness"
        try:
            device[key] = int(value)
            device["on"] = True
        except (TypeError, ValueError):
            return {"ok": False, "message": "参数值无效"}
    else:
        return {"ok": False, "message": f"暂不支持动作：{action}"}
    return {"ok": True, "device": device}


def _answer_for(intent: str, text: str, user: dict, history: list | None) -> tuple[str, dict]:
    city = user["city"] or config.DEFAULT_CITY
    if intent == "time":
        data = services.get_time(city)
        return f"{data['date']} {data['time']}，{data['weekday']}。", data
    if intent == "weather":
        data = services.get_weather(city)
        if data.get("temperature") is None:
            return f"暂时无法获取{city}天气：{data.get('error', '服务不可用')}。", data
        return (f"{city}现在{data['description']}，{data['temperature']}℃，"
                f"湿度{data['humidity']}%，今天 {data['low']}~{data['high']}℃。"), data
    if intent == "calculate":
        return services.calculate(text), {}
    if intent == "device":
        device_id = "ac-living" if "空调" in text else "light-living" if "灯" in text else "light-living"
        action = "set" if re.search(r"调|设为|改成", text) else "on" if "打开" in text else "off" if "关闭" in text else "on"
        match = re.search(r"(\d+)\s*度", text)
        result = _control_device(device_id, action, int(match.group(1)) if match else None)
        return ("已执行设备控制指令。" if result["ok"] else result["message"]), result
    if intent == "reminder":
        match = re.search(r"(\d{1,2})\s*点", text)
        return (f"已记录提醒：{match.group(0)}。" if match else "请告诉我提醒时间，例如：设置 7 点闹钟。"), {"match": bool(match)}
    if intent == "media":
        return "已收到播放控制指令，客户端媒体通道将执行。", {}
    if intent == "translate":
        llm = services.call_llm(text, history)
        return llm or "翻译服务尚未配置，请在服务端设置大模型 API。", {}
    llm = services.call_llm(text, history)
    return llm or (
        f"我收到你的问题：“{text}”。当前服务端未配置大模型 API，"
        "已按规则回答；配置 DXA_LLM_API_BASE 与 DXA_LLM_API_KEY 后可获得开放问答能力。"
    ), {}


# ---------- 健康检查 ----------

@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": "dxa-server", "version": app.version}


# ---------- 账号与鉴权 ----------

@app.post("/api/v1/auth/register")
def register(body: RegisterRequest):
    if len(body.username.strip()) < 3 or len(body.password) < 6:
        raise HTTPException(400, "账号至少 3 字符，密码至少 6 位")
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (body.username.strip(),)).fetchone():
            raise HTTPException(409, "账号已存在")
        user_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO users VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, body.username.strip(), hash_password(body.password), config.DEFAULT_CITY,
             "[]", "zh-CN", "标准女声", 1, now_iso()),
        )
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return {"user": _public_user(row), "access_token": create_access_token(user_id)}


@app.post("/api/v1/auth/login")
def login(body: LoginRequest):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (body.username.strip(),)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "账号或密码错误")
    refresh = new_refresh_token()
    with get_conn() as conn:
        conn.execute("INSERT INTO refresh_tokens VALUES (?,?,?)", (refresh, row["id"], int(time.time()) + 30 * 86400))
    return {
        "access_token": create_access_token(row["id"]), "refresh_token": refresh,
        "user": _public_user(row),
    }


@app.post("/api/v1/auth/refresh")
def refresh(body: RefreshRequest):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM refresh_tokens WHERE token=?", (body.refresh_token,)).fetchone()
        if not row or row["expires_at"] < int(time.time()):
            raise HTTPException(401, "刷新令牌无效或已过期")
        user = conn.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
    if not user:
        raise HTTPException(401, "用户不存在")
    return {"access_token": create_access_token(user["id"])}


# ---------- 用户资料 ----------

@app.get("/api/v1/user/profile")
def get_profile(user=Depends(current_user)):
    row = _user_by_id(user["id"])
    return _public_user(row)


@app.put("/api/v1/user/profile")
def put_profile(body: ProfileUpdate, user=Depends(current_user)):
    fields, values = [], []
    if body.city is not None:
        fields.append("city=?"); values.append(body.city.strip()[:80])
    if body.common_places is not None:
        fields.append("common_places=?"); values.append(json.dumps(body.common_places, ensure_ascii=False)[:1000])
    if body.language is not None:
        fields.append("language=?"); values.append(body.language[:40])
    if body.voice is not None:
        fields.append("voice=?"); values.append(body.voice[:40])
    if body.topmost is not None:
        fields.append("topmost=?"); values.append(1 if body.topmost else 0)
    if fields:
        with get_conn() as conn:
            conn.execute(f"UPDATE users SET {','.join(fields)} WHERE id=?", values + [user["id"]])
    return _public_user(_user_by_id(user["id"]))


# ---------- 语音识别与合成 ----------

@app.post("/api/v1/voice/recognize")
async def recognize(audio: UploadFile = File(...), user=Depends(current_user)):
    raw = await audio.read()
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "音频文件过大（上限 20MB）")
    try:
        text = services.transcribe(raw, audio.filename or "audio.wav")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"语音识别暂不可用：{exc}") from exc
    return {"text": text, "provider": "configured"}


@app.get("/api/v1/voice/synthesize")
def synthesize(text: str = Query(..., max_length=1000), user=Depends(current_user)):
    audio, media_type, source = services.synthesize(text)
    return Response(content=audio, media_type=media_type, headers={"X-DXA-TTS-Source": source})


# ---------- 问答主链路 ----------

@app.post("/api/v1/assistant/query")
def query(body: QueryRequest, user=Depends(current_user)):
    started = time.perf_counter()
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "指令不能为空")

    with get_conn() as conn:
        skill = conn.execute(
            "SELECT answer FROM custom_skills WHERE user_id=? AND enabled=1 AND question=? ORDER BY created_at DESC LIMIT 1",
            (user["id"], text),
        ).fetchone()
    if skill:
        answer, intent, result = skill["answer"], "custom_skill", {"source": "custom_skill"}
    else:
        intent = services.detect_intent(text)
        answer, result = _answer_for(intent, text, user, body.history)

    latency = int((time.perf_counter() - started) * 1000)
    _write_log(user["id"], text, text, intent, answer, latency, "success", result)
    return {
        "text": answer, "intent": intent, "result": result, "latency_ms": latency,
        "audio_url": "/api/v1/voice/synthesize?text=" + urllib_quote(answer),
        "need_local_device_control": intent == "device",
    }


def urllib_quote(text: str) -> str:
    from urllib.parse import quote
    return quote(text[:300])


# ---------- 设备授权与控制 ----------

@app.post("/api/v1/device/auth")
def device_auth(body: DeviceAuthRequest, user=Depends(current_user)):
    """演示授权：真实项目应走米家官方 OAuth/扫码回调换取凭证。"""
    code = (body.code or "").strip()
    if len(code) < 4:
        raise HTTPException(400, "授权码无效")
    with get_conn() as conn:
        for index, device in enumerate(MOCK_DEVICES.values()):
            conn.execute(
                "INSERT OR REPLACE INTO device_auth VALUES (?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, user["id"], device["id"], device["name"], device["room"],
                 encrypt_credential(f"mock-token-{code}-{index}"),
                 now_iso()[:10] + "T00:00:00+00:00", now_iso()),
            )
    return {"authorized": True, "devices": list(MOCK_DEVICES.values()), "scope": "local-lan-demo"}


@app.get("/api/v1/device/list")
def device_list(user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT device_id FROM device_auth WHERE user_id=?", (user["id"],)).fetchall()
    authorized = {r["device_id"] for r in rows}
    return [dict(d, authorized=d["id"] in authorized) for d in MOCK_DEVICES.values()]


@app.post("/api/v1/device/control")
def device_control(body: DeviceControlRequest, user=Depends(current_user)):
    with get_conn() as conn:
        allowed = conn.execute(
            "SELECT 1 FROM device_auth WHERE user_id=? AND device_id=?", (user["id"], body.device_id)
        ).fetchone()
    if not allowed:
        raise HTTPException(403, "设备未授权")
    result = _control_device(body.device_id, body.action, body.value)
    _write_log(user["id"], f"控制 {body.device_id} {body.action}", "", "device",
               json.dumps(result, ensure_ascii=False), 0, "success" if result["ok"] else "failed", result)
    return result


@app.post("/api/v1/device/report")
def device_report(body: DeviceReportRequest, user=Depends(current_user)):
    result = {
        "device_id": body.device_id, "action": body.action, "value": body.value,
        "status": body.status, "detail": body.detail,
    }
    _write_log(user["id"], f"上报 {body.device_id} {body.action}", "", "device_report",
               body.detail or body.status, 0, body.status, result)
    return {"ok": True}


# ---------- 历史与自定义技能 ----------

@app.get("/api/v1/history")
def history(
    limit: int = Query(50, ge=1, le=500), intent: Optional[str] = None, user=Depends(current_user)
):
    sql = "SELECT * FROM command_logs WHERE user_id=?"
    params: list[Any] = [user["id"]]
    if intent:
        sql += " AND intent=?"
        params.append(intent)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/v1/admin/overview")
def overview(user=Depends(current_user)):
    with get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM command_logs").fetchone()[0]
        success = conn.execute("SELECT COUNT(*) FROM command_logs WHERE status='success'").fetchone()[0]
        avg = conn.execute("SELECT AVG(latency_ms) FROM command_logs").fetchone()[0] or 0
        intents = conn.execute(
            "SELECT intent, COUNT(*) AS n FROM command_logs GROUP BY intent ORDER BY n DESC"
        ).fetchall()
    return {
        "users": users, "commands": total, "success_rate": round(success / total * 100, 1) if total else 0,
        "avg_latency_ms": round(avg, 1), "intents": [dict(r) for r in intents],
    }


@app.post("/api/v1/skills")
def create_skill(body: SkillRequest, user=Depends(current_user)):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案不能为空")
    skill_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO custom_skills VALUES (?,?,?,?,?,?)",
            (skill_id, user["id"], body.question.strip()[:300], body.answer.strip()[:2000],
             1 if body.enabled else 0, now_iso()),
        )
    return {"id": skill_id, "question": body.question, "answer": body.answer, "enabled": body.enabled}


@app.get("/api/v1/skills")
def list_skills(user=Depends(current_user)):
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM custom_skills WHERE user_id=? ORDER BY created_at DESC", (user["id"],)).fetchall()
    return [dict(r) for r in rows]
