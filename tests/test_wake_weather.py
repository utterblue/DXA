"""唤醒词匹配与天气播报（含 PM2.5）测试。"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("DXA_DATA_DIR", tempfile.mkdtemp(prefix="dxa-wake-test-"))

import uuid  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from server.app import assistant, services  # noqa: E402
from server.app.db import init_db  # noqa: E402
from server.app.main import app as fastapi_app  # noqa: E402

client = TestClient(fastapi_app)
init_db()


def test_wake_match_exact_and_command() -> None:
    matched, command = services.wake_match("小爱同学", "小爱同学，今天天气怎么样")
    assert matched
    assert command == "今天天气怎么样"


def test_wake_match_tolerates_common_asr_aliases() -> None:
    for text in ("小爱今天天气", "小艾同学放首歌", "小爱小爱，几点了"):
        matched, _ = services.wake_match("小爱同学", text)
        assert matched, text


def test_wake_match_rejects_partial_words() -> None:
    assert not services.wake_match("小爱同学", "同学你好")[0]
    assert not services.wake_match("小爱同学", "今天天气不错")[0]
    assert not services.wake_match("小爱同学", "")[0]


def test_wake_match_custom_word_with_typo() -> None:
    matched, _ = services.wake_match("你好小智", "你好小志，帮我开灯")
    assert matched


def _user() -> dict:
    return {"id": "u-test", "city": "北京市海淀区", "city_code": "110108", "child_mode": False}


def test_weather_answer_contains_pm25(monkeypatch) -> None:
    def fake_weather(city, days=1, code=""):
        return {
            "city": "北京市海淀区", "description": "晴", "temperature": 18.0,
            "feels_like": 17.0, "humidity": 40, "low": 9.0, "high": 20.0,
            "rain_probability": 10, "forecast": [],
            "air": {"aqi": 62, "pm25": 18.4, "pm10": 30.0, "level": "良"},
        }

    monkeypatch.setattr(services, "get_weather", fake_weather)
    result = assistant.answer(_user(), "今天天气怎么样")
    assert "PM2.5 18" in result["answer"]
    assert "AQI 62" in result["answer"]
    assert "空气质量良" in result["answer"]


def test_weather_answer_without_air_data(monkeypatch) -> None:
    def fake_weather(city, days=1, code=""):
        return {
            "city": "北京市海淀区", "description": "多云", "temperature": 16.0,
            "feels_like": 15.0, "humidity": 50, "low": 8.0, "high": 18.0,
            "rain_probability": 0, "forecast": [], "air": None,
        }

    monkeypatch.setattr(services, "get_weather", fake_weather)
    result = assistant.answer(_user(), "天气怎么样")
    assert "PM2.5" not in result["answer"]
    assert "多云" in result["answer"]


def test_wake_check_endpoint_returns_inline_command(monkeypatch) -> None:
    username = "wake" + uuid.uuid4().hex[:8]
    body = client.post("/api/v1/auth/register", json={
        "username": username, "password": "secret123", "confirm_password": "secret123",
    }).json()
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    monkeypatch.setattr(services, "transcribe", lambda raw, name="": "小爱同学，放首歌")

    resp = client.post(
        "/api/v1/voice/wake-check", params={"word": "小爱同学"},
        files={"audio": ("wake.wav", b"RIFF" + b"\x00" * 200, "audio/wav")},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["matched"] is True
    assert data["command"] == "放首歌"
