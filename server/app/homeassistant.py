"""Home Assistant 接入：拉取实体、映射为可控设备、下发控制指令。

只依赖 HA 的 REST API（/api/states、/api/services），不引入额外依赖。
未配置或不可达时，调用方自动回落到内置演示设备。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from . import settings
from .db import get_conn, now_iso

# 可控域 -> (设备类型, 中文名)
DOMAINS: dict[str, tuple[str, str]] = {
    "light": ("light", "灯"),
    "switch": ("switch", "开关"),
    "fan": ("fan", "风扇"),
    "climate": ("ac", "空调"),
    "cover": ("curtain", "窗帘"),
    "media_player": ("tv", "影音"),
    "humidifier": ("humidifier", "加湿器"),
    "vacuum": ("robot", "扫地机"),
    "water_heater": ("water_heater", "热水器"),
}

TYPE_LABELS = {v[0]: v[1] for v in DOMAINS.values()}
TYPE_KEYWORDS = {
    "灯": "light", "台灯": "light", "吸顶灯": "light", "灯带": "light",
    "插座": "switch", "开关": "switch",
    "风扇": "fan", "空调": "ac", "窗帘": "curtain", "电视": "tv", "投影": "tv",
    "音箱": "tv", "加湿器": "humidifier", "扫地": "robot", "扫地机": "robot",
    "热水器": "water_heater",
}

ROOM_WORDS = ["客厅", "卧室", "主卧", "次卧", "儿童房", "书房", "厨房", "餐厅",
              "卫生间", "浴室", "阳台", "玄关", "走廊", "车库", "地下室"]

ON_STATES = {"on", "open", "opening", "playing", "heat", "cool", "auto", "dry",
             "fan_only", "heat_cool", "cleaning", "returning"}
OFF_STATES = {"off", "closed", "closing", "idle", "paused", "standby", "docked"}

HVAC_LABELS = {"cool": "制冷", "heat": "制热", "dry": "除湿",
               "fan_only": "送风", "auto": "自动", "heat_cool": "自动", "off": "关闭"}
HVAC_CODES = {"制冷": "cool", "制热": "heat", "除湿": "dry",
              "送风": "fan_only", "自动": "auto"}

CAP_ONOFF = "on_off"
CAP_BRIGHTNESS = "brightness"
CAP_TEMPERATURE = "temperature"
CAP_MODE = "mode"
CAP_VOLUME = "volume"

_cache: tuple[float, list[dict]] | None = None
CACHE_TTL = 5.0


class HAError(RuntimeError):
    pass


def is_enabled() -> bool:
    cfg = settings.get("ha")
    return bool(cfg.get("enabled") and cfg.get("base_url") and cfg.get("token"))


def _cfg() -> tuple[str, str]:
    cfg = settings.get("ha")
    base = str(cfg.get("base_url") or "").rstrip("/")
    token = str(cfg.get("token") or "")
    if not (base and token):
        raise HAError("未配置 Home Assistant 地址或长期访问令牌")
    return base, token


def _call(path: str, method: str = "GET", body: dict | None = None, timeout: float = 8.0) -> Any:
    base, token = _cfg()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw or b"null")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:160]
        if exc.code in (401, 403):
            raise HAError("令牌无效或无权限（HTTP %d）" % exc.code) from exc
        raise HAError("Home Assistant 返回 %d：%s" % (exc.code, detail)) from exc
    except urllib.error.URLError as exc:
        raise HAError(f"无法连接 Home Assistant：{exc.reason}") from exc
    except TimeoutError as exc:
        raise HAError("连接 Home Assistant 超时") from exc


def test_connection() -> dict:
    data = _call("/api/", timeout=5)
    return {"ok": True, "message": (data or {}).get("message", "API running.")}


def fetch_states() -> list[dict]:
    data = _call("/api/states", timeout=12)
    if not isinstance(data, list):
        raise HAError("Home Assistant 返回格式异常")
    return data


def _room_of(name: str) -> str:
    for word in ROOM_WORDS:
        if word in name:
            return word
    return ""


def _brightness_pct(attrs: dict) -> Optional[int]:
    if "brightness_pct" in attrs and attrs["brightness_pct"] is not None:
        return int(round(float(attrs["brightness_pct"])))
    raw = attrs.get("brightness")
    if raw is None:
        return None
    return max(0, min(100, int(round(float(raw) * 100 / 255))))


def entity_to_device(state: dict) -> Optional[dict]:
    entity_id = str(state.get("entity_id") or "")
    domain = entity_id.split(".")[0] if "." in entity_id else ""
    if domain not in DOMAINS:
        return None
    attrs = state.get("attributes") or {}
    raw_state = str(state.get("state") or "").lower()
    name = str(attrs.get("friendly_name") or entity_id.split(".", 1)[1])
    dev_type = DOMAINS[domain][0]

    caps = [CAP_ONOFF]
    dev_state: dict[str, Any] = {"on": raw_state in ON_STATES}
    modes: list[str] = []

    if domain == "light":
        pct = _brightness_pct(attrs)
        if pct is not None:
            caps.append(CAP_BRIGHTNESS)
            dev_state["brightness"] = pct
        if dev_state["on"] and "brightness" not in dev_state:
            dev_state["brightness"] = 100
    elif domain == "climate":
        caps.extend([CAP_TEMPERATURE, CAP_MODE])
        target = attrs.get("temperature")
        if target is not None:
            try:
                dev_state["temperature"] = int(round(float(target)))
            except (TypeError, ValueError):
                pass
        current = attrs.get("current_temperature")
        if current is not None:
            try:
                dev_state["current_temperature"] = round(float(current), 1)
            except (TypeError, ValueError):
                pass
        label = HVAC_LABELS.get(str(attrs.get("hvac_mode") or raw_state), "")
        if label and label != "关闭":
            dev_state["mode"] = label
        modes = [v for k, v in HVAC_LABELS.items() if v not in ("关闭", "自动")]
    elif domain == "media_player":
        level = attrs.get("volume_level")
        if level is not None:
            try:
                caps.append(CAP_VOLUME)
                dev_state["volume"] = max(0, min(100, int(round(float(level) * 100))))
            except (TypeError, ValueError):
                pass
    elif domain in ("cover", "vacuum"):
        dev_state["on"] = raw_state in ("open", "opening", "cleaning", "on")

    if raw_state == "unavailable":
        dev_state["online"] = False

    return {
        "id": "ha:" + entity_id,
        "entity_id": entity_id,
        "name": name,
        "room": _room_of(name),
        "type": dev_type,
        "type_label": TYPE_LABELS.get(dev_type, "设备"),
        "capabilities": caps,
        "modes": modes,
        "state": dev_state,
        "source": "ha",
        "online": raw_state != "unavailable",
        "authorized": True,
    }


def sync_entities() -> dict:
    """拉取 HA 实体并落库；返回可控制设备数量与域分布。"""
    states = fetch_states()
    devices = [d for d in (entity_to_device(s) for s in states) if d]
    stamp = now_iso()
    with get_conn() as conn:
        conn.execute("DELETE FROM ha_entities")
        conn.executemany(
            "INSERT OR REPLACE INTO ha_entities (entity_id,payload,updated_at) VALUES (?,?,?)",
            [(d["entity_id"], json.dumps(d, ensure_ascii=False), stamp) for d in devices],
        )
    global _cache
    _cache = None
    domains: dict[str, int] = {}
    for d in devices:
        domains[d["type"]] = domains.get(d["type"], 0) + 1
    return {"count": len(devices), "total_entities": len(states),
            "domains": domains, "updated_at": stamp}


def sync_scene_entities() -> dict:
    """同步 HA 的 scene 域为可语音触发的场景（附加功能，不影响设备列表）。"""
    states = fetch_states()
    scenes = [s for s in states if str(s.get("entity_id", "")).startswith("scene.")]
    global _cache
    _cache = None
    return {"count": len(scenes)}


def load_devices() -> list[dict]:
    """读取已同步的 HA 设备（带 5 秒内存缓存）。"""
    global _cache
    if _cache and time.time() - _cache[0] < CACHE_TTL:
        return _cache[1]
    with get_conn() as conn:
        rows = conn.execute("SELECT payload FROM ha_entities ORDER BY entity_id").fetchall()
    devices = []
    for row in rows:
        try:
            devices.append(json.loads(row["payload"]))
        except json.JSONDecodeError:
            continue
    _cache = (time.time(), devices)
    return devices


def _apply_state(device: dict, state: dict) -> dict:
    """把实时 HA 状态刷新进设备 dict。"""
    fresh = entity_to_device(state)
    if not fresh:
        return device
    device = dict(device)
    device["state"] = fresh["state"]
    device["online"] = fresh["online"]
    device["capabilities"] = fresh["capabilities"]
    return device


def get_state(entity_id: str) -> Optional[dict]:
    try:
        state = _call("/api/states/" + urllib.parse.quote(entity_id), timeout=6)
    except HAError:
        return None
    return state if isinstance(state, dict) else None


def match_device(text: str) -> Optional[str]:
    """按名称匹配 HA 设备：全名 > 房间+类型 > 唯一类型。"""
    devices = load_devices()
    if not devices or not is_enabled():
        return None
    best: tuple[int, str] | None = None
    for d in devices:
        name = d.get("name") or ""
        score = 0
        if name and name in text:
            score = 100 + len(name)
        else:
            type_hit = any(kw in text and t == d["type"] for kw, t in TYPE_KEYWORDS.items())
            room_hit = bool(d.get("room")) and d["room"] in text
            if type_hit and room_hit:
                score = 60
            elif type_hit:
                same = [x for x in devices if x["type"] == d["type"]]
                score = 30 if len(same) == 1 else 0
        if score and (not best or score > best[0]):
            best = (score, d["id"])
    return best[1] if best else None


def control(device_id: str, action: str, value: Any = None) -> dict:
    try:
        return _control(device_id, action, value)
    except HAError as exc:
        # HA 掉线时不抛 500，给出可读原因，客户端照常提示失败
        return {"ok": False, "message": str(exc)}


def _control(device_id: str, action: str, value: Any = None) -> dict:
    entity_id = device_id[3:] if device_id.startswith("ha:") else device_id
    devices = load_devices()
    device = next((d for d in devices if d["entity_id"] == entity_id), None)
    if not device:
        return {"ok": False, "message": "未找到该 Home Assistant 设备"}
    if not device.get("online", True):
        return {"ok": False, "message": f"{device['name']}在 Home Assistant 中不可用"}
    domain = entity_id.split(".")[0]
    caps = device.get("capabilities", [])
    name = device["name"]

    if action in ("on", "open", "打开", "开启", "启动", "开"):
        if CAP_ONOFF not in caps:
            return {"ok": False, "message": f"{name}不支持开关操作"}
        if domain == "cover":
            _call("/api/services/cover/open_cover", "POST", {"entity_id": entity_id})
        else:
            _call(f"/api/services/{domain}/turn_on", "POST", {"entity_id": entity_id})
    elif action in ("off", "close", "关闭", "关", "停止", "关掉"):
        if domain == "cover":
            _call("/api/services/cover/close_cover", "POST", {"entity_id": entity_id})
        else:
            _call(f"/api/services/{domain}/turn_off", "POST", {"entity_id": entity_id})
    elif action == "toggle":
        _call(f"/api/services/{domain}/toggle", "POST", {"entity_id": entity_id})
    elif action in ("set", "调", "调到", "调成", "调高", "调低", "设为", "设置"):
        if isinstance(value, str) and value in HVAC_CODES and CAP_MODE in caps:
            _call("/api/services/climate/set_hvac_mode", "POST",
                  {"entity_id": entity_id, "hvac_mode": HVAC_CODES[value]})
        elif isinstance(value, int) and CAP_TEMPERATURE in caps:
            if not 5 <= value <= 35:
                return {"ok": False, "message": "温度建议设置在 5~35 度之间"}
            _call("/api/services/climate/set_temperature", "POST",
                  {"entity_id": entity_id, "temperature": value})
        elif isinstance(value, int) and CAP_BRIGHTNESS in caps:
            if not 1 <= value <= 100:
                return {"ok": False, "message": "亮度范围为 1~100"}
            _call("/api/services/light/turn_on", "POST",
                  {"entity_id": entity_id, "brightness_pct": value})
        elif isinstance(value, int) and CAP_VOLUME in caps:
            if not 0 <= value <= 100:
                return {"ok": False, "message": "音量范围为 0~100"}
            _call("/api/services/media_player/volume_set", "POST",
                  {"entity_id": entity_id, "volume_level": round(value / 100, 2)})
        else:
            return {"ok": False, "message": f"{name}不支持该参数调节"}
    else:
        return {"ok": False, "message": f"暂不支持动作：{action}"}

    state = get_state(entity_id)
    if state:
        override_state(entity_id, state)
        device = _apply_state(device, state)
    return {"ok": True, "device_id": device_id, "name": name,
            "state": device["state"], "message": f"已执行：{name}", "source": "ha"}


def override_state(entity_id: str, state: dict) -> None:
    """把实时状态写回缓存库，避免下次读列表仍是旧值。"""
    fresh = entity_to_device(state)
    if not fresh:
        return
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ha_entities (entity_id,payload,updated_at) VALUES (?,?,?)",
            (entity_id, json.dumps(fresh, ensure_ascii=False), now_iso()),
        )
    global _cache
    _cache = None
