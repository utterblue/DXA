"""服务端冒烟测试：使用 FastAPI TestClient（需安装 fastapi/httpx）。"""
from __future__ import annotations

import os
import tempfile

os.environ["DXA_DATA_DIR"] = tempfile.mkdtemp(prefix="dxa-test-")

from fastapi.testclient import TestClient  # noqa: E402

from server.app.db import init_db  # noqa: E402
from server.app.main import app  # noqa: E402

init_db()  # TestClient 非上下文模式不会触发 lifespan，这里显式建表
client = TestClient(app)


def test_health() -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_register_login_and_query() -> None:
    resp = client.post("/api/v1/auth/register", json={"username": "tester", "password": "secret123"})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.get("/api/v1/user/profile", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["city"] == "北京"

    resp = client.post("/api/v1/assistant/query", headers=headers, json={"text": "把空调调到 26 度"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["intent"] == "device"

    resp = client.get("/api/v1/history", headers=headers)
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


def test_register_confirm_password_mismatch() -> None:
    resp = client.post("/api/v1/auth/register", json={
        "username": "mismatch", "password": "secret123", "confirm_password": "secret456",
    })
    assert resp.status_code == 400
    assert "不一致" in resp.json()["detail"]


def test_scene_and_clear_history() -> None:
    resp = client.post("/api/v1/auth/register", json={
        "username": "scenetester", "password": "secret123", "confirm_password": "secret123",
    })
    assert resp.status_code == 200, resp.text
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    resp = client.post("/api/v1/assistant/query", headers=headers, json={"text": "回家模式"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["intent"] == "scene"
    assert len(body["result"]["actions"]) >= 2

    resp = client.delete("/api/v1/history", headers=headers)
    assert resp.status_code == 200 and resp.json()["deleted"] >= 1

    resp = client.get("/api/v1/history", headers=headers)
    assert resp.status_code == 200 and resp.json() == []
