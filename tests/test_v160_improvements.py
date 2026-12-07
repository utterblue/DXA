"""v1.6.0 工程改进回归：缓存、技能匹配、时区、令牌吊销。"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("DXA_DATA_DIR", tempfile.mkdtemp(prefix="dxa-v160-"))

from fastapi.testclient import TestClient  # noqa: E402

from server.app import regions, services  # noqa: E402
from server.app.db import init_db  # noqa: E402
from server.app.main import app  # noqa: E402

client = TestClient(app)
init_db()


def _register(name: str) -> dict:
    resp = client.post("/api/v1/auth/register", json={
        "username": name, "password": "secret123", "confirm_password": "secret123"
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return {"headers": {"Authorization": "Bearer " + body["access_token"]}, "body": body}


def test_tts_memory_is_bounded_lru() -> None:
    services._TTS_MEMORY.clear()
    for i in range(services._TTS_MEMORY_MAX + 20):
        services._tts_mem_set(str(i), (b"x", "audio/mpeg", "edge"))
    assert len(services._TTS_MEMORY) == services._TTS_MEMORY_MAX
    assert "0" not in services._TTS_MEMORY
    assert str(services._TTS_MEMORY_MAX + 19) in services._TTS_MEMORY
    services._TTS_MEMORY.clear()


def test_custom_skill_fuzzy_match() -> None:
    account = _register("skillfuzzy")
    headers = account["headers"]
    resp = client.post("/api/v1/skills", headers=headers,
                       json={"question": "公司班车几点", "answer": "8:10 东门"})
    assert resp.status_code == 200, resp.text
    out = client.post("/api/v1/assistant/query", headers=headers,
                      json={"text": "公司班车几点？"}).json()
    assert out["intent"] == "custom_skill", out
    assert out["text"] == "8:10 东门"


def test_timezone_from_region_code() -> None:
    beijing = regions.best_match("北京")
    hongkong = regions.best_match("香港")
    assert beijing and hongkong
    assert services.get_time("北京市海淀区", beijing["code"])["timezone"] == "Asia/Shanghai"
    assert services.get_time("香港特别行政区", hongkong["code"])["timezone"] == "Asia/Hong_Kong"


def test_password_change_revokes_old_access_token() -> None:
    account = _register("pwrevoke")
    headers = account["headers"]
    changed = client.put("/api/v1/auth/password", headers=headers, json={
        "old_password": "secret123", "new_password": "secret456",
        "confirm_password": "secret456",
    })
    assert changed.status_code == 200, changed.text
    assert client.get("/api/v1/auth/whoami", headers=headers).status_code == 401
    relogin = client.post("/api/v1/auth/login", json={
        "username": "pwrevoke", "password": "secret456"
    })
    assert relogin.status_code == 200
    assert client.get("/api/v1/auth/whoami", headers={
        "Authorization": "Bearer " + relogin.json()["access_token"]
    }).status_code == 200
