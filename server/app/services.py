"""意图路由、工具 API、可选 ASR/TTS/大模型 与降级逻辑。"""
from __future__ import annotations

import io
import json
import math
import re
import struct
import wave
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config


def detect_intent(text: str) -> str:
    t = (text or "").strip()
    if re.search(r"(天气|气温|下雨|空气质量|temperature|weather)", t, re.I):
        return "weather"
    if re.search(r"(几点|现在.*时间|时间|日期|星期|周[一二三四五六日天])", t):
        return "time"
    if re.search(r"(翻译|translate)", t, re.I):
        return "translate"
    if re.search(r"(闹钟|倒计时|提醒|定时)", t):
        return "reminder"
    if re.search(r"(打开|关闭|调到|调成|空调|灯|电视|净化器|扫地|窗帘|设备|模式)", t):
        return "device"
    if re.search(r"(播放|暂停|下一首|上一首|音量|音乐|故事)", t):
        return "media"
    if re.search(r"(计算|等于|多少|[\d+\-*/()]+\s*[+\-*/=])", t):
        return "calculate"
    return "qa"


def get_time(city: str) -> dict:
    tz_name = config.CITY_TIMEZONES.get(city, config.DEFAULT_TIMEZONE)
    now = datetime.now(ZoneInfo(tz_name))
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    return {
        "city": city,
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y年%m月%d日"),
        "time": now.strftime("%H:%M"),
        "weekday": f"星期{weekdays[now.weekday()]}",
        "timezone": tz_name,
    }


def _http_get_json(url: str, timeout: int = 5) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "DXA/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_weather(city: str) -> dict:
    """Open-Meteo 公开 API；网络失败时给出明确降级结果。"""
    try:
        geo = _http_get_json(
            config.GEO_API + "?" + urllib.parse.urlencode(
                {"name": city, "count": 1, "language": "zh", "format": "json"}
            )
        )
        place = geo["results"][0]
        query = urllib.parse.urlencode(
            {
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min",
                "timezone": "auto",
                "forecast_days": 1,
            }
        )
        data = _http_get_json(config.WEATHER_API + "?" + query)
        cur, daily = data["current"], data["daily"]
        codes = {
            0: "晴", 1: "多云", 2: "局部多云", 3: "阴", 45: "雾", 48: "雾凇",
            51: "毛毛雨", 61: "小雨", 71: "小雪", 80: "阵雨", 95: "雷阵雨",
        }
        desc = codes.get(cur.get("weather_code", 0), "未知天气")
        return {
            "city": city,
            "description": desc,
            "temperature": cur.get("temperature_2m"),
            "high": daily.get("temperature_2m_max", [None])[0],
            "low": daily.get("temperature_2m_min", [None])[0],
            "humidity": cur.get("relative_humidity_2m"),
            "wind": cur.get("wind_speed_10m"),
            "source": "open-meteo",
        }
    except Exception as exc:  # noqa: BLE001 - 外部 API 不可用时必须降级
        return {
            "city": city, "description": "天气服务暂不可用", "temperature": None,
            "high": None, "low": None, "humidity": None, "wind": None,
            "source": "fallback", "error": str(exc)[:120],
        }


def calculate(expression: str) -> str:
    expr = re.sub(r"[^0-9+\-*/().]", "", expression)
    if not expr or not re.search(r"[+\-*/]", expr):
        return "我没有识别出可计算的表达式，例如可以问我：123 乘以 45 是多少。"
    try:
        value = eval(expr, {"__builtins__": {}}, {})  # noqa: S307 - 已严格白名单过滤
        return f"{expression} 的结果是 {round(float(value), 6)}。"
    except Exception:
        return "这个表达式我暂时算不出来，请换个说法试试。"


def call_llm(text: str, history: list | None = None) -> str | None:
    if not config.LLM_API_BASE or not config.LLM_API_KEY:
        return None
    messages = [
        {"role": "system", "content": "你是 DXA 桌面语音助手，请用简洁自然的中文回答。"}
    ]
    for item in (history or [])[-6:]:
        role = "assistant" if item.get("role") == "assistant" else "user"
        messages.append({"role": role, "content": str(item.get("content", ""))[:1000]})
    messages.append({"role": "user", "content": text[:2000]})
    payload = json.dumps({"model": config.LLM_MODEL, "messages": messages, "max_tokens": 512}).encode()
    req = urllib.request.Request(
        config.LLM_API_BASE + "/chat/completions", data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.LLM_API_KEY}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return body["choices"][0]["message"]["content"].strip()
    except Exception:  # noqa: BLE001
        return None


def transcribe(audio: bytes, filename: str = "audio.wav") -> str:
    """OpenAI 兼容 ASR；未配置时明确报错，由客户端走离线/手动输入降级。"""
    if not config.ASR_API_BASE or not config.ASR_API_KEY:
        raise RuntimeError("服务端未配置 ASR 提供商（DXA_ASR_API_BASE / DXA_ASR_API_KEY）")
    boundary = "----DXABoundary"
    body = b"".join(
        [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: audio/wav\r\n\r\n".encode(),
            audio,
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{config.ASR_MODEL}\r\n--{boundary}--\r\n".encode(),
        ]
    )
    req = urllib.request.Request(
        config.ASR_API_BASE + "/audio/transcriptions", data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {config.ASR_API_KEY}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8")).get("text", "").strip()


def _demo_wav() -> bytes:
    """未配置 TTS 时生成可播放的提示音，保证语音链路可联调。"""
    rate, duration = 16_000, 0.35
    frames = bytearray()
    for i in range(int(rate * duration)):
        tone = math.sin(2 * math.pi * 660 * i / rate) * 0.18
        frames += struct.pack("<h", int(tone * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(frames)
    return buf.getvalue()


def synthesize(text: str) -> tuple[bytes, str, str]:
    """返回 (音频字节, media_type, source)。"""
    if config.TTS_API_BASE and config.TTS_API_KEY:
        payload = json.dumps({"text": text[:1000], "voice": config.TTS_VOICE}).encode()
        req = urllib.request.Request(
            config.TTS_API_BASE + "/speech", data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {config.TTS_API_KEY}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read(), resp.headers.get("Content-Type", "audio/mpeg"), "provider"
        except Exception:  # noqa: BLE001
            pass
    return _demo_wav(), "audio/wav", "placeholder"
