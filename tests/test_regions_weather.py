"""省市县区划与天气定位测试：区县编码必须唯一决定坐标，避免同名城市取到外地数据。"""
from __future__ import annotations

import os
import tempfile
import uuid

os.environ.setdefault("DXA_DATA_DIR", tempfile.mkdtemp(prefix="dxa-region-test-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server.app import regions, services  # noqa: E402
from server.app.db import init_db  # noqa: E402
from server.app.main import app  # noqa: E402

client = TestClient(app)
init_db()


def test_tree_covers_three_levels() -> None:
    provinces = regions.provinces()
    names = [p["name"] for p in provinces]
    assert "北京市" in names and "河北省" in names and "新疆维吾尔自治区" in names
    stats = regions.stats()
    assert stats["provinces"] >= 34
    assert stats["cities"] >= 300
    assert stats["districts"] >= 2800
    beijing = next(p for p in provinces if p["name"] == "北京市")
    assert any(d["name"] == "海淀区" for d in beijing["cities"][0]["districts"])


def test_resolve_returns_district_coordinates() -> None:
    hit = regions.resolve("110108")
    assert hit is not None
    assert hit["district"] == "海淀区"
    assert 39.9 < float(hit["lat"]) < 40.1
    assert 116.2 < float(hit["lon"]) < 116.4
    assert hit["label"].startswith("北京市")


def test_search_supports_pinyin_initials_and_chinese() -> None:
    for query in ("haidian", "hd", "海淀"):
        items = regions.search(query)
        assert any("海淀区" in (item["label"] or "") for item in items), query


def test_region_api_requires_no_manual_input_fields() -> None:
    tree = client.get("/api/v1/regions").json()
    assert tree["provinces"]
    item = client.get("/api/v1/regions/resolve", params={"code": "110105"}).json()
    assert item["ok"] and item["item"]["district"] == "朝阳区"
    assert item["item"]["province"] == "北京市"
    missing = client.get("/api/v1/regions/resolve", params={"code": "000000"}).json()
    assert missing["ok"] is False


def test_weather_uses_district_coordinates(monkeypatch) -> None:
    seen: dict = {}

    def fake_weather(lat: float, lon: float, days: int) -> dict:
        seen.update(lat=lat, lon=lon, days=days)
        return {
            "current": {"temperature_2m": 3.2, "relative_humidity_2m": 40,
                        "apparent_temperature": 1.0, "weather_code": 0, "wind_speed_10m": 8},
            "daily": {"time": ["2026-12-06"], "temperature_2m_max": [6.4],
                      "temperature_2m_min": [-2.1], "weather_code": [0],
                      "precipitation_probability_max": [5]},
            "timezone": "Asia/Shanghai",
        }

    monkeypatch.setattr(services, "_weather_at", fake_weather)
    monkeypatch.setattr(services, "get_air_quality", lambda *args, **kwargs: None)

    data = services.get_weather("北京", days=1, code="110105")
    assert seen["lat"] == pytest.approx(39.9215, abs=0.01)
    assert seen["lon"] == pytest.approx(116.4864, abs=0.01)
    assert data["city"].endswith("朝阳区")
    assert data["province"] == "北京市"
    assert data["high"] == 6.4 and data["low"] == -2.1


def test_same_name_district_does_not_jump_city(monkeypatch) -> None:
    """朝阳区分属北京与长春，编码不同则坐标必须不同。"""
    seen: list[tuple[float, float]] = []

    def fake_weather(lat: float, lon: float, days: int) -> dict:
        seen.append((lat, lon))
        return {
            "current": {"temperature_2m": 0, "relative_humidity_2m": 0,
                        "apparent_temperature": 0, "weather_code": 0, "wind_speed_10m": 0},
            "daily": {"time": ["2026-12-06"], "temperature_2m_max": [0],
                      "temperature_2m_min": [0], "weather_code": [0],
                      "precipitation_probability_max": [0]},
            "timezone": "Asia/Shanghai",
        }

    monkeypatch.setattr(services, "_weather_at", fake_weather)
    monkeypatch.setattr(services, "get_air_quality", lambda *args, **kwargs: None)
    changchun = next(
        d for p in regions.provinces() if p["name"] == "吉林省"
        for c in p["cities"] if c["name"] == "长春市"
        for d in c["districts"] if d["name"] == "朝阳区"
    )
    beijing = services.get_weather("北京", code="110105")
    changchun_data = services.get_weather("长春", code=changchun["code"])
    assert beijing["city"] != changchun_data["city"]
    assert seen[0] != seen[1]


def test_profile_stores_city_code_and_label() -> None:
    name = "region_" + uuid.uuid4().hex[:8]
    reg = client.post("/api/v1/auth/register",
                      json={"username": name, "password": "secret123",
                            "confirm_password": "secret123"})
    assert reg.status_code == 200, reg.text
    headers = {"Authorization": "Bearer " + reg.json()["access_token"]}

    updated = client.put("/api/v1/user/profile",
                         json={"city_code": "320106"}, headers=headers).json()
    assert updated["city_code"] == "320106"
    assert "鼓楼区" in updated["city"] and "南京市" in updated["city"]

    bad = client.put("/api/v1/user/profile", json={"city_code": "999999"}, headers=headers)
    assert bad.status_code == 400


def test_assistant_weather_uses_profile_code(monkeypatch) -> None:
    """播报内容与定位城市一致：不再固定用“北京”。"""
    seen: dict = {}

    def fake_weather(city: str, days: int = 1, code: str = "") -> dict:
        seen.update(city=city, code=code)
        return {"city": "江苏省南京市鼓楼区", "description": "晴", "temperature": 9.1,
                "feels_like": 7.0, "humidity": 55, "high": 12.0, "low": 3.0,
                "rain_probability": 0, "forecast": [], "air": None}

    monkeypatch.setattr(services, "get_weather", fake_weather)
    from server.app import assistant
    result = assistant.answer({"city": "江苏省南京市鼓楼区", "city_code": "320106"}, "今天天气怎么样")
    assert seen["code"] == "320106"
    assert "江苏省南京市鼓楼区" in result["answer"]


def test_restriction_uses_city_short_name() -> None:
    """城市存成“北京市海淀区”后，限行规则仍按“北京”匹配。"""
    data = services.get_restriction("北京市海淀区", "", code="110108")
    assert data["city_short"] == "北京"
    assert "北京" in data["text"]
    traffic = services.get_traffic("江苏省南京市鼓楼区", "中山东路", code="320106")
    assert traffic["city_short"] == "南京"


def test_backfill_city_code_for_legacy_user() -> None:
    """历史账号只存“淮安”这样的城市名时，启动时补编码但保留显示名。"""
    from server.app.db import _backfill_city_codes, get_conn

    uid = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO users (id,username,password_hash,phone,city,common_places,language,voice,"
            "topmost,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uid, "legacy_" + uid[:6], "x", None, "淮安", "[]", "zh-CN", "标准女声", 1,
             "2026-01-01"),
        )
        _backfill_city_codes(conn)
        row = conn.execute("SELECT city,city_code FROM users WHERE id=?", (uid,)).fetchone()
        assert row["city"] == "淮安"
        assert row["city_code"].startswith("3208")
