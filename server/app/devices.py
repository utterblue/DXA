"""设备目录、按用户持久化的设备状态、控制逻辑与内置场景。"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from . import homeassistant, settings
from .db import get_conn, now_iso

CAP_ONOFF = "on_off"
CAP_BRIGHTNESS = "brightness"
CAP_TEMPERATURE = "temperature"
CAP_MODE = "mode"
CAP_VOLUME = "volume"

DEVICE_CATALOG: dict[str, dict[str, Any]] = {
    "light-living": {
        "id": "light-living", "name": "客厅主灯", "room": "客厅", "type": "light",
        "capabilities": [CAP_ONOFF, CAP_BRIGHTNESS],
        "state": {"on": True, "brightness": 78},
    },
    "light-bedroom": {
        "id": "light-bedroom", "name": "卧室台灯", "room": "卧室", "type": "light",
        "capabilities": [CAP_ONOFF, CAP_BRIGHTNESS],
        "state": {"on": False, "brightness": 40},
    },
    "ac-living": {
        "id": "ac-living", "name": "客厅空调", "room": "客厅", "type": "ac",
        "capabilities": [CAP_ONOFF, CAP_TEMPERATURE, CAP_MODE],
        "state": {"on": True, "temperature": 26, "mode": "制冷"},
        "modes": ["制冷", "制热", "除湿", "送风", "自动"],
    },
    "air-bedroom": {
        "id": "air-bedroom", "name": "空气净化器", "room": "卧室", "type": "purifier",
        "capabilities": [CAP_ONOFF, CAP_MODE],
        "state": {"on": True, "mode": "自动"},
        "modes": ["自动", "睡眠", "强力"],
    },
    "robot-living": {
        "id": "robot-living", "name": "扫地机器人", "room": "客厅", "type": "robot",
        "capabilities": [CAP_ONOFF],
        "state": {"on": False, "battery": 86},
    },
    "tv-living": {
        "id": "tv-living", "name": "小米电视", "room": "客厅", "type": "tv",
        "capabilities": [CAP_ONOFF, CAP_VOLUME],
        "state": {"on": False, "volume": 20, "online": False},
    },
    "curtain-living": {
        "id": "curtain-living", "name": "客厅窗帘", "room": "客厅", "type": "curtain",
        "capabilities": [CAP_ONOFF],
        "state": {"on": True},
    },
    "humidifier-bedroom": {
        "id": "humidifier-bedroom", "name": "卧室加湿器", "room": "卧室", "type": "humidifier",
        "capabilities": [CAP_ONOFF, CAP_MODE],
        "state": {"on": False, "mode": "中档"},
        "modes": ["低档", "中档", "高档"],
    },
}

BUILTIN_SCENES = [
    {"name": "回家模式", "actions": [
        {"device_id": "light-living", "action": "on"},
        {"device_id": "curtain-living", "action": "on"},
        {"device_id": "ac-living", "action": "set", "value": 26},
        {"device_id": "air-bedroom", "action": "on"},
    ]},
    {"name": "睡眠模式", "actions": [
        {"device_id": "light-living", "action": "off"},
        {"device_id": "light-bedroom", "action": "off"},
        {"device_id": "tv-living", "action": "off"},
        {"device_id": "ac-living", "action": "set", "value": 26},
        {"device_id": "air-bedroom", "action": "set", "value": "睡眠"},
    ]},
    {"name": "离家模式", "actions": [
        {"device_id": "light-living", "action": "off"},
        {"device_id": "light-bedroom", "action": "off"},
        {"device_id": "ac-living", "action": "off"},
        {"device_id": "air-bedroom", "action": "off"},
        {"device_id": "tv-living", "action": "off"},
        {"device_id": "humidifier-bedroom", "action": "off"},
        {"device_id": "robot-living", "action": "on"},
    ]},
    {"name": "观影模式", "actions": [
        {"device_id": "light-living", "action": "set", "value": 20},
        {"device_id": "curtain-living", "action": "off"},
        {"device_id": "tv-living", "action": "on"},
        {"device_id": "ac-living", "action": "set", "value": 25},
    ]},
    {"name": "起床模式", "actions": [
        {"device_id": "curtain-living", "action": "on"},
        {"device_id": "light-bedroom", "action": "on"},
        {"device_id": "ac-living", "action": "off"},
    ]},
]

ACTION_ON = {"on", "open", "打开", "开启", "启动", "开"}
ACTION_OFF = {"off", "close", "关闭", "关", "停止", "关掉"}
ACTION_SET = {"set", "调", "调到", "调成", "调高", "调低", "设为", "设置"}


def ensure_user_devices(user_id: str) -> None:
    """新用户首次访问时写入默认设备状态，并把演示设备显式分配给他。"""
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT COUNT(*) FROM device_states WHERE user_id=?", (user_id,)
        ).fetchone()[0]
        if not existing:
            for device in DEVICE_CATALOG.values():
                conn.execute(
                    "INSERT OR REPLACE INTO device_states (user_id,device_id,payload,updated_at) VALUES (?,?,?,?)",
                    (user_id, device["id"], json.dumps(device["state"], ensure_ascii=False), now_iso()),
                )
                # 只在首次初始化时分配；管理员随后收回的授权不会被重复写回。
                conn.execute(
                    "INSERT OR IGNORE INTO user_device_acl (user_id,device_id,source,created_at) "
                    "VALUES (?,?,'demo',?)", (user_id, device["id"], now_iso())
                )


def is_device_allowed(user_id: str, device_id: str) -> bool:
    """控制/查询设备的统一授权检查；HA 设备必须显式分配。"""
    if not user_id or not device_id:
        return False
    ensure_user_devices(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_device_acl WHERE user_id=? AND device_id=?",
            (user_id, device_id),
        ).fetchone()
        if row:
            return True
        # 兼容历史库：已扫码授权的演示设备仍然可用
        legacy = conn.execute(
            "SELECT 1 FROM device_auth WHERE user_id=? AND device_id=?",
            (user_id, device_id),
        ).fetchone()
    return bool(legacy)


def assign_device(user_id: str, device_id: str, source: str = "demo") -> bool:
    """由管理员或授权流程显式分配设备给某用户。"""
    if not find_device(device_id):
        return False
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO user_device_acl (user_id,device_id,source,created_at) "
            "VALUES (?,?,?,?)", (user_id, device_id, source, now_iso())
        )
    return True


def unassign_device(user_id: str, device_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM user_device_acl WHERE user_id=? AND device_id=?", (user_id, device_id)
        )
        conn.execute("DELETE FROM device_auth WHERE user_id=? AND device_id=?", (user_id, device_id))
        return cur.rowcount > 0


def allowed_device_ids(user_id: str) -> set[str]:
    if not user_id:
        return set()
    ensure_user_devices(user_id)
    with get_conn() as conn:
        acl = {r["device_id"] for r in conn.execute(
            "SELECT device_id FROM user_device_acl WHERE user_id=?", (user_id,)
        ).fetchall()}
        legacy = {r["device_id"] for r in conn.execute(
            "SELECT device_id FROM device_auth WHERE user_id=?", (user_id,)
        ).fetchall()}
    return acl | legacy


def demo_enabled() -> bool:
    return bool(settings.get("devices").get("demo_enabled", True))


def _status_text(state: dict) -> str:
    if not state.get("online", True):
        return "离线"
    return "开启" if state.get("on") else "关闭"


def get_devices(user_id: str) -> list[dict]:
    """演示设备 + 已同步的 Home Assistant 真实设备。

    演示设备带 source=demo 明确标注，避免被误认为真实接入。
    """
    ensure_user_devices(user_id)
    with get_conn() as conn:
        states = {
            row["device_id"]: json.loads(row["payload"] or "{}")
            for row in conn.execute(
                "SELECT device_id,payload FROM device_states WHERE user_id=?", (user_id,)
            ).fetchall()
        }
        authorized = {
            row["device_id"] for row in conn.execute(
                "SELECT device_id FROM device_auth WHERE user_id=?", (user_id,)
            ).fetchall()
        }
    allowed = allowed_device_ids(user_id)
    result = []
    if demo_enabled():
        for device in DEVICE_CATALOG.values():
            if device["id"] not in allowed:
                continue
            merged = dict(device)
            state = dict(device["state"])
            state.update(states.get(device["id"], {}))
            merged["state"] = state
            merged.update({k: v for k, v in state.items() if k != "state"})
            merged["authorized"] = device["id"] in authorized
            merged["online"] = bool(state.get("online", True))
            merged["source"] = "demo"
            merged["type_label"] = TYPE_LABELS.get(device["type"], device["type"])
            merged["status_text"] = _status_text(state)
            result.append(merged)
    if homeassistant.is_enabled():
        for device in homeassistant.load_devices():
            # HA 实体是全局同步的，只有被显式分配给该用户的实体才可见。
            if device["id"] not in allowed:
                continue
            merged = dict(device)
            merged["state"] = dict(device.get("state") or {})
            merged.update({k: v for k, v in merged["state"].items() if k != "state"})
            merged["online"] = bool(device.get("online", True))
            merged["authorized"] = True
            merged["status_text"] = _status_text(merged["state"])
            result.append(merged)
    return result


TYPE_LABELS = {
    "light": "灯光", "ac": "空调", "purifier": "空气净化器", "robot": "扫地机器人",
    "tv": "电视", "curtain": "窗帘", "humidifier": "加湿器", "speaker": "音箱",
    "switch": "开关", "fan": "风扇", "water_heater": "热水器",
}


def find_device(device_id: str) -> Optional[dict]:
    """按 id 查设备：先演示目录，再已同步的 HA 设备。"""
    device = DEVICE_CATALOG.get(device_id)
    if device:
        return device
    if str(device_id).startswith("ha:"):
        for item in homeassistant.load_devices():
            if item["id"] == device_id:
                return item
    return None


def _match_device(text: str, user_id: Optional[str] = None) -> Optional[str]:
    allowed = allowed_device_ids(user_id) if user_id else None

    def permitted(device_id: str) -> bool:
        return allowed is None or device_id in allowed

    # 真实设备优先：HA 里已接入同类型设备时，语音指令先落到真实设备
    ha_id = homeassistant.match_device(text)
    if ha_id and permitted(ha_id):
        return ha_id
    mapping = [
        ("主灯", "light-living"), ("客厅灯", "light-living"), ("灯", "light-living"),
        ("台灯", "light-bedroom"), ("卧室灯", "light-bedroom"),
        ("空调", "ac-living"), ("净化器", "air-bedroom"),
        ("扫地", "robot-living"), ("机器人", "robot-living"),
        ("电视", "tv-living"), ("窗帘", "curtain-living"), ("加湿器", "humidifier-bedroom"),
    ]
    if not demo_enabled():
        return None
    for keyword, device_id in mapping:
        if keyword in text and permitted(device_id):
            return device_id
    return None


def parse_device_command(text: str, user_id: Optional[str] = None) -> Optional[dict]:
    device_id = _match_device(text, user_id)
    if not device_id:
        return None
    action = "on"
    if any(word in text for word in ACTION_OFF):
        action = "off"
    if any(word in text for word in ("调高", "调低", "调到", "调成", "设为", "设置")):
        action = "set"
    value: Any = None
    mode_match = re.search(r"(制冷|制热|除湿|送风|自动|睡眠|强力|低档|中档|高档)", text)
    if mode_match:
        value = mode_match.group(1)
        action = "set"
    number = re.search(r"(\d+)\s*(?:度|℃)", text)
    if number:
        value = int(number.group(1))
        action = "set"
    brightness = re.search(r"(?:亮度|百分比)?\s*(\d+)\s*%", text)
    if brightness:
        value = int(brightness.group(1))
        action = "set"
    return {"device_id": device_id, "action": action, "value": value, "text": text}


def control_device(user_id: str, device_id: str, action: str, value: Any = None) -> dict:
    # 授权检查放在核心层，接口、场景与语音三条入口都不能绕过。
    if not is_device_allowed(user_id, device_id):
        return {"ok": False, "message": "设备未授权给当前账号"}
    if str(device_id).startswith("ha:"):
        return homeassistant.control(device_id, action, value)
    device = DEVICE_CATALOG.get(device_id)
    if not device:
        return {"ok": False, "message": "未找到该设备"}
    if not demo_enabled():
        return {"ok": False, "message": "演示设备已关闭，请先在系统配置中接入真实设备"}
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload FROM device_states WHERE user_id=? AND device_id=?", (user_id, device_id)
        ).fetchone()
    state = dict(device["state"])
    if row:
        state.update(json.loads(row["payload"] or "{}"))
    if not state.get("online", True):
        return {"ok": False, "message": f"{device['name']}当前离线，无法控制"}

    caps = device["capabilities"]
    if action in ACTION_ON:
        if CAP_ONOFF not in caps:
            return {"ok": False, "message": f"{device['name']}不支持开关操作"}
        state["on"] = True
    elif action in ACTION_OFF:
        if CAP_ONOFF not in caps:
            return {"ok": False, "message": f"{device['name']}不支持开关操作"}
        state["on"] = False
    elif action in ACTION_SET:
        if isinstance(value, str) and ("mode" in caps or CAP_MODE in caps) and value in device.get("modes", []):
            state["mode"] = value
            state["on"] = True
        elif isinstance(value, int) and CAP_TEMPERATURE in caps:
            if not 16 <= value <= 32:
                return {"ok": False, "message": "空调温度建议设置在 16~32 度之间"}
            state["temperature"] = value
            state["on"] = True
        elif isinstance(value, int) and CAP_BRIGHTNESS in caps:
            if not 1 <= value <= 100:
                return {"ok": False, "message": "亮度范围为 1~100"}
            state["brightness"] = value
            state["on"] = True
        elif isinstance(value, int) and CAP_VOLUME in caps:
            if not 0 <= value <= 100:
                return {"ok": False, "message": "音量范围为 0~100"}
            state["volume"] = value
            state["on"] = True
        else:
            return {"ok": False, "message": f"{device['name']}不支持该参数调节"}
    elif action == "toggle":
        state["on"] = not state.get("on", False)
    else:
        return {"ok": False, "message": f"暂不支持动作：{action}"}

    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO device_states (user_id,device_id,payload,updated_at) VALUES (?,?,?,?)",
            (user_id, device_id, json.dumps(state, ensure_ascii=False), now_iso()),
        )
    return {"ok": True, "device_id": device_id, "name": device["name"],
            "state": state, "message": f"已执行：{device['name']}"}


def describe_device(device_id: str, state: dict, device: Optional[dict] = None) -> str:
    meta = device or find_device(device_id) or {}
    name = meta.get("name", device_id)
    if state.get("online") is False:
        return f"{name}当前离线"
    if "on" not in state:
        return f"{name}状态：{state}"
    if not state.get("on"):
        return f"{name}当前关闭"
    parts = [f"{name}当前开启"]
    if "brightness" in state:
        parts.append(f"亮度 {state['brightness']}%")
    if "temperature" in state:
        parts.append(f"设定 {state['temperature']} 度")
    if "current_temperature" in state:
        parts.append(f"室温 {state['current_temperature']} 度")
    if state.get("mode"):
        parts.append(f"模式 {state['mode']}")
    if "volume" in state:
        parts.append(f"音量 {state['volume']}%")
    if "battery" in state:
        parts.append(f"电量 {state['battery']}%")
    return "，".join(parts)


def seed_builtin_scenes(user_id: str) -> None:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT COUNT(*) FROM scenes WHERE user_id=? AND builtin=1", (user_id,)
        ).fetchone()[0]
        if existing:
            return
        for scene in BUILTIN_SCENES:
            conn.execute(
                "INSERT INTO scenes (id,user_id,name,actions,builtin,created_at) VALUES (?,?,?,?,1,?)",
                (f"{user_id}-{scene['name']}", user_id, scene["name"],
                 json.dumps(scene["actions"], ensure_ascii=False), now_iso()),
            )


def get_scenes(user_id: str) -> list[dict]:
    seed_builtin_scenes(user_id)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM scenes WHERE user_id=? ORDER BY builtin DESC, created_at", (user_id,)
        ).fetchall()
    return [
        {"id": r["id"], "name": r["name"], "actions": json.loads(r["actions"] or "[]"),
         "builtin": bool(r["builtin"])}
        for r in rows
    ]


def find_scene(user_id: str, name: str) -> Optional[dict]:
    for scene in get_scenes(user_id):
        if scene["name"] == name or scene["name"].replace("模式", "") in name:
            return scene
    return None
