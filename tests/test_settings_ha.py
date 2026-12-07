"""运行时配置与 Home Assistant 接入测试（不依赖真实 HA，用本地 mock）。

与 test_features 共用同一个临时数据库，因此管理员身份通过临时覆盖
config.ADMIN_USERNAME 获得，测试结束后恢复被修改的全局配置，避免污染其他用例。
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from server.app import config, settings
from server.app.db import init_db
from server.app.main import app

client = TestClient(app)
init_db()

HA_STATE: dict[str, dict] = {}
CALLS: list[dict] = []


def _reset_ha() -> None:
    HA_STATE.clear()
    HA_STATE.update({
        "light.living_room": {
            "entity_id": "light.living_room", "state": "on",
            "attributes": {"friendly_name": "客厅主灯", "brightness": 128},
        },
        "light.bedroom_lamp": {
            "entity_id": "light.bedroom_lamp", "state": "off",
            "attributes": {"friendly_name": "卧室台灯", "brightness": 0},
        },
        "climate.living_ac": {
            "entity_id": "climate.living_ac", "state": "cool",
            "attributes": {"friendly_name": "客厅空调", "temperature": 26,
                           "current_temperature": 28.5, "hvac_mode": "cool"},
        },
        "switch.study_socket": {
            "entity_id": "switch.study_socket", "state": "off",
            "attributes": {"friendly_name": "书房插座"},
        },
        "sensor.temperature": {
            "entity_id": "sensor.temperature", "state": "25.1",
            "attributes": {"friendly_name": "温度传感器"},
        },
    })
    CALLS.clear()


class _HAHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):  # 静默
        return

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self) -> bool:
        token = (self.headers.get("Authorization") or "").replace("Bearer ", "")
        if token != "test-token":
            self._send(401, {"message": "unauthorized"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._authed():
            return
        if self.path == "/api/":
            return self._send(200, {"message": "API running."})
        if self.path == "/api/states":
            return self._send(200, list(HA_STATE.values()))
        match = re.match(r"^/api/states/(.+)$", self.path)
        if match:
            item = HA_STATE.get(match.group(1))
            return self._send(200, item) if item else self._send(404, {"message": "not found"})
        return self._send(404, {"message": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authed():
            return
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        match = re.match(r"^/api/services/([a-z_]+)/([a-z_]+)$", self.path)
        if not match:
            return self._send(404, {"message": "not found"})
        service = match.group(2)
        CALLS.append({"service": service, "data": payload})
        item = HA_STATE.get(payload.get("entity_id"))
        if item is None:
            return self._send(200, [])
        if service == "turn_on":
            item["state"] = "on"
        elif service == "turn_off":
            item["state"] = "off"
        elif service == "open_cover":
            item["state"] = "open"
        elif service == "close_cover":
            item["state"] = "closed"
        if "brightness_pct" in payload:
            item["state"] = "on"
            item["attributes"]["brightness"] = int(round(payload["brightness_pct"] * 255 / 100))
        if "temperature" in payload:
            item["attributes"]["temperature"] = payload["temperature"]
        if "hvac_mode" in payload:
            item["attributes"]["hvac_mode"] = payload["hvac_mode"]
            item["state"] = payload["hvac_mode"]
        return self._send(200, [item])


@pytest.fixture(scope="module")
def ha_base() -> str:
    _reset_ha()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HAHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def admin():
    """临时把某账号设为管理员，并保证测试后恢复演示设备与清空外部配置。"""
    import secrets

    original = config.ADMIN_USERNAME
    name = "cfg_" + secrets.token_hex(3)
    # 保留名（默认 admin）不可抢注，先注册普通账号，再把它临时视作管理员
    resp = client.post("/api/v1/auth/register",
                       json={"username": name, "password": "secret123", "confirm_password": "secret123"})
    assert resp.status_code == 200, resp.text
    config.ADMIN_USERNAME = name
    token = resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    user_id = resp.json()["user"]["id"]
    try:
        yield {"headers": headers, "username": name, "user_id": user_id}
    finally:
        # 先清理（仍在管理员身份下），再恢复管理员配置，否则 PUT 会 403
        client.put("/api/v1/admin/settings/devices", json={"demo_enabled": True}, headers=headers)
        client.put("/api/v1/admin/settings/ha", json={"token": "__CLEAR__", "enabled": False}, headers=headers)
        client.put("/api/v1/admin/settings/llm", json={"api_key": "__CLEAR__", "base_url": ""}, headers=headers)
        config.ADMIN_USERNAME = original
        settings.reset_cache()  # 立刻失效，避免缓存把 enabled=True 带到后续用例


def _wait_cache() -> None:
    """settings 有 2 秒缓存，写入后等过期再读。"""
    import time
    time.sleep(2.1)


def test_settings_expose_all_groups(admin) -> None:
    resp = client.get("/api/v1/admin/settings", headers=admin["headers"])
    assert resp.status_code == 200
    groups = resp.json()["groups"]
    for key in ("llm", "asr", "tts", "sms", "traffic", "ha", "devices"):
        assert key in groups, key
    assert "fields" in groups["llm"] and "values" in groups["llm"]


def test_secret_is_write_only(admin) -> None:
    headers = admin["headers"]
    resp = client.put("/api/v1/admin/settings/llm",
                      json={"base_url": "https://api.example.invalid/v1", "api_key": "sk-hidden",
                            "model": "gpt-4o-mini", "timeout": 5, "retries": 0}, headers=headers)
    assert resp.status_code == 200
    values = client.get("/api/v1/admin/settings", headers=headers).json()["groups"]["llm"]["values"]
    assert values["api_key"] == ""            # 绝不回显
    assert values["has_api_key"] is True       # 但能看出已配置
    assert values["base_url"] == "https://api.example.invalid/v1"

    # 传空串表示保持原值
    client.put("/api/v1/admin/settings/llm", json={"api_key": ""}, headers=headers)
    values = client.get("/api/v1/admin/settings", headers=headers).json()["groups"]["llm"]["values"]
    assert values["has_api_key"] is True

    # 显式清除
    client.put("/api/v1/admin/settings/llm", json={"api_key": "__CLEAR__"}, headers=headers)
    values = client.get("/api/v1/admin/settings", headers=headers).json()["groups"]["llm"]["values"]
    assert values["has_api_key"] is False


def test_settings_require_admin(admin) -> None:
    resp = client.post("/api/v1/auth/register",
                       json={"username": "nobody_" + admin["username"][4:],
                             "password": "secret123", "confirm_password": "secret123"})
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert client.get("/api/v1/admin/settings", headers=headers).status_code == 403
    assert client.put("/api/v1/admin/settings/llm", json={"base_url": "x"}, headers=headers).status_code == 403


def test_ha_sync_control_and_voice(admin, ha_base) -> None:
    headers = admin["headers"]
    assert client.put("/api/v1/admin/settings/devices", json={"demo_enabled": False},
                      headers=headers).status_code == 200
    assert client.put("/api/v1/admin/settings/ha",
                      json={"base_url": ha_base, "token": "test-token", "enabled": True},
                      headers=headers).status_code == 200
    _wait_cache()

    assert client.post("/api/v1/admin/settings/ha/test", headers=headers).json()["ok"] is True
    sync = client.post("/api/v1/admin/settings/ha/sync", headers=headers).json()
    assert sync["count"] == 4, sync                # sensor 被过滤
    assert sync["total_entities"] == 5

    # 1.6.0 起 HA 实体必须显式分配给用户，不再全局可见
    entities = client.get("/api/v1/admin/settings/ha/entities", headers=headers).json()["items"]
    for item in entities:
        assigned = client.put(f"/api/v1/admin/users/{admin['user_id']}/devices/{item['id']}",
                              headers=headers)
        assert assigned.status_code == 200, assigned.text

    devices = client.get("/api/v1/device/list", headers=headers).json()
    assert len(devices) == 4 and all(d["source"] == "ha" for d in devices)
    light = next(d for d in devices if d["entity_id"] == "light.living_room")
    assert light["state"]["brightness"] == 50      # 128/255 ≈ 50%
    ac = next(d for d in devices if d["entity_id"] == "climate.living_ac")
    assert ac["state"]["temperature"] == 26 and ac["state"]["mode"] == "制冷"

    # 真实控制：HA 设备已由管理员显式分配，无需扫码授权
    resp = client.post("/api/v1/device/control",
                       json={"device_id": "ha:light.bedroom_lamp", "action": "on"}, headers=headers)
    assert resp.status_code == 200 and resp.json()["state"]["on"] is True
    resp = client.post("/api/v1/device/control",
                       json={"device_id": "ha:light.living_room", "action": "set", "value": 80},
                       headers=headers)
    assert resp.json()["state"]["brightness"] == 80
    resp = client.post("/api/v1/device/control",
                       json={"device_id": "ha:climate.living_ac", "action": "set", "value": 24},
                       headers=headers)
    assert resp.json()["state"]["temperature"] == 24
    resp = client.post("/api/v1/device/control",
                       json={"device_id": "ha:climate.living_ac", "action": "set", "value": "制热"},
                       headers=headers)
    assert resp.json()["state"]["mode"] == "制热"
    assert any(c["service"] == "set_hvac_mode" for c in CALLS)

    # 语音链路命中真实设备
    answer = client.post("/api/v1/assistant/query", json={"text": "把卧室台灯关掉"}, headers=headers).json()
    assert answer["intent"] == "device" and "卧室台灯" in answer["text"]
    status = client.post("/api/v1/assistant/query", json={"text": "客厅空调多少度"}, headers=headers).json()
    assert "空调" in status["text"]

    # 多轮指代基于真实状态做相对调节（80 → 90）
    first = client.post("/api/v1/assistant/query",
                        json={"text": "把客厅主灯调到 30%"}, headers=headers).json()
    second = client.post("/api/v1/assistant/query",
                         json={"text": "再调高一点", "conversation_id": first["conversation_id"]},
                         headers=headers).json()
    assert "40" in second["text"], second["text"]

    unknown = client.post("/api/v1/device/control",
                          json={"device_id": "ha:light.not_exist", "action": "on"}, headers=headers)
    assert unknown.status_code in (400, 403)


def test_demo_devices_can_be_turned_off(admin) -> None:
    headers = admin["headers"]
    assert client.put("/api/v1/admin/settings/devices", json={"demo_enabled": False},
                      headers=headers).status_code == 200
    _wait_cache()
    assert client.get("/api/v1/device/list", headers=headers).json() == []
    answer = client.post("/api/v1/assistant/query", json={"text": "打开客厅灯"}, headers=headers).json()
    assert "设备" in answer["text"]

    assert client.put("/api/v1/admin/settings/devices", json={"demo_enabled": True},
                      headers=headers).status_code == 200
    _wait_cache()
    devices = client.get("/api/v1/device/list", headers=headers).json()
    assert len(devices) == 8 and all(d["source"] == "demo" for d in devices)


def test_ha_sync_assigns_entities_without_manual_step(admin, ha_base) -> None:
    """同步实体后设备管理必须立刻能看到，不再要求手工分配。

    1.6.0 加了 user_device_acl，但控制台没有分配入口：同步成功、列表全空。
    """
    headers = admin["headers"]
    assert client.put("/api/v1/admin/settings/devices", json={"demo_enabled": False},
                      headers=headers).status_code == 200
    assert client.put("/api/v1/admin/settings/ha",
                      json={"base_url": ha_base, "token": "test-token", "enabled": True},
                      headers=headers).status_code == 200
    _wait_cache()

    sync = client.post("/api/v1/admin/settings/ha/sync", headers=headers).json()
    assert sync["count"] >= 1, sync
    assert "assigned" in sync, sync          # 同步同时完成分配
    devices = client.get("/api/v1/device/list", headers=headers).json()
    assert devices and all(d["source"] == "ha" for d in devices)
    assert all(d["authorized"] for d in devices)
