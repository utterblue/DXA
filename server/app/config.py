"""服务端配置。第三方密钥只通过环境变量注入，绝不返回给客户端。"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DXA_DATA_DIR", str(BASE_DIR / "data")))
DATABASE_PATH = DATA_DIR / "dxa.db"

SECRET_KEY = os.getenv("DXA_SECRET_KEY", "dxa-dev-secret-change-me")
ACCESS_TOKEN_TTL = int(os.getenv("DXA_TOKEN_TTL", "7200"))
CORS_ORIGINS = [o.strip() for o in os.getenv("DXA_CORS_ORIGINS", "*").split(",") if o.strip()]

GEO_API = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_API = "https://api.open-meteo.com/v1/forecast"

# 可选外部能力：留空时服务端使用内置的确定性降级逻辑
LLM_API_BASE = os.getenv("DXA_LLM_API_BASE", "").rstrip("/")
LLM_API_KEY = os.getenv("DXA_LLM_API_KEY", "")
LLM_MODEL = os.getenv("DXA_LLM_MODEL", "gpt-4o-mini")
ASR_API_BASE = os.getenv("DXA_ASR_API_BASE", "").rstrip("/")
ASR_API_KEY = os.getenv("DXA_ASR_API_KEY", "")
ASR_MODEL = os.getenv("DXA_ASR_MODEL", "whisper-1")
TTS_API_BASE = os.getenv("DXA_TTS_API_BASE", "").rstrip("/")
TTS_API_KEY = os.getenv("DXA_TTS_API_KEY", "")
TTS_VOICE = os.getenv("DXA_TTS_VOICE", "zh-CN-XiaoxiaoNeural")

CITY_TIMEZONES = {
    "北京": "Asia/Shanghai", "上海": "Asia/Shanghai", "广州": "Asia/Shanghai",
    "深圳": "Asia/Shanghai", "杭州": "Asia/Shanghai", "成都": "Asia/Shanghai",
    "香港": "Asia/Hong_Kong", "台北": "Asia/Taipei", "东京": "Asia/Tokyo",
    "伦敦": "Europe/London", "纽约": "America/New_York",
}
DEFAULT_CITY = "北京"
DEFAULT_TIMEZONE = "Asia/Shanghai"
