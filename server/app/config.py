"""服务端配置。第三方密钥只通过环境变量注入，绝不返回给客户端。"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BASE_DIR.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
from version import APP_VERSION as _APP_VERSION  # noqa: E402
DATA_DIR = Path(os.getenv("DXA_DATA_DIR", str(BASE_DIR / "data")))
DATABASE_PATH = DATA_DIR / "dxa.db"
CACHE_DIR = DATA_DIR / "cache"


def _load_secret_key(data_dir: Path = DATA_DIR) -> str:
    """读取 DXA_SECRET_KEY。

    未配置时生成随机密钥并落盘（data/secret.key），绝不在代码里留存固定默认值：
    公开仓库中的常量一旦被用作签名密钥，任何人都能伪造登录令牌。
    """
    env_value = (os.getenv("DXA_SECRET_KEY") or "").strip()
    if env_value:
        return env_value
    key_path = data_dir / "secret.key"
    try:
        saved = key_path.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    generated = secrets.token_urlsafe(48)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        key_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        print(f"[dxa] 未设置 DXA_SECRET_KEY，已生成随机密钥并保存到 {key_path}", flush=True)
    except OSError as exc:
        print(f"[dxa] 无法写入 {key_path}（{exc}），本次使用临时随机密钥，重启后令牌将失效", flush=True)
    return generated


SECRET_KEY = _load_secret_key()
ACCESS_TOKEN_TTL = int(os.getenv("DXA_TOKEN_TTL", "7200"))
# 密钥轮换：旧主密钥只用于解密历史凭证，新凭证始终用 SECRET_KEY 加密。
CREDENTIAL_PREVIOUS_KEYS = [
    k.strip() for k in os.getenv("DXA_CREDENTIAL_PREVIOUS_KEYS", "").split(",") if k.strip()
]

# CORS 默认只放行本机；公网部署请显式填自己的域名。通配符与 credentials 不共存。
CORS_ORIGINS = [
    o.strip() for o in os.getenv(
        "DXA_CORS_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000"
    ).split(",") if o.strip()
]
CORS_ALLOW_CREDENTIALS = "*" not in CORS_ORIGINS

# 留空或未设置时使用镜像内置版本，避免 compose 固定版本号与 image tag 不一致。
APP_VERSION = os.getenv("DXA_VERSION") or _APP_VERSION
ADMIN_USERNAME = os.getenv("DXA_ADMIN_USER", "admin")

GEO_API = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_API = "https://api.open-meteo.com/v1/forecast"
AIR_API = "https://air-quality-api.open-meteo.com/v1/air-quality"

# 可选外部能力：留空时服务端使用内置的确定性降级逻辑
LLM_API_BASE = os.getenv("DXA_LLM_API_BASE", "").rstrip("/")
LLM_API_KEY = os.getenv("DXA_LLM_API_KEY", "")
LLM_MODEL = os.getenv("DXA_LLM_MODEL", "gpt-4o-mini")
LLM_TIMEOUT = int(os.getenv("DXA_LLM_TIMEOUT", "20"))
LLM_RETRIES = int(os.getenv("DXA_LLM_RETRIES", "2"))

ASR_API_BASE = os.getenv("DXA_ASR_API_BASE", "").rstrip("/")
ASR_API_KEY = os.getenv("DXA_ASR_API_KEY", "")
ASR_MODEL = os.getenv("DXA_ASR_MODEL", "whisper-1")

TTS_API_BASE = os.getenv("DXA_TTS_API_BASE", "").rstrip("/")
TTS_API_KEY = os.getenv("DXA_TTS_API_KEY", "")
TTS_MODEL = os.getenv("DXA_TTS_MODEL", "")
TTS_VOICE = os.getenv("DXA_TTS_VOICE", "zh-CN-XiaoxiaoNeural")
# 未配置 TTS 供应商时是否使用内置 Edge 语音（免费、无需 Key，需能访问微软语音服务）
TTS_EDGE_FALLBACK = os.getenv("DXA_TTS_EDGE_FALLBACK", "1") != "0"

# 短信验证码：未接入真实短信网关时，只有显式开启 DXA_SMS_DEV_MODE=1 才会把验证码
# 写入服务端日志并随接口返回。默认关闭——否则任何人都能拿到验证码并冒用手机号登录。
# 仅供本机联调，公网部署务必保持关闭并配置真实短信网关。
SMS_PROVIDER = os.getenv("DXA_SMS_PROVIDER", "").rstrip("/")
SMS_API_KEY = os.getenv("DXA_SMS_API_KEY", "")
SMS_DEV_MODE = os.getenv("DXA_SMS_DEV_MODE", "0") == "1"
SMS_CODE_TTL = int(os.getenv("DXA_SMS_CODE_TTL", "300"))
# 生产默认禁止未知手机号自动注册，需先用账号密码注册并绑定手机号。
SMS_ALLOW_UNKNOWN = os.getenv("DXA_SMS_ALLOW_UNKNOWN", "0") == "1"
SMS_MAX_ATTEMPTS = int(os.getenv("DXA_SMS_MAX_ATTEMPTS", "5"))
SMS_ATTEMPT_WINDOW = int(os.getenv("DXA_SMS_ATTEMPT_WINDOW", "300"))
SMS_SEND_PER_HOUR = int(os.getenv("DXA_SMS_SEND_PER_HOUR", "10"))

# 本地唤醒词门控：开启后客户端只在本地命中唤醒词时上传音频做云端识别。
WAKE_WORD_LOCAL = os.getenv("DXA_WAKE_WORD_LOCAL", "1") != "0"

# 路况查询（可选，高德/百度等兼容 JSON 网关）；未配置时按规则给出提示
TRAFFIC_API = os.getenv("DXA_TRAFFIC_API", "").rstrip("/")
TRAFFIC_API_KEY = os.getenv("DXA_TRAFFIC_API_KEY", "")

CITY_TIMEZONES = {
    "北京": "Asia/Shanghai", "上海": "Asia/Shanghai", "广州": "Asia/Shanghai",
    "深圳": "Asia/Shanghai", "杭州": "Asia/Shanghai", "成都": "Asia/Shanghai",
    "武汉": "Asia/Shanghai", "西安": "Asia/Shanghai", "南京": "Asia/Shanghai",
    "重庆": "Asia/Shanghai", "天津": "Asia/Shanghai", "苏州": "Asia/Shanghai",
    "香港": "Asia/Hong_Kong", "澳门": "Asia/Macao", "台北": "Asia/Taipei",
    "东京": "Asia/Tokyo", "伦敦": "Europe/London", "纽约": "America/New_York",
}
DEFAULT_CITY = "北京"
DEFAULT_TIMEZONE = "Asia/Shanghai"

# 限行规则（演示用，按城市 + 星期几尾号；真实数据应以当地交管公告为准）
RESTRICTION_CITIES = {"北京", "天津", "成都", "西安", "郑州", "兰州", "太原", "石家庄"}
RESTRICTION_RULES = {
    "北京": {
        0: [1, 6], 1: [2, 7], 2: [3, 8], 3: [4, 9], 4: [5, 0],
    },
}

CHILD_BLOCK_WORDS = [
    "暴力", "赌博", "毒品", "色情", "自杀", "恐怖", "枪支", "诈骗",
]
