"""运行时配置：管理员在 Web 控制台修改，覆盖环境变量；敏感字段加密落库。

优先级：数据库配置 > 环境变量。数据库无该分组时完全使用环境变量，
这样老部署不改一行也不用迁移。
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import config
from .db import get_conn, now_iso
from .security import CredentialError, decrypt_credential, encrypt_credential

ENC_PREFIX = "enc:"
CLEAR_TOKEN = "__CLEAR__"
CACHE_TTL = 2.0

# 分组定义：fields 为可写字段，secret 字段落库前加密、读取时不回显
GROUP_SPECS: dict[str, dict[str, Any]] = {
    "llm": {
        "label": "大模型",
        "fields": {
            "base_url": {"label": "接口地址", "placeholder": "https://api.openai.com/v1"},
            "api_key": {"label": "API Key", "secret": True},
            "model": {"label": "模型", "placeholder": "gpt-4o-mini"},
            "timeout": {"label": "超时（秒）", "type": "int"},
            "retries": {"label": "失败重试次数", "type": "int"},
        },
    },
    "asr": {
        "label": "语音识别",
        "fields": {
            "base_url": {"label": "接口地址", "placeholder": "https://api.openai.com/v1"},
            "api_key": {"label": "API Key", "secret": True},
            "model": {"label": "模型", "placeholder": "whisper-1"},
        },
    },
    "tts": {
        "label": "语音合成",
        "fields": {
            "base_url": {"label": "接口地址", "placeholder": "https://api.siliconflow.cn/v1"},
            "api_key": {"label": "API Key", "secret": True},
            "model": {"label": "模型", "placeholder": "FunAudioLLM/CosyVoice2-0.5B"},
            "voice": {"label": "音色", "placeholder": "FunAudioLLM/CosyVoice2-0.5B:alex 或 zh-CN-XiaoxiaoNeural"},
        },
    },
    "sms": {
        "label": "短信验证码",
        "fields": {
            "provider": {"label": "网关地址", "placeholder": "https://sms.example.com/send"},
            "api_key": {"label": "API Key", "secret": True},
            "dev_mode": {"label": "开发模式（验证码随接口返回）", "type": "bool"},
            "code_ttl": {"label": "有效期（秒）", "type": "int"},
        },
    },
    "traffic": {
        "label": "路况数据",
        "fields": {
            "api": {"label": "接口地址", "placeholder": "https://restapi.amap.com/v3/traffic/status/road"},
            "api_key": {"label": "Key", "secret": True},
        },
    },
    "ha": {
        "label": "Home Assistant",
        "fields": {
            "base_url": {"label": "地址", "placeholder": "http://192.168.1.10:8123"},
            "token": {"label": "长期访问令牌", "secret": True},
            "enabled": {"label": "启用接入", "type": "bool"},
        },
    },
    "devices": {
        "label": "设备",
        "fields": {
            "demo_enabled": {"label": "显示内置演示设备", "type": "bool"},
        },
    },
}

SECRET_FIELDS = {
    group: {name for name, spec in spec["fields"].items() if spec.get("secret")}
    for group, spec in GROUP_SPECS.items()
}

_cache: dict[str, tuple[float, dict]] = {}


def _env_defaults(group: str) -> dict:
    if group == "llm":
        return {
            "base_url": config.LLM_API_BASE,
            "api_key": config.LLM_API_KEY,
            "model": config.LLM_MODEL,
            "timeout": config.LLM_TIMEOUT,
            "retries": config.LLM_RETRIES,
        }
    if group == "asr":
        return {
            "base_url": config.ASR_API_BASE,
            "api_key": config.ASR_API_KEY,
            "model": config.ASR_MODEL,
        }
    if group == "tts":
        return {
            "base_url": config.TTS_API_BASE,
            "api_key": config.TTS_API_KEY,
            "model": config.TTS_MODEL,
            "voice": config.TTS_VOICE,
        }
    if group == "sms":
        return {
            "provider": config.SMS_PROVIDER,
            "api_key": config.SMS_API_KEY,
            "dev_mode": config.SMS_DEV_MODE,
            "code_ttl": config.SMS_CODE_TTL,
        }
    if group == "traffic":
        return {"api": config.TRAFFIC_API, "api_key": config.TRAFFIC_API_KEY}
    if group == "ha":
        return {"base_url": "", "token": "", "enabled": False}
    if group == "devices":
        return {"demo_enabled": True}
    return {}


def _coerce(group: str, field: str, value: Any) -> Any:
    spec = GROUP_SPECS[group]["fields"].get(field, {})
    if spec.get("type") == "int":
        try:
            return int(value)
        except (TypeError, ValueError):
            return _env_defaults(group).get(field, 0)
    if spec.get("type") == "bool":
        if isinstance(value, str):
            return value.lower() in {"1", "true", "yes", "on"}
        return bool(value)
    return "" if value is None else str(value)


def _load_raw(group: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT payload FROM app_settings WHERE key=?", (group,)).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        return None
    for name in SECRET_FIELDS[group]:
        value = data.get(name, "")
        if isinstance(value, str) and value.startswith(ENC_PREFIX):
            # 解密失败必须显式报错：静默清空会让配置“看起来没填”，掩盖密钥轮换事故。
            try:
                data[name] = decrypt_credential(value[len(ENC_PREFIX):])
            except CredentialError as exc:
                raise CredentialError(f"{group}.{name} 凭证解密失败：{exc}") from exc
    return data


def get(group: str) -> dict:
    """返回生效配置（DB 覆盖 env）。带 2 秒缓存，避免每次请求都读库。"""
    if group not in GROUP_SPECS:
        return {}
    hit = _cache.get(group)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    merged = dict(_env_defaults(group))
    stored = _load_raw(group)
    if stored:
        for name in GROUP_SPECS[group]["fields"]:
            if name in stored:
                merged[name] = _coerce(group, name, stored[name])
    _cache[group] = (time.time(), merged)
    return merged


def save(group: str, patch: dict) -> dict:
    """按字段更新；secret 传空串表示保持不变，传 __CLEAR__ 表示清空。"""
    current = _load_raw(group) or {}
    base = dict(_env_defaults(group))
    base.update({k: v for k, v in current.items() if k in GROUP_SPECS[group]["fields"]})
    for name, spec in GROUP_SPECS[group]["fields"].items():
        if name not in patch:
            continue
        value = patch[name]
        if spec.get("secret"):
            if value == CLEAR_TOKEN:
                base[name] = ""
            elif value not in (None, ""):
                base[name] = str(value)
        else:
            base[name] = _coerce(group, name, value)
    stored = {}
    for name, spec in GROUP_SPECS[group]["fields"].items():
        value = base.get(name, "")
        if spec.get("secret") and value:
            stored[name] = ENC_PREFIX + encrypt_credential(str(value))
        else:
            stored[name] = value
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key,payload,updated_at) VALUES (?,?,?)",
            (group, json.dumps(stored, ensure_ascii=False), now_iso()),
        )
    _cache.pop(group, None)
    return get(group)


def public(group: str) -> dict:
    """脱敏视图：密钥只回显“是否已配置”，绝不返回明文。"""
    data = get(group)
    out: dict[str, Any] = {}
    for name, spec in GROUP_SPECS[group]["fields"].items():
        if spec.get("secret"):
            out[name] = ""
            out["has_" + name] = bool(data.get(name))
        else:
            out[name] = data.get(name)
    return out


def all_public() -> dict:
    return {
        group: {
            "label": spec["label"],
            "fields": {name: {**{k: v for k, v in s.items()}, "secret": bool(s.get("secret"))}
                       for name, s in spec["fields"].items()},
            "values": public(group),
        }
        for group, spec in GROUP_SPECS.items()
    }


def reset_cache() -> None:
    _cache.clear()
