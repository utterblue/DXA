"""语音合成接口兼容性与内置 Edge 兜底测试（不访问外网）。"""
from __future__ import annotations

import pytest

from server.app import config, services


@pytest.fixture(autouse=True)
def _clean_state():
    services._TTS_MEMORY.clear()
    services._TTS_LAST_ERROR = ""
    yield
    services._TTS_MEMORY.clear()
    services._TTS_LAST_ERROR = ""


def _tts_cfg(base="", key="", model="", voice="zh-CN-XiaoxiaoNeural"):
    return {"base_url": base, "api_key": key, "model": model, "voice": voice}


def test_audio_url_accepts_three_base_forms():
    assert services._audio_url("https://api.siliconflow.cn/v1", "speech") == \
        "https://api.siliconflow.cn/v1/audio/speech"
    assert services._audio_url("https://api.siliconflow.cn/v1/audio", "speech") == \
        "https://api.siliconflow.cn/v1/audio/speech"
    assert services._audio_url("https://api.siliconflow.cn/v1/audio/speech", "speech") == \
        "https://api.siliconflow.cn/v1/audio/speech"
    assert services._audio_url("https://api.groq.com/openai/v1/", "transcriptions") == \
        "https://api.groq.com/openai/v1/audio/transcriptions"


def test_provider_payload_matches_openai_speech(monkeypatch):
    seen: dict = {}

    def fake(url, key, payload):
        seen.update(url=url, key=key, payload=payload)
        return b"ID3" + b"a" * 2000, "audio/mpeg"

    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg(
        "https://api.siliconflow.cn/v1", "sk-test", "FunAudioLLM/CosyVoice2-0.5B",
        "FunAudioLLM/CosyVoice2-0.5B:alex",
    ) if group == "tts" else {})
    monkeypatch.setattr(services, "_provider_tts", fake)

    audio, media_type, source = services.synthesize("打开客厅灯")
    assert source == "provider"
    assert media_type == "audio/mpeg"
    assert len(audio) > 800
    assert seen["url"] == "https://api.siliconflow.cn/v1/audio/speech"
    assert seen["key"] == "sk-test"
    assert seen["payload"]["model"] == "FunAudioLLM/CosyVoice2-0.5B"
    assert seen["payload"]["input"] == "打开客厅灯"
    assert seen["payload"]["voice"] == "FunAudioLLM/CosyVoice2-0.5B:alex"
    assert seen["payload"]["response_format"] == "mp3"


def test_falls_back_to_edge_when_provider_fails(monkeypatch):
    def boom(url, key, payload):
        raise RuntimeError("HTTP 401 未授权")

    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg(
        "https://api.example.com/v1", "sk-bad", "tts-1", "zh-CN-XiaoxiaoNeural",
    ) if group == "tts" else {})
    monkeypatch.setattr(services, "_provider_tts", boom)
    monkeypatch.setattr(config, "TTS_EDGE_FALLBACK", True)
    monkeypatch.setattr(services, "_edge_tts", lambda text, voice: b"ID3" + b"b" * 2000)

    audio, media_type, source = services.synthesize("今天天气怎么样")
    assert source == "edge"
    assert media_type == "audio/mpeg"
    assert len(audio) > 800
    assert "401" in services._TTS_LAST_ERROR


def test_edge_used_when_nothing_configured(monkeypatch):
    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg() if group == "tts" else {})
    monkeypatch.setattr(config, "TTS_EDGE_FALLBACK", True)
    monkeypatch.setattr(services, "_edge_tts", lambda text, voice: b"ID3" + b"c" * 2000)

    audio, _media, source = services.synthesize("内置免费语音")
    assert source == "edge"
    assert len(audio) > 800


def test_placeholder_when_edge_disabled(monkeypatch):
    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg() if group == "tts" else {})
    monkeypatch.setattr(config, "TTS_EDGE_FALLBACK", False)

    audio, media_type, source = services.synthesize("没有可用引擎")
    assert source == "placeholder"
    assert media_type == "audio/wav"


def test_edge_voice_rejects_provider_voice_name():
    assert services._edge_voice("fun cosyvoice:alex") == "zh-CN-XiaoxiaoNeural"
    assert services._edge_voice("zh-CN-YunxiNeural") == "zh-CN-YunxiNeural"


def test_tts_engine_reports_source(monkeypatch):
    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg(
        "https://api.example.com/v1", "sk-x",
    ) if group == "tts" else {})
    assert services.tts_engine() == "provider"

    monkeypatch.setattr(services.settings, "get", lambda group: _tts_cfg() if group == "tts" else {})
    monkeypatch.setattr(config, "TTS_EDGE_FALLBACK", True)
    monkeypatch.setattr(services, "_edge_available", lambda: True)
    assert services.tts_engine() == "edge"

    monkeypatch.setattr(config, "TTS_EDGE_FALLBACK", False)
    assert services.tts_engine() == "none"
    assert services.tts_configured() is False
