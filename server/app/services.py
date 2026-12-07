"""语义路由、工具 API、ASR/TTS 缓存、大模型调用与降级逻辑。"""
from __future__ import annotations

import ast
from collections import OrderedDict
import hashlib
import io
import json
import math
import operator
import re
import struct
import threading
import time
import urllib.parse
import urllib.request
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import config, regions, settings

# --------------------------------------------------------------------------
# 意图识别
# --------------------------------------------------------------------------

INTENT_LABELS = {
    "time": "时间日期", "calendar": "日历日程", "weather": "天气查询",
    "calculate": "数学计算", "convert": "单位换算", "translate": "翻译",
    "device": "设备控制", "device_status": "设备状态", "scene": "场景联动",
    "reminder": "闹钟提醒", "memo": "备忘记录", "media": "媒体播放",
    "traffic": "路况查询", "restriction": "限行查询", "find_phone": "找手机",
    "encyclopedia": "百科常识", "qa": "开放问答", "custom_skill": "自定义技能",
}

_KEYWORDS: list[tuple[str, str]] = [
    ("scene", r"(回家模式|回家场景|睡眠模式|睡眠场景|离家模式|离家场景|观影模式|观影场景|起床模式|场景联动)"),
    ("reminder", r"(闹钟|倒计时|提醒我|定时|叫我起床|分钟后|小时后|秒后)"),
    ("calendar", r"((今天|明天|后天|这周|本周|下周|这个月).{0,6}(安排|日程|计划|行程))"),
    ("memo", r"(备忘|记一下|记一笔|帮我记|日程|待办|todo)"),
    ("restriction", r"(限行|尾号|车牌)"),
    ("traffic", r"(路况|堵车|拥堵|塞车|导航)"),
    ("find_phone", r"(找手机|手机在哪|我的手机)"),
    ("device_status", r"(状态|电量|还剩多少电|在线吗|开着吗|设备情况)"),
    ("device", r"(打开|关闭|开启|调到|调成|调高|调低|空调|灯|电视|净化器|扫地|窗帘|加湿器|风扇|音量开到)"),
    ("media", r"(播放|暂停|继续播放|下一首|上一首|切歌|音乐|故事|有声书|音量|单曲循环)"),
    ("weather", r"(天气|气温|下雨|空气质量|雾霾|pm2\.?5|pm10|穿什么|weather)"),
    ("convert", r"(换算|换成|转换|等于多少|多少米|多少公斤|多少斤|多少度)"),
    ("calculate", r"(计算|算一下|等于|多少|[\d+\-*/()]+\s*[+\-*/=])"),
    ("translate", r"(翻译|translate|英文怎么说|中文怎么说|用英语)"),
    ("calendar", r"(日历|今天几号|这周|下周|周末|距离.*还有几天|假期)"),
    ("time", r"(几点|现在.*时间|^时间|日期|星期|周[一二三四五六日天]|今天)"),
    ("encyclopedia", r"(是什么|什么是|介绍|百科|为什么|原理|历史|是谁)"),
]


def detect_intent(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return "qa"
    for intent, pattern in _KEYWORDS:
        if re.search(pattern, t, re.I):
            # 计算优先级高于“多少”类问句，避免“123 乘以 45 是多少”被归为换算
            if intent == "convert" and not re.search(r"(换算|换成|转换成|转成|等于多少|多少(米|厘米|公斤|斤|度|升|克|磅|英里|英尺))", t):
                continue
            if intent == "calculate" and re.search(r"(换算|换成|转换成|转成)", t):
                continue
            if intent == "device_status" and re.search(r"(打开|关闭|调到|调成)", t):
                continue
            return intent
    if re.search(r"^\s*[\d.()+\-*/\s]+$", t):
        return "calculate"
    return "qa"


def child_mode_blocked(text: str) -> Optional[str]:
    for word in config.CHILD_BLOCK_WORDS:
        if word in text:
            return word
    return None


def _wake_clean(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’]+", "", text or "")


def wake_match(word: str, text: str) -> tuple[bool, str]:
    """判断是否说出唤醒词，并取出同一句里唤醒词之后的指令。

    对 ASR 的常见差异做容忍：标点/空格、把“小爱同学”识别成“小爱”“小艾同学”，
    以及个别错字（相似度 ≥ 0.75）。
    """
    import difflib

    w = _wake_clean(word)
    t = _wake_clean(text)
    if not w or not t:
        return False, ""
    if w in t:
        return True, t.split(w, 1)[1]
    if w.startswith("小爱"):
        positions = [i for i in (t.find("小爱"), t.find("小艾")) if i >= 0]
        if positions:
            rest = t[min(positions):]
            for alias in ("小爱同学", "小艾同学", "小爱小爱", "小爱", "小艾"):
                if rest.startswith(alias):
                    return True, rest[len(alias):]
    if len(w) >= 3:
        best_ratio, best_end = 0.0, 0
        for i in range(max(1, len(t) - len(w) + 1)):
            ratio = difflib.SequenceMatcher(None, w, t[i:i + len(w)]).ratio()
            if ratio > best_ratio:
                best_ratio, best_end = ratio, i + len(w)
        if best_ratio >= 0.75:
            return True, t[best_end:]
    return False, ""


# --------------------------------------------------------------------------
# 时间与日历
# --------------------------------------------------------------------------

def _tz(city: str, code: str = ""):
    """按行政区编码/区划库解析时区，避免完整区县名或境外城市误用中国时区。"""
    name = ""
    loc = regions.resolve(code) if code else None
    if loc:
        province = loc.get("province") or ""
        city_name = loc.get("city") or ""
        if "香港" in province or "香港" in city_name:
            name = "Asia/Hong_Kong"
        elif "澳门" in province or "澳门" in city_name:
            name = "Asia/Macao"
        elif "台湾" in province:
            name = "Asia/Taipei"
        else:
            name = (config.CITY_TIMEZONES.get(city_name)
                    or config.CITY_TIMEZONES.get(province)
                    or config.DEFAULT_TIMEZONE)
    else:
        name = config.CITY_TIMEZONES.get(city, config.DEFAULT_TIMEZONE)
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - 精简镜像可能缺少 tzdata
        from datetime import timezone as _timezone
        return _timezone(timedelta(hours=8), name)


def get_time(city: str, code: str = "") -> dict:
    now = datetime.now(_tz(city, code))
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    return {
        "city": city,
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y年%m月%d日"),
        "time": now.strftime("%H:%M"),
        "weekday": f"星期{weekdays[now.weekday()]}",
        "timezone": str(now.tzinfo),
        "iso": now.isoformat(timespec="seconds"),
    }


FIXED_HOLIDAYS = {
    (1, 1): "元旦", (3, 8): "妇女节", (5, 1): "劳动节",
    (6, 1): "儿童节", (10, 1): "国庆节", (12, 25): "圣诞节",
}


def get_calendar(city: str, code: str = "") -> dict:
    now = datetime.now(_tz(city, code))
    holiday = FIXED_HOLIDAYS.get((now.month, now.day))
    days_to_weekend = (5 - now.weekday()) % 7
    next_day = now + timedelta(days=1)
    return {
        "city": city,
        "date": now.strftime("%Y年%m月%d日"),
        "weekday": f"星期{'一二三四五六日'[now.weekday()]}",
        "holiday": holiday or "",
        "tomorrow": next_day.strftime("%Y年%m月%d日"),
        "days_to_weekend": days_to_weekend,
        "week": f"第 {now.isocalendar().week} 周",
    }


# --------------------------------------------------------------------------
# 天气与空气质量
# --------------------------------------------------------------------------

def _http_get_json(url: str, timeout: int = 6) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "DXA/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


WEATHER_CODES = {
    0: "晴", 1: "多云", 2: "局部多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "毛毛雨", 53: "小雨", 55: "中雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴",
}


def _geocode(city: str) -> dict:
    """兜底：城市不在内置区划库时（如境外城市）仍按名称查坐标。"""
    geo = _http_get_json(
        config.GEO_API + "?" + urllib.parse.urlencode(
            {"name": city, "count": 1, "language": "zh", "format": "json"}
        )
    )
    if not geo.get("results"):
        raise ValueError(f"未找到城市：{city}")
    return geo["results"][0]


def _weather_at(lat: float, lon: float, days: int) -> dict:
    query = urllib.parse.urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": max(1, min(days, 7)),
        }
    )
    return _http_get_json(config.WEATHER_API + "?" + query)


def get_weather(city: str, days: int = 1, code: str = "") -> dict:
    """按行政区编码取坐标后查天气，避免同名城市/区县取到外地数据。

    code 来自「资料配置 → 所在城市」的省/市/县区选择；未提供时按名称匹配内置区划，
    仍匹配不到才退回 Open-Meteo 名称检索（兼容境外城市与老数据）。
    """
    loc = regions.resolve(code) if code else regions.best_match(city)
    display = (loc or {}).get("label") or city
    try:
        if loc and loc.get("lat") is not None and loc.get("lon") is not None:
            lat, lon = float(loc["lat"]), float(loc["lon"])
        else:
            place = _geocode(city)
            lat, lon = float(place["latitude"]), float(place["longitude"])
            if loc is None:
                display = place.get("name") or city
        data = _weather_at(lat, lon, days)
        cur, daily = data["current"], data["daily"]
        desc = WEATHER_CODES.get(cur.get("weather_code", 0), "未知天气")
        forecast = []
        for i in range(len(daily.get("time", []))):
            forecast.append({
                "date": daily["time"][i],
                "description": WEATHER_CODES.get(daily["weather_code"][i], "未知"),
                "high": round(daily["temperature_2m_max"][i], 1) if daily["temperature_2m_max"][i] is not None else None,
                "low": round(daily["temperature_2m_min"][i], 1) if daily["temperature_2m_min"][i] is not None else None,
                "rain_probability": (daily.get("precipitation_probability_max") or [None] * (i + 1))[i],
            })
        result = {
            "city": display,
            "province": (loc or {}).get("province") or "",
            "district": (loc or {}).get("district") or "",
            "code": (loc or {}).get("code") or "",
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "timezone": data.get("timezone") or "",
            "description": desc,
            "temperature": round(cur.get("temperature_2m"), 1) if cur.get("temperature_2m") is not None else None,
            "feels_like": round(cur.get("apparent_temperature"), 1) if cur.get("apparent_temperature") is not None else None,
            "high": forecast[0]["high"] if forecast else None,
            "low": forecast[0]["low"] if forecast else None,
            "humidity": cur.get("relative_humidity_2m"),
            "wind": cur.get("wind_speed_10m"),
            "rain_probability": forecast[0]["rain_probability"] if forecast else None,
            "forecast": forecast,
            "source": "open-meteo",
        }
        result["air"] = get_air_quality(lat, lon)
        return result
    except Exception as exc:  # noqa: BLE001 - 外部 API 不可用时必须降级
        return {
            "city": display, "description": "天气服务暂不可用", "temperature": None,
            "high": None, "low": None, "humidity": None, "wind": None,
            "forecast": [], "air": None, "source": "fallback", "error": str(exc)[:120],
        }


def get_air_quality(latitude: float, longitude: float) -> Optional[dict]:
    try:
        data = _http_get_json(
            config.AIR_API + "?" + urllib.parse.urlencode({
                "latitude": latitude, "longitude": longitude,
                "current": "pm2_5,pm10,us_aqi", "timezone": "auto",
            }),
            timeout=5,
        )
        cur = data.get("current") or {}
        aqi = cur.get("us_aqi")
        if aqi is None:
            level = ""
        elif aqi <= 50:
            level = "优"
        elif aqi <= 100:
            level = "良"
        elif aqi <= 150:
            level = "轻度污染"
        elif aqi <= 200:
            level = "中度污染"
        elif aqi <= 300:
            level = "重度污染"
        else:
            level = "严重污染"
        pm25 = cur.get("pm2_5")
        pm10 = cur.get("pm10")
        return {
            "aqi": aqi,
            "pm25": round(float(pm25), 1) if pm25 is not None else None,
            "pm10": round(float(pm10), 1) if pm10 is not None else None,
            "level": level,
        }
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# 计算与单位换算
# --------------------------------------------------------------------------

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("unsupported expression")


CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _normalize_expression(text: str) -> str:
    expr = text
    for word, token in (("乘以", "*"), ("乘", "*"), ("除以", "/"), ("除", "/"),
                        ("加上", "+"), ("加", "+"), ("减去", "-"), ("减", "-"),
                        ("的平方", "**2"), ("×", "*"), ("÷", "/"), ("（", "("), ("）", ")")):
        expr = expr.replace(word, token)
    expr = re.sub(r"[^0-9+\-*/().\s]", "", expr)
    # 单独的中文数字（不超过 10）转成阿拉伯数字，便于“三加五”这类口语
    def repl(match: re.Match) -> str:
        return str(CN_NUM[match.group(0)])
    if not re.search(r"\d", expr):
        expr = re.sub(r"[零一二两三四五六七八九十]", repl, text)
        expr = re.sub(r"[^0-9+\-*/().\s]", "", expr)
    return expr.strip()


def calculate(expression: str) -> str:
    expr = _normalize_expression(expression)
    if not expr or not re.search(r"[+\-*/]", expr):
        return "我没有识别出可计算的表达式，例如可以问我：123 乘以 45 是多少。"
    try:
        value = _safe_eval(ast.parse(expr, mode="eval"))
        if value == int(value):
            shown = str(int(value))
        else:
            shown = f"{round(value, 8):g}"
        return f"{expression.strip()} 的结果是 {shown}。"
    except Exception:  # noqa: BLE001
        return "这个表达式我暂时算不出来，请换个说法试试。"


UNIT_ALIASES = {
    "千米": "km", "公里": "km", "km": "km", "米": "m", "m": "m",
    "分米": "dm", "厘米": "cm", "公分": "cm", "cm": "cm", "毫米": "mm", "mm": "mm",
    "英里": "mi", "mi": "mi", "英尺": "ft", "ft": "ft", "英寸": "in", "in": "in",
    "公斤": "kg", "千克": "kg", "kg": "kg", "克": "g", "g": "g",
    "斤": "jin", "两": "liang", "吨": "t", "t": "t", "磅": "lb", "lb": "lb",
    "升": "l", "l": "l", "毫升": "ml", "ml": "ml", "加仑": "gal", "gal": "gal",
    "平方米": "m2", "平米": "m2", "平方千米": "km2", "公顷": "ha", "亩": "mu",
    "摄氏度": "c", "华氏度": "f", "度": "c", "℃": "c", "℉": "f",
    "字节": "b", "kb": "kb", "mb": "mb", "gb": "gb", "tb": "tb",
    "千米每小时": "kmh", "公里每小时": "kmh", "米每秒": "ms",
}

# 统一换算到基准单位
UNIT_FACTORS = {
    "m": ("length", 1.0), "km": ("length", 1000.0), "dm": ("length", 0.1),
    "cm": ("length", 0.01), "mm": ("length", 0.001),
    "mi": ("length", 1609.344), "ft": ("length", 0.3048), "in": ("length", 0.0254),
    "kg": ("mass", 1.0), "g": ("mass", 0.001), "t": ("mass", 1000.0),
    "jin": ("mass", 0.5), "liang": ("mass", 0.05), "lb": ("mass", 0.45359237),
    "l": ("volume", 1.0), "ml": ("volume", 0.001), "gal": ("volume", 3.785411784),
    "m2": ("area", 1.0), "km2": ("area", 1_000_000.0), "ha": ("area", 10_000.0),
    "mu": ("area", 666.6666667),
    "kmh": ("speed", 1.0), "ms": ("speed", 3.6),
    "b": ("data", 1.0), "kb": ("data", 1024.0), "mb": ("data", 1024.0 ** 2),
    "gb": ("data", 1024.0 ** 3), "tb": ("data", 1024.0 ** 4),
}

UNIT_CN = {
    "m": "米", "km": "千米", "dm": "分米", "cm": "厘米", "mm": "毫米",
    "mi": "英里", "ft": "英尺", "in": "英寸", "kg": "公斤", "g": "克",
    "t": "吨", "jin": "斤", "liang": "两", "lb": "磅", "l": "升", "ml": "毫升",
    "gal": "加仑", "m2": "平方米", "km2": "平方千米", "ha": "公顷", "mu": "亩",
    "kmh": "千米/小时", "ms": "米/秒", "b": "字节", "kb": "KB", "mb": "MB",
    "gb": "GB", "tb": "TB", "c": "摄氏度", "f": "华氏度",
}


def convert_units(text: str) -> Optional[dict]:
    normalized = text.lower()
    match = re.search(
        r"(-?\d+(?:\.\d+)?)\s*([a-z\u4e00-\u9fa5/]+?)\s*(?:换算成|转换成|转成|换成|等于|是|多少)\s*"
        r"([a-z\u4e00-\u9fa5/]+)?",
        normalized,
    )
    if not match:
        return None
    amount = float(match.group(1))
    source_raw = match.group(2).strip()
    target_raw = (match.group(3) or "").strip()
    source = UNIT_ALIASES.get(source_raw) or UNIT_ALIASES.get(source_raw[-1:])
    target = UNIT_ALIASES.get(target_raw) or (UNIT_ALIASES.get(target_raw[-1:]) if target_raw else None)
    if not source:
        return None
    if target is None:
        # 没有目标单位时给出同类常见单位
        family = UNIT_FACTORS.get(source, (None,))[0]
        if family is None or family in ("temperature",):
            return None
        candidates = [u for u, (fam, _) in UNIT_FACTORS.items() if fam == family and u != source][:3]
        if not candidates:
            return None
        target = candidates[0]
    if source in ("c", "f") or target in ("c", "f"):
        if source == "c" and target == "f":
            value = amount * 9 / 5 + 32
        elif source == "f" and target == "c":
            value = (amount - 32) * 5 / 9
        elif source == target:
            value = amount
        else:
            return None
        return {"value": round(value, 4), "from": source, "to": target,
                "text": f"{amount:g}{UNIT_CN[source]} = {round(value, 4):g}{UNIT_CN[target]}"}
    s_fam, s_factor = UNIT_FACTORS.get(source, (None, None))
    t_fam, t_factor = UNIT_FACTORS.get(target, (None, None))
    if not s_fam or s_fam != t_fam:
        return None
    value = amount * s_factor / t_factor
    return {"value": round(value, 6), "from": source, "to": target,
            "text": f"{amount:g}{UNIT_CN[source]} = {round(value, 6):g}{UNIT_CN[target]}"}


# --------------------------------------------------------------------------
# 大模型 / ASR / TTS
# --------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "你是 DXA 桌面语音助手，说话简洁自然，像家人一样。"
    "回答控制在 120 字以内，不要使用 Markdown 标题和列表符号；"
    "不确定的信息要直接说明不确定，不要编造。"
)

CHILD_PROMPT = (
    "当前是儿童模式：请使用小学生能听懂的语言，内容健康，"
    "不涉及暴力、恐怖、成人话题；遇到不适合儿童的问题要温和拒绝并转移话题。"
)


def call_llm(text: str, history: list | None = None, child_mode: bool = False) -> Optional[str]:
    cfg = settings.get("llm")
    base = str(cfg.get("base_url") or "").rstrip("/")
    key = str(cfg.get("api_key") or "")
    if not (base and key):
        return None
    messages = [{"role": "system", "content": SYSTEM_PROMPT + (CHILD_PROMPT if child_mode else "")}]
    for item in (history or [])[-8:]:
        role = "assistant" if item.get("role") == "assistant" else "user"
        content = str(item.get("content", ""))[:1200]
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": text[:2000]})
    payload = json.dumps({
        "model": cfg.get("model") or "gpt-4o-mini", "messages": messages,
        "max_tokens": 512, "temperature": 0.6,
    }).encode()
    retries = int(cfg.get("retries") or 0)
    timeout = float(cfg.get("timeout") or 20)
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            base + "/chat/completions", data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                content = body["choices"][0]["message"]["content"].strip()
                return content or None
        except Exception:  # noqa: BLE001
            if attempt < retries:
                time.sleep(0.6 * (attempt + 1))
    return None


def llm_configured() -> bool:
    cfg = settings.get("llm")
    return bool(cfg.get("base_url") and cfg.get("api_key"))


def _cache_path(kind: str, key: str) -> Path:
    directory = config.CACHE_DIR / kind
    directory.mkdir(parents=True, exist_ok=True)
    return directory / key


def _audio_url(base: str, endpoint: str) -> str:
    """把用户填的接口地址补全成音频端点。

    三种填法都接受：`.../v1`、`.../v1/audio`、`.../v1/audio/speech`
    （很多人从文档里直接复制完整地址，避免重复拼成 /audio/audio/speech）。
    """
    b = (base or "").rstrip("/")
    if b.endswith("/" + endpoint):
        return b
    if b.endswith("/audio"):
        return b + "/" + endpoint
    return b + "/audio/" + endpoint


_ASR_LAST_ERROR = ""


def asr_engine() -> str:
    """provider=第三方兼容接口 / none=未配置（服务端不再内置本地模型）。"""
    cfg = settings.get("asr")
    if cfg.get("base_url") and cfg.get("api_key"):
        return "provider"
    return "none"


def asr_configured() -> bool:
    return asr_engine() != "none"


def _provider_transcribe(base: str, key: str, model: str, audio: bytes, filename: str) -> str:
    boundary = "----DXABoundary"
    body = b"".join(
        [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: audio/wav\r\n\r\n".encode(),
            audio,
            f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model}\r\n--{boundary}--\r\n".encode(),
        ]
    )
    req = urllib.request.Request(
        _audio_url(base, "transcriptions"), data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {key}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8")).get("text", "").strip()


def transcribe(audio: bytes, filename: str = "audio.wav") -> str:
    """语音转文字：调用兼容 OpenAI Whisper 的云服务；未配置时给出可操作的提示。"""
    global _ASR_LAST_ERROR
    cfg = settings.get("asr")
    base = str(cfg.get("base_url") or "").rstrip("/")
    key = str(cfg.get("api_key") or "")
    if not (base and key):
        raise RuntimeError(
            "服务端未配置语音识别。请在 Web 控制台「系统配置 → 语音识别」填写接口地址与 API Key"
            "（免费可用：硅基流动 SenseVoiceSmall 或 Groq whisper-large-v3-turbo）"
        )
    model = str(cfg.get("model") or "whisper-1")
    # 缓存键必须包含模型与接口，换模型后不能用旧转写结果。
    digest = hashlib.sha256(f"{base}|{model}|".encode("utf-8") + audio).hexdigest()[:32]
    cache_file = _cache_path("asr", digest + ".json")
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8")).get("text", "")
        except Exception:  # noqa: BLE001
            pass

    try:
        text = _provider_transcribe(base, key, model, audio, filename)
    except Exception as exc:  # noqa: BLE001 - 外部服务异常要转成可读信息
        _ASR_LAST_ERROR = f"{type(exc).__name__}: {exc}"
        raise RuntimeError(f"语音识别失败：{exc}") from exc
    if not text:
        _ASR_LAST_ERROR = "空识别结果（音频可能过短或无人声）"
    try:
        cache_file.write_text(json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return text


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


_TTS_MEMORY_MAX = 128  # 约 128 段音频，避免长时间运行内存无限增长
_TTS_MEMORY: "OrderedDict[str, tuple[bytes, str, str]]" = OrderedDict()
_EDGE_VOICE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}-[A-Za-z]+Neural$")
_TTS_LAST_ERROR = ""


def _tts_mem_get(key: str):
    if key not in _TTS_MEMORY:
        return None
    _TTS_MEMORY.move_to_end(key)
    return _TTS_MEMORY[key]


def _tts_mem_set(key: str, value) -> None:
    _TTS_MEMORY[key] = value
    _TTS_MEMORY.move_to_end(key)
    while len(_TTS_MEMORY) > _TTS_MEMORY_MAX:
        _TTS_MEMORY.popitem(last=False)


def _edge_voice(voice: str) -> str:
    v = (voice or "").strip()
    return v if _EDGE_VOICE_RE.match(v) else "zh-CN-XiaoxiaoNeural"


def _edge_tts(text: str, voice: str) -> bytes:
    """内置 Edge 语音：免费、无需 Key，要求能访问微软语音服务。"""
    import asyncio

    import edge_tts

    async def _run() -> bytes:
        communicate = edge_tts.Communicate(text, _edge_voice(voice))
        buffer = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buffer.extend(chunk["data"])
        return bytes(buffer)

    return asyncio.run(asyncio.wait_for(_run(), timeout=20))


def _provider_tts(url: str, api_key: str, payload: dict) -> tuple[bytes, str]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read()
        media_type = resp.headers.get("Content-Type", "audio/mpeg")
    if "json" in (media_type or "").lower():
        raise RuntimeError("供应商返回 JSON 而非音频：" + body[:200].decode("utf-8", "ignore"))
    if not body:
        raise RuntimeError("供应商返回空音频")
    return body, media_type


def synthesize(text: str) -> tuple[bytes, str, str]:
    """返回 (音频字节, media_type, source)。

    source：provider=第三方兼容接口 / edge=内置免费 Edge 语音 / cache=磁盘缓存 / placeholder=提示音。
    配置了接口先走接口，失败或未配置时用 Edge 语音兜底，两者都不可用才播提示音。
    """
    global _TTS_LAST_ERROR
    text = (text or "").strip()
    if not text:
        return _demo_wav(), "audio/wav", "placeholder"
    cfg = settings.get("tts")
    base = str(cfg.get("base_url") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "")
    voice = str(cfg.get("voice") or "")
    model = str(cfg.get("model") or "")

    engine = "provider" if (base and api_key) else "edge"
    key = hashlib.sha256(f"{engine}|{model}|{voice}|{text[:1000]}".encode("utf-8")).hexdigest()[:32]
    cached = _tts_mem_get(key)
    if cached is not None:
        return cached

    meta_file = _cache_path("tts", key + ".json")
    audio_file = _cache_path("tts", key + ".bin")
    if meta_file.exists() and audio_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            result = (audio_file.read_bytes(), meta.get("type", "audio/mpeg"), "cache")
            _tts_mem_set(key, result)
            return result
        except Exception:  # noqa: BLE001
            pass

    result: tuple[bytes, str, str] | None = None
    if engine == "provider":
        url = _audio_url(base, "speech")
        payload = {
            "model": model or "tts-1",
            "input": text[:1000],
            "voice": voice or "alloy",
            "response_format": "mp3",
        }
        try:
            audio, media_type = _provider_tts(url, api_key, payload)
            result = (audio, media_type, "provider")
        except Exception as exc:  # noqa: BLE001 - 供应商故障不能影响对话主流程
            _TTS_LAST_ERROR = f"{type(exc).__name__}: {exc}"
            try:  # 少数老网关只认 text 字段，补一次重试
                audio, media_type = _provider_tts(url, api_key, {**payload, "text": text[:1000]})
                result = (audio, media_type, "provider")
            except Exception as exc2:  # noqa: BLE001
                _TTS_LAST_ERROR = f"{type(exc2).__name__}: {exc2}"

    if result is None and config.TTS_EDGE_FALLBACK:
        try:
            audio = _edge_tts(text[:1000], voice)
            if audio:
                result = (audio, "audio/mpeg", "edge")
        except Exception as exc:  # noqa: BLE001
            _TTS_LAST_ERROR = f"{type(exc).__name__}: {exc}"

    if result is None:
        result = (_demo_wav(), "audio/wav", "placeholder")

    if result[2] != "placeholder":
        try:
            audio_file.write_bytes(result[0])
            meta_file.write_text(
                json.dumps({"type": result[1], "source": result[2]}), encoding="utf-8"
            )
        except OSError:
            pass
    _tts_mem_set(key, result)
    return result


def tts_engine() -> str:
    """provider=第三方接口 / edge=内置免费语音 / none=只有提示音。"""
    cfg = settings.get("tts")
    if cfg.get("base_url") and cfg.get("api_key"):
        return "provider"
    if config.TTS_EDGE_FALLBACK and _edge_available():
        return "edge"
    return "none"


def tts_configured() -> bool:
    return tts_engine() != "none"


def _edge_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("edge_tts") is not None


# --------------------------------------------------------------------------
# 路况 / 限行 / 找手机
# --------------------------------------------------------------------------

def _city_short(city: str, code: str = "") -> str:
    """把“北京市海淀区”这类完整名称收敛成限行/路况接口需要的城市简称。"""
    loc = regions.resolve(code) or regions.best_match(city)
    if not loc:
        return city
    name = (loc.get("city") or loc.get("province") or city).strip()
    for suffix in ("特别行政区", "自治州", "地区", "盟", "市"):
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name or city


def get_traffic(city: str, road: str = "", code: str = "") -> dict:
    cfg = settings.get("traffic")
    api = str(cfg.get("api") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "")
    short = _city_short(city, code)
    if api and api_key:
        try:
            query = urllib.parse.urlencode({"city": short, "road": road, "key": api_key})
            data = _http_get_json(api + "?" + query, timeout=6)
            return {"city": city, "city_short": short, "road": road, "source": "provider", "data": data}
        except Exception as exc:  # noqa: BLE001
            return {"city": city, "city_short": short, "road": road,
                    "source": "fallback", "error": str(exc)[:120]}
    now = datetime.now(_tz(short, code))
    peak = now.weekday() < 5 and (7 <= now.hour <= 9 or 17 <= now.hour <= 19)
    return {
        "city": city, "city_short": short, "road": road, "source": "estimate",
        "level": "拥堵" if peak else "畅通",
        "hint": "当前为工作日早晚高峰，主干道可能拥堵" if peak else "当前非高峰时段，路况整体较好",
    }


def get_restriction(city: str, plate: str = "", code: str = "") -> dict:
    short = _city_short(city, code)
    now = datetime.now(_tz(short, code))
    rules = config.RESTRICTION_RULES.get(short)
    if short not in config.RESTRICTION_CITIES:
        return {"city": city, "city_short": short, "restricted": False, "supported": False,
                "text": f"{short}暂未收录限行规则，请以当地交管公告为准。"}
    if not rules:
        return {"city": city, "city_short": short, "restricted": False, "supported": True,
                "text": f"{short}今日限行规则请以当地交管公告为准。"}
    today_tails = rules.get(now.weekday(), [])
    if now.weekday() >= 5:
        return {"city": city, "city_short": short, "restricted": False, "supported": True,
                "today": [], "text": f"今天是周末，{short}不限行。"}
    tail_text = "、".join(str(t) for t in today_tails)
    result = {"city": city, "city_short": short, "restricted": False, "supported": True,
              "today": today_tails, "text": f"{short}今天限行尾号 {tail_text}。"}
    digits = re.findall(r"\d", plate)
    if digits:
        tail = int(digits[-1])
        result["restricted"] = tail in today_tails
        result["plate"] = plate
        result["text"] += f" 你的车牌尾号 {tail} " + ("今日限行。" if result["restricted"] else "今日不限行。")
    return result


def find_phone(phone_hint: str = "") -> dict:
    return {
        "supported": False,
        "text": "找手机需要在手机端安装配套 App 并登录同一账号；"
                "当前版本已把指令记录到服务端，可在手机端上线后响铃。"
                + (f"（已记录目标：{phone_hint}）" if phone_hint else ""),
    }


# --------------------------------------------------------------------------
# 时间表达解析（提醒/闹钟）
# --------------------------------------------------------------------------

def parse_due_time(text: str, city: str, code: str = "") -> Optional[datetime]:
    now = datetime.now(_tz(city, code))
    base = now
    if "后天" in text:
        base = now + timedelta(days=2)
    elif "明天" in text:
        base = now + timedelta(days=1)
    elif "今晚" in text:
        base = now

    relative = re.search(r"(\d+)\s*(秒|分钟|分|小时|钟头)\s*(?:后|之后|以后)", text)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2)
        delta = timedelta(seconds=amount) if unit == "秒" else \
            timedelta(minutes=amount) if unit in ("分钟", "分") else timedelta(hours=amount)
        return now + delta

    clock = re.search(r"(\d{1,2})\s*[点:：时]\s*(半|(\d{1,2})\s*分?)?", text)
    if clock:
        hour = int(clock.group(1))
        minute = 30 if clock.group(2) == "半" else int(clock.group(3) or 0)
        if ("下午" in text or "晚上" in text or "傍晚" in text) and hour < 12:
            hour += 12
        if "中午" in text and hour < 11:
            hour += 12
        if "凌晨" in text and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return None
        candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now and "明天" not in text and "后天" not in text:
            candidate += timedelta(days=1)
        return candidate
    return None


def split_sentences(text: str, max_len: int = 60) -> list[str]:
    """把回答切成适合分段播报的句子，实现低延迟的流式语音反馈。"""
    text = (text or "").strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。！？!?；;\n])", text)
    segments: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        while len(part) > max_len:
            segments.append(part[:max_len])
            part = part[max_len:]
        if part:
            segments.append(part)
    return segments or [text[:max_len]]
