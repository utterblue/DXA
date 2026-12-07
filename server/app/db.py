"""SQLite 持久化层。

包含账号、会话、指令日志、设备授权与状态、自定义技能、提醒、备忘、
场景、媒体状态、告警与短信验证码。所有建表语句幂等，并带轻量列迁移，
升级版本时不会破坏已有数据。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Dict, Iterable

from .config import ADMIN_USERNAME, DATABASE_PATH


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    phone TEXT,
    city TEXT NOT NULL DEFAULT '北京',
    common_places TEXT NOT NULL DEFAULT '[]',
    language TEXT NOT NULL DEFAULT 'zh-CN',
    voice TEXT NOT NULL DEFAULT '标准女声',
    topmost INTEGER NOT NULL DEFAULT 1,
    child_mode INTEGER NOT NULL DEFAULT 0,
    wake_word TEXT NOT NULL DEFAULT '小爱同学',
    hotkey TEXT NOT NULL DEFAULT 'Alt+V',
    dnd_start TEXT NOT NULL DEFAULT '',
    dnd_end TEXT NOT NULL DEFAULT '',
    voiceprints TEXT NOT NULL DEFAULT '[]',
    token_version INTEGER NOT NULL DEFAULT 0,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sms_codes (
    phone TEXT NOT NULL,
    purpose TEXT NOT NULL,
    code TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sms_phone ON sms_codes(phone, purpose);

-- 短信发送与验证尝试：按手机号/IP 限流，错误次数达到阈值即作废验证码
CREATE TABLE IF NOT EXISTS sms_attempts (
    id TEXT PRIMARY KEY,
    phone TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sms_attempts_phone ON sms_attempts(phone, kind, created_at);
CREATE INDEX IF NOT EXISTS idx_sms_attempts_ip ON sms_attempts(ip, kind, created_at);

-- 扫码授权会话落库，替代进程内字典，多副本部署也能共享
CREATE TABLE IF NOT EXISTS device_auth_sessions (
    code TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- 用户与设备的显式归属关系：演示设备自动分配，HA 设备由管理员分配
CREATE TABLE IF NOT EXISTS user_device_acl (
    user_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'demo',
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, device_id)
);

-- 权限变更审计
CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_at DESC);

CREATE TABLE IF NOT EXISTS command_logs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    recognized_text TEXT NOT NULL,
    intent TEXT NOT NULL,
    answer TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL DEFAULT '',
    speaker TEXT NOT NULL DEFAULT '',
    feedback TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_logs_user_time ON command_logs(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS device_auth (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    name TEXT NOT NULL,
    room TEXT NOT NULL,
    token_cipher TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_device_auth ON device_auth(user_id, device_id);

CREATE TABLE IF NOT EXISTS device_states (
    user_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, device_id)
);

CREATE TABLE IF NOT EXISTS custom_skills (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_skills_user ON custom_skills(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'reminder',
    text TEXT NOT NULL,
    due_at TEXT NOT NULL,
    repeat_rule TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    fired_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_reminders_user ON reminders(user_id, due_at);

CREATE TABLE IF NOT EXISTS memos (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    due_at TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memos_user ON memos(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS scenes (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    actions TEXT NOT NULL DEFAULT '[]',
    builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scenes_user ON scenes(user_id, created_at);

CREATE TABLE IF NOT EXISTS media_state (
    user_id TEXT PRIMARY KEY,
    track TEXT NOT NULL DEFAULT '',
    playlist TEXT NOT NULL DEFAULT '[]',
    playing INTEGER NOT NULL DEFAULT 0,
    volume INTEGER NOT NULL DEFAULT 60,
    position INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'info',
    source TEXT NOT NULL DEFAULT 'system',
    message TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(created_at DESC);

-- 运行时配置：管理员在 Web 控制台修改，敏感字段加密落库
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    payload TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

-- Home Assistant 实体缓存（实体列表拉取后落库，避免每次请求 HA）
CREATE TABLE IF NOT EXISTS ha_entities (
    entity_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# 已有库升级时补齐的列：表 -> {列名: 列定义}
MIGRATIONS: Dict[str, Dict[str, str]] = {
    "users": {
        "phone": "TEXT",
        "child_mode": "INTEGER NOT NULL DEFAULT 0",
        "wake_word": "TEXT NOT NULL DEFAULT '小爱同学'",
        "hotkey": "TEXT NOT NULL DEFAULT 'Alt+V'",
        "dnd_start": "TEXT NOT NULL DEFAULT ''",
        "dnd_end": "TEXT NOT NULL DEFAULT ''",
        "voiceprints": "TEXT NOT NULL DEFAULT '[]'",
        "city_code": "TEXT NOT NULL DEFAULT ''",
        "token_version": "INTEGER NOT NULL DEFAULT 0",
        "is_admin": "INTEGER NOT NULL DEFAULT 0",
    },
    "command_logs": {
        "conversation_id": "TEXT NOT NULL DEFAULT ''",
        "speaker": "TEXT NOT NULL DEFAULT ''",
        "feedback": "TEXT NOT NULL DEFAULT ''",
    },
    "refresh_tokens": {
        "created_at": "TEXT NOT NULL DEFAULT ''",
    },
    "custom_skills": {
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    },
}


def _columns(conn: sqlite3.Connection, table: str) -> Iterable[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in MIGRATIONS.items():
        existing = set(_columns(conn, table))
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _backfill_city_codes(conn) -> None:
    """老账号只有城市名称：补一个行政区编码，天气等工具才能拿到确定坐标。"""
    from . import regions

    rows = conn.execute(
        "SELECT id,city FROM users WHERE (city_code IS NULL OR city_code='') AND city<>''"
    ).fetchall()
    for row in rows:
        loc = regions.best_match(row["city"])
        if loc and loc.get("code"):
            conn.execute("UPDATE users SET city_code=? WHERE id=?", (loc["code"][:12], row["id"]))


def _backfill_admin_roles(conn) -> None:
    """把历史“用户名/最早注册”推断出的管理员固化为显式角色字段。"""
    row = conn.execute("SELECT id FROM users ORDER BY created_at ASC LIMIT 1").fetchone()
    earliest = row["id"] if row else ""
    conn.execute(
        "UPDATE users SET is_admin=1 WHERE lower(username)=lower(?)", (ADMIN_USERNAME,)
    )
    if earliest:
        conn.execute(
            "UPDATE users SET is_admin=1 WHERE id=? AND NOT EXISTS "
            "(SELECT 1 FROM users WHERE is_admin=1)", (earliest,)
        )


def _seed_device_acl(conn) -> None:
    """升级兼容：老版本所有用户都能看到演示设备，迁移后保留这份可见性；
    Home Assistant 实体不再自动授权，必须由管理员显式分配。"""
    from .devices import DEVICE_CATALOG  # 延迟导入避免循环依赖

    for row in conn.execute("SELECT id FROM users").fetchall():
        for device in DEVICE_CATALOG.values():
            conn.execute(
                "INSERT OR IGNORE INTO user_device_acl (user_id,device_id,source,created_at) "
                "VALUES (?,?,'demo',?)", (row["id"], device["id"], now_iso())
            )


def _backfill_ha_device_acl(conn) -> None:
    """一次性把已同步的 HA 实体补授给现有账号。

    1.6.0 起 HA 实体改为“必须显式分配”，但控制台没有分配入口，升级后会出现
    “同步实体成功、设备管理里一个 HA 设备都没有”。这里按 1.5.x 的行为补齐，
    管理员之后仍可通过接口逐个收回；用 app_settings 标记保证只补一次。
    """
    marker = conn.execute(
        "SELECT 1 FROM app_settings WHERE key='__migration_ha_acl'"
    ).fetchone()
    if marker:
        return
    entities = [row["entity_id"] for row in conn.execute(
        "SELECT entity_id FROM ha_entities").fetchall()]
    users = [row["id"] for row in conn.execute("SELECT id FROM users").fetchall()]
    granted = 0
    stamp = now_iso()
    for entity_id in entities:
        for user_id in users:
            cur = conn.execute(
                "INSERT OR IGNORE INTO user_device_acl (user_id,device_id,source,created_at) "
                "VALUES (?,?,'ha',?)", (user_id, "ha:" + entity_id, stamp)
            )
            granted += cur.rowcount
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key,payload,updated_at) VALUES (?,?,?)",
        ("__migration_ha_acl", json.dumps({"granted": granted}), now_iso()),
    )


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        _backfill_city_codes(conn)
        _backfill_admin_roles(conn)
        _seed_device_acl(conn)
        _backfill_ha_device_acl(conn)
        # 依赖迁移后列的索引在此创建，避免旧库升级时报错。
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone ON users(phone) WHERE phone IS NOT NULL"
        )


def reset_db_for_tests() -> None:  # pragma: no cover - 仅测试辅助
    if DATABASE_PATH.exists():
        DATABASE_PATH.unlink()
    init_db()
