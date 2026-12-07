"""服务端功能测试：覆盖设计书要求的主要接口与业务规则。"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("DXA_DATA_DIR", tempfile.mkdtemp(prefix="dxa-test-"))

from fastapi.testclient import TestClient  # noqa: E402

from server.app import config
from server.app.db import init_db  # noqa: E402
from server.app.main import app  # noqa: E402

client = TestClient(app)
init_db()


def make_user(name: str, phone: str | None = None) -> dict:
    payload = {"username": name, "password": "secret123", "confirm_password": "secret123"}
    if phone:
        payload["phone"] = phone
    resp = client.post("/api/v1/auth/register", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return {"headers": {"Authorization": f"Bearer {body['access_token']}"}, "user": body["user"]}


def test_landing_page_has_all_login_modes() -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "手机验证码" in resp.text
    assert "confirmPassword" in resp.text


def test_console_page_has_config_sections() -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    for text in ("控制台", "资料配置", "设备管理", "场景联动", "提醒备忘",
                 "自定义技能", "指令历史", "系统运维", "对话测试"):
        assert text in resp.text, text

    css = client.get("/assets/console.css")
    assert css.status_code == 200 and ".device-card" in css.text
    js = client.get("/assets/console.js")
    assert js.status_code == 200 and "assistant/query" in js.text


def test_sms_login_flow() -> None:
    from server.app import settings

    phone = "13900001111"
    # 1.6.0 起禁止未知手机号自动注册，先注册并绑定该手机号
    make_user("smsuser", phone)
    # 开发模式默认关闭，这里显式开启以便验证验证码流程
    settings.save("sms", {"dev_mode": True})
    settings.reset_cache()
    try:
        resp = client.post("/api/v1/auth/sms/send", json={"phone": phone, "purpose": "login"})
        assert resp.status_code == 200, resp.text
        code = resp.json().get("dev_code")
        assert code and len(code) == 6

        resp = client.post("/api/v1/auth/sms/login", json={"phone": phone, "code": "000000x"})
        assert resp.status_code == 400

        resp = client.post("/api/v1/auth/sms/login", json={"phone": phone, "code": code})
        assert resp.status_code == 200, resp.text
        assert resp.json()["user"]["phone"].endswith(phone[-4:])

        # 验证码一次性使用
        resp = client.post("/api/v1/auth/sms/login", json={"phone": phone, "code": code})
        assert resp.status_code == 400
    finally:
        settings.save("sms", {"dev_mode": False})
        settings.reset_cache()


def test_profile_extended_fields() -> None:
    account = make_user("profileuser")
    headers = account["headers"]
    resp = client.put("/api/v1/user/profile", headers=headers, json={
        "city": "上海", "common_places": ["公司", "家"], "wake_word": "小度小度",
        "hotkey": "Ctrl+Alt+D", "dnd_start": "23:00", "dnd_end": "07:00", "child_mode": True,
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["city"] == "上海"
    assert data["common_places"] == ["公司", "家"]
    assert data["child_mode"] is True
    assert data["dnd_start"] == "23:00"


def test_assistant_intents() -> None:
    headers = make_user("intentuser")["headers"]

    cases = {
        "100 千米换算成米": "convert",
        "123 乘以 45 是多少": "calculate",
        "北京今天限行尾号": "restriction",
        "记一下：明天下午交报告": "memo",
        "播放音乐": "media",
        "客厅主灯状态": "device_status",
        "回家模式": "scene",
    }
    for text, expected in cases.items():
        resp = client.post("/api/v1/assistant/query", headers=headers, json={"text": text})
        assert resp.status_code == 200, (text, resp.text)
        body = resp.json()
        assert body["intent"] == expected, (text, body["intent"], body["text"])

    resp = client.post("/api/v1/assistant/query", headers=headers,
                       json={"text": "100 千米换算成米"})
    assert "100000" in resp.json()["text"]


def test_device_control_and_status() -> None:
    headers = make_user("deviceuser")["headers"]
    qr = client.get("/api/v1/device/qr", headers=headers)
    assert qr.status_code == 200
    resp = client.post("/api/v1/device/auth", headers=headers, json={"code": qr.json()["code"]})
    assert resp.status_code == 200
    assert len(resp.json()["devices"]) >= 5

    resp = client.post("/api/v1/device/control", headers=headers,
                       json={"device_id": "ac-living", "action": "set", "value": 24})
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"]["temperature"] == 24

    resp = client.post("/api/v1/device/control", headers=headers,
                       json={"device_id": "ac-living", "action": "set", "value": 99})
    assert resp.status_code == 400

    resp = client.get("/api/v1/device/status", headers=headers, params={"device_id": "ac-living"})
    assert resp.status_code == 200
    assert resp.json()["state"]["temperature"] == 24

    resp = client.get("/api/v1/device/status", headers=headers)
    assert resp.json()["total"] >= 5


def test_scene_crud_and_execute() -> None:
    headers = make_user("sceneuser")["headers"]
    resp = client.get("/api/v1/scenes", headers=headers)
    assert resp.status_code == 200
    assert any(s["name"] == "回家模式" for s in resp.json())

    resp = client.post("/api/v1/scenes", headers=headers, json={
        "name": "办公模式",
        "actions": [{"device_id": "light-living", "action": "on"},
                    {"device_id": "ac-living", "action": "set", "value": 25}],
    })
    assert resp.status_code == 200, resp.text
    scene_id = resp.json()["id"]

    resp = client.post(f"/api/v1/scenes/{scene_id}/execute", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["executed"] == 2

    resp = client.delete(f"/api/v1/scenes/{scene_id}", headers=headers)
    assert resp.status_code == 200

    builtin = client.get("/api/v1/scenes", headers=headers).json()[0]
    if builtin["builtin"]:
        resp = client.delete(f"/api/v1/scenes/{builtin['id']}", headers=headers)
        assert resp.status_code == 400


def test_reminders_flow() -> None:
    headers = make_user("reminderuser")["headers"]
    resp = client.post("/api/v1/reminders", headers=headers,
                       json={"text": "10 分钟后提醒我喝水"})
    assert resp.status_code == 200, resp.text
    reminder = resp.json()
    assert reminder["due_at"]

    resp = client.post("/api/v1/reminders", headers=headers, json={
        "text": "已过期提醒", "due_at": "2020-01-01T00:00:00+08:00",
    })
    assert resp.status_code == 200

    due = client.get("/api/v1/reminders/due", headers=headers).json()
    assert any(item["text"] == "已过期提醒" for item in due)

    due_again = client.get("/api/v1/reminders/due", headers=headers).json()
    assert not any(item["text"] == "已过期提醒" for item in due_again)

    resp = client.delete(f"/api/v1/reminders/{reminder['id']}", headers=headers)
    assert resp.status_code == 200


def test_memo_crud() -> None:
    headers = make_user("memouser")["headers"]
    resp = client.post("/api/v1/memos", headers=headers, json={"content": "买牛奶"})
    assert resp.status_code == 200
    memo_id = resp.json()["id"]

    resp = client.get("/api/v1/memos", headers=headers)
    assert any(m["id"] == memo_id for m in resp.json())

    resp = client.put(f"/api/v1/memos/{memo_id}", headers=headers,
                      json={"content": "买牛奶", "done": True})
    assert resp.status_code == 200
    assert client.get("/api/v1/memos", headers=headers).json() == []

    resp = client.delete(f"/api/v1/memos/{memo_id}", headers=headers)
    assert resp.status_code == 200


def test_media_state() -> None:
    headers = make_user("mediauser")["headers"]
    resp = client.post("/api/v1/media/state", headers=headers,
                       json={"action": "playlist", "value": ["a.mp3", "b.mp3"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["track"] == "a.mp3"

    resp = client.post("/api/v1/media/state", headers=headers, json={"action": "next"})
    assert resp.json()["track"] == "b.mp3"

    resp = client.post("/api/v1/media/state", headers=headers,
                       json={"action": "volume", "value": 35})
    assert resp.json()["volume"] == 35

    resp = client.post("/api/v1/media/state", headers=headers,
                       json={"action": "volume", "value": 200})
    assert resp.json()["volume"] == 100


def test_skills_crud_and_priority() -> None:
    headers = make_user("skilluser")["headers"]
    resp = client.post("/api/v1/skills", headers=headers,
                       json={"question": "公司班车几点", "answer": "每天早上 8 点在东门发车"})
    assert resp.status_code == 200
    skill_id = resp.json()["id"]

    resp = client.post("/api/v1/assistant/query", headers=headers,
                       json={"text": "公司班车几点"})
    assert resp.json()["intent"] == "custom_skill"
    assert "东门" in resp.json()["text"]

    resp = client.put(f"/api/v1/skills/{skill_id}", headers=headers,
                      json={"question": "公司班车几点", "answer": "8:10 东门", "enabled": False})
    assert resp.status_code == 200
    resp = client.post("/api/v1/assistant/query", headers=headers, json={"text": "公司班车几点"})
    assert resp.json()["intent"] != "custom_skill"

    assert client.delete(f"/api/v1/skills/{skill_id}", headers=headers).status_code == 200


def test_multi_turn_context() -> None:
    headers = make_user("contextuser")["headers"]
    qr = client.get("/api/v1/device/qr", headers=headers).json()["code"]
    client.post("/api/v1/device/auth", headers=headers, json={"code": qr})
    first = client.post("/api/v1/assistant/query", headers=headers,
                        json={"text": "打开客厅空调"}).json()
    conv = first["conversation_id"]
    client.post("/api/v1/assistant/query", headers=headers,
                json={"text": "调到 23 度", "conversation_id": conv})
    detail = client.get(f"/api/v1/assistant/conversations/{conv}", headers=headers).json()
    assert len(detail["messages"]) >= 4
    status = client.get("/api/v1/device/status", headers=headers,
                        params={"device_id": "ac-living"}).json()
    assert status["state"]["temperature"] == 23


def test_child_mode_blocks_content() -> None:
    headers = make_user("kiduser")["headers"]
    client.put("/api/v1/user/profile", headers=headers, json={"child_mode": True})
    resp = client.post("/api/v1/assistant/query", headers=headers, json={"text": "讲个暴力故事"})
    assert resp.status_code == 200
    assert resp.json()["result"].get("blocked") is True


def test_history_and_export() -> None:
    headers = make_user("historyuser")["headers"]
    client.post("/api/v1/assistant/query", headers=headers, json={"text": "现在几点"})
    resp = client.get("/api/v1/history", headers=headers, params={"keyword": "几点"})
    assert resp.status_code == 200
    assert len(resp.json()) >= 1

    resp = client.get("/api/v1/history/export", headers=headers)
    assert resp.status_code == 200
    assert "指令" in resp.text

    resp = client.delete("/api/v1/history", headers=headers)
    assert resp.json()["deleted"] >= 1


def test_ops_endpoints(monkeypatch) -> None:
    # 管理员保留名已不可抢注，这里注册普通账号后临时把它视作管理员
    account = make_user("opsowner")
    monkeypatch.setattr(config, "ADMIN_USERNAME", "opsowner")
    headers = account["headers"]
    resp = client.get("/api/v1/admin/overview", headers=headers)
    assert resp.status_code == 200, resp.text
    assert "users" in resp.json()

    resp = client.get("/api/v1/admin/logs", headers=headers)
    assert resp.status_code == 200

    resp = client.get("/api/v1/admin/alerts", headers=headers)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)

    resp = client.get("/api/v1/admin/metrics", headers=headers)
    assert resp.status_code == 200
    assert "dxa_users_total" in resp.text

    resp = client.get("/api/v1/admin/capabilities", headers=headers)
    assert resp.status_code == 200
    assert "devices" in resp.json()


def test_unauthorized_access_denied() -> None:
    assert client.get("/api/v1/user/profile").status_code == 401
    assert client.get("/api/v1/device/list", headers={"Authorization": "Bearer bad"}).status_code == 401


def test_voice_stream_segments() -> None:
    headers = make_user("streamuser")["headers"]
    resp = client.get("/api/v1/voice/stream", headers=headers,
                      params={"text": "第一句话。第二句话！第三句话？"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 3
    assert all("url" in segment for segment in body["segments"])

    caps = client.get("/api/v1/voice/capabilities", headers=headers)
    assert caps.status_code == 200
    assert "asr" in caps.json()
