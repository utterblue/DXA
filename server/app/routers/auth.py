"""账号、令牌与手机验证码登录。"""
from __future__ import annotations

import json
import random
import re
import secrets
import time
import urllib.parse
import urllib.request
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import config, settings
from ..db import get_conn, now_iso
from ..deps import current_user, public_user, user_by_id
from ..schemas import (
    LoginRequest, PasswordUpdate, RefreshRequest, RegisterRequest,
    SmsLoginRequest, SmsSendRequest,
)
from ..security import (
    create_access_token, hash_password, new_refresh_token, verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def _insert_attempt(conn, phone: str, ip: str, kind: str, ok: bool) -> None:
    conn.execute(
        "INSERT INTO sms_attempts (id,phone,ip,kind,ok,created_at) VALUES (?,?,?,?,?,?)",
        (uuid.uuid4().hex, phone, ip, kind, 1 if ok else 0, int(time.time())),
    )
    cutoff = int(time.time()) - max(config.SMS_ATTEMPT_WINDOW, 3600) * 4
    conn.execute("DELETE FROM sms_attempts WHERE created_at < ?", (cutoff,))


def _record_attempt(phone: str, ip: str, kind: str, ok: bool) -> None:
    with get_conn() as conn:
        _insert_attempt(conn, phone, ip, kind, ok)


def _attempt_count(phone: str, ip: str, kind: str, window: int) -> tuple[int, int]:
    cutoff = int(time.time()) - window
    with get_conn() as conn:
        phone_n = conn.execute(
            "SELECT COUNT(*) FROM sms_attempts WHERE phone=? AND kind=? AND created_at>=?",
            (phone, kind, cutoff),
        ).fetchone()[0]
        ip_n = conn.execute(
            "SELECT COUNT(*) FROM sms_attempts WHERE ip=? AND kind=? AND created_at>=?",
            (ip, kind, cutoff),
        ).fetchone()[0] if ip else 0
    return phone_n, ip_n


def _issue_tokens(user_row) -> dict:
    refresh = new_refresh_token()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO refresh_tokens (token,user_id,expires_at,created_at) VALUES (?,?,?,?)",
            (refresh, user_row["id"], int(time.time()) + 30 * 86400, now_iso()),
        )
    return {
        "access_token": create_access_token(
            user_row["id"], int(user_row["token_version"] or 0)
        ),
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": config.ACCESS_TOKEN_TTL,
        "user": public_user(user_row),
    }


def _send_sms(phone: str, code: str) -> tuple[bool, str]:
    cfg = settings.get("sms")
    provider = str(cfg.get("provider") or "")
    api_key = str(cfg.get("api_key") or "")
    ttl = int(cfg.get("code_ttl") or 300)
    if provider and api_key:
        try:
            payload = json.dumps({
                "phone": phone, "code": code,
                "text": f"【DXA】您的验证码是 {code}，{max(1, ttl // 60)} 分钟内有效。",
            }).encode()
            req = urllib.request.Request(
                provider, data=payload,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                return 200 <= resp.status < 300, "provider"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:120]
    return bool(cfg.get("dev_mode")), "dev"


@router.post("/register")
def register(body: RegisterRequest):
    username = body.username.strip()
    if len(username) < 3 or len(body.password) < 6:
        raise HTTPException(400, "账号至少 3 字符，密码至少 6 位")
    if body.confirm_password is not None and body.confirm_password != body.password:
        raise HTTPException(400, "两次输入的密码不一致")
    phone = (body.phone or "").strip() or None
    if phone and not PHONE_RE.match(phone):
        raise HTTPException(400, "手机号格式不正确")
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "账号已存在")
        others = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        # 管理员名（DXA_ADMIN_USER，默认 admin）只允许在初始化时由部署者自己注册。
        if username.lower() == config.ADMIN_USERNAME.strip().lower() and others:
            raise HTTPException(403, "该用户名为系统保留，请更换账号名")
        if phone and conn.execute("SELECT 1 FROM users WHERE phone=?", (phone,)).fetchone():
            raise HTTPException(409, "该手机号已注册")
        user_id = uuid.uuid4().hex
        is_admin = 1 if username.lower() == config.ADMIN_USERNAME.strip().lower() and others == 0 else 0
        conn.execute(
            "INSERT INTO users (id,username,password_hash,phone,city,common_places,language,voice,"
            "topmost,child_mode,wake_word,hotkey,dnd_start,dnd_end,voiceprints,"
            "token_version,is_admin,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,0,'小爱同学','Alt+V','','','[]',?,?,?)",
            (user_id, username, hash_password(body.password), phone, config.DEFAULT_CITY,
             "[]", "zh-CN", "标准女声", 1, 0, is_admin, now_iso()),
        )
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _issue_tokens(row)


@router.post("/login")
def login(body: LoginRequest):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username=? OR phone=?", (body.username.strip(), body.username.strip())
        ).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "账号或密码错误")
    return _issue_tokens(row)


@router.post("/sms/send")
def sms_send(body: SmsSendRequest, request: Request):
    phone = body.phone.strip()
    if not PHONE_RE.match(phone):
        raise HTTPException(400, "手机号格式不正确")
    ip = _client_ip(request)
    phone_n, ip_n = _attempt_count(phone, ip, "send", 3600)
    if phone_n >= config.SMS_SEND_PER_HOUR or ip_n >= config.SMS_SEND_PER_HOUR * 3:
        raise HTTPException(429, "验证码发送过于频繁，请稍后再试")
    _record_attempt(phone, ip, "send", False)
    purpose = body.purpose or "login"
    code = f"{random.randint(0, 999999):06d}"
    with get_conn() as conn:
        recent = conn.execute(
            "SELECT created_at FROM sms_codes WHERE phone=? AND purpose=? ORDER BY created_at DESC LIMIT 1",
            (phone, purpose),
        ).fetchone()
        if recent:
            from datetime import datetime
            try:
                last = datetime.fromisoformat(recent["created_at"])
                if (datetime.now(last.tzinfo) - last).total_seconds() < 55:
                    raise HTTPException(429, "验证码发送过于频繁，请稍后再试")
            except ValueError:
                pass
        conn.execute(
            "INSERT INTO sms_codes (phone,purpose,code,expires_at,used,created_at) VALUES (?,?,?,?,0,?)",
            (phone, purpose, code, int(time.time()) + int(settings.get("sms").get("code_ttl") or 300), now_iso()),
        )
    sent, source = _send_sms(phone, code)
    if not sent:
        raise HTTPException(503, f"短信发送失败：{source}")
    ttl = int(settings.get("sms").get("code_ttl") or 300)
    result = {"sent": True, "source": source, "expires_in": ttl}
    if source == "dev":
        # 开发模式便于本地联调；接入真实网关后不再返回验证码
        result["dev_code"] = code
    return result


@router.post("/sms/login")
def sms_login(body: SmsLoginRequest, request: Request):
    phone = body.phone.strip()
    if not PHONE_RE.match(phone):
        raise HTTPException(400, "手机号格式不正确")
    ip = _client_ip(request)
    phone_n, ip_n = _attempt_count(phone, ip, "login", config.SMS_ATTEMPT_WINDOW)
    if phone_n >= config.SMS_MAX_ATTEMPTS or ip_n >= config.SMS_MAX_ATTEMPTS * 5:
        raise HTTPException(429, "验证码错误次数过多，请稍后再试")

    # 在 with 块内只写库、不抛异常：get_conn 仅在正常退出时 commit。
    outcome = ""
    row = None
    with get_conn() as conn:
        record = conn.execute(
            "SELECT * FROM sms_codes WHERE phone=? AND purpose='login' AND used=0 "
            "ORDER BY created_at DESC LIMIT 1", (phone,),
        ).fetchone()
        if not record:
            outcome = "missing"
        elif record["expires_at"] < int(time.time()):
            outcome = "expired"
        elif record["code"] != body.code.strip():
            attempts = phone_n + 1
            if attempts >= config.SMS_MAX_ATTEMPTS:
                # 错误次数达到阈值：作废该手机号所有未使用验证码。
                conn.execute(
                    "UPDATE sms_codes SET used=1 WHERE phone=? AND purpose='login'", (phone,)
                )
            _insert_attempt(conn, phone, ip, "login", False)
            outcome = "wrong_locked" if attempts >= config.SMS_MAX_ATTEMPTS else "wrong"
        else:
            conn.execute("UPDATE sms_codes SET used=1 WHERE phone=? AND purpose='login'", (phone,))
            row = conn.execute("SELECT * FROM users WHERE phone=?", (phone,)).fetchone()
            if not row and config.SMS_ALLOW_UNKNOWN:
                user_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO users (id,username,password_hash,phone,city,common_places,language,voice,"
                    "topmost,child_mode,wake_word,hotkey,dnd_start,dnd_end,voiceprints,"
                    "token_version,is_admin,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,0,'小爱同学','Alt+V','','','[]',0,0,?)",
                    (user_id, phone, hash_password(secrets.token_urlsafe(24)), phone,
                     config.DEFAULT_CITY, "[]", "zh-CN", "标准女声", 1, now_iso()),
                )
                row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if row:
                _insert_attempt(conn, phone, ip, "login", True)
            else:
                _insert_attempt(conn, phone, ip, "login", False)

    if outcome == "missing":
        raise HTTPException(400, "请先获取验证码")
    if outcome == "expired":
        raise HTTPException(400, "验证码已过期，请重新获取")
    if outcome == "wrong":
        raise HTTPException(400, "验证码不正确")
    if outcome == "wrong_locked":
        raise HTTPException(429, "验证码错误次数过多，该验证码已作废")
    if not row:
        raise HTTPException(403, "该手机号尚未注册，请先用账号密码注册并绑定手机号")
    return _issue_tokens(row)


@router.post("/refresh")
def refresh(body: RefreshRequest):
    now = int(time.time())
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM refresh_tokens WHERE token=?", (body.refresh_token,)).fetchone()
        if not row or row["expires_at"] < now:
            raise HTTPException(401, "刷新令牌无效或已过期")
        user = conn.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
        conn.execute("DELETE FROM refresh_tokens WHERE token=?", (body.refresh_token,))
    if not user:
        raise HTTPException(401, "用户不存在")
    return _issue_tokens(user)


@router.post("/logout")
def logout(body: RefreshRequest, user=Depends(current_user)):
    """退出登录即提升令牌版本，旧 access token 立刻失效，不必等 TTL。"""
    with get_conn() as conn:
        conn.execute("DELETE FROM refresh_tokens WHERE token=?", (body.refresh_token,))
        conn.execute(
            "UPDATE users SET token_version=token_version+1 WHERE id=?", (user["id"],)
        )
    return {"ok": True}


@router.put("/password")
def change_password(body: PasswordUpdate, user=Depends(current_user)):
    if body.confirm_password is not None and body.confirm_password != body.new_password:
        raise HTTPException(400, "两次输入的新密码不一致")
    if len(body.new_password) < 6:
        raise HTTPException(400, "新密码至少 6 位")
    if not verify_password(body.old_password, user["password_hash"]):
        raise HTTPException(400, "原密码不正确")
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?, token_version=token_version+1 WHERE id=?",
            (hash_password(body.new_password), user["id"]),
        )
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user["id"],))
    return {"ok": True}


@router.get("/whoami")
def whoami(user=Depends(current_user)):
    row = user_by_id(user["id"])
    return public_user(row)
