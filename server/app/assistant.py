"""问答与指令执行引擎：意图、上下文、设备/场景/提醒/备忘/媒体的业务编排。"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any, Optional

from . import config, devices, services
from .db import get_conn, now_iso

MAX_HISTORY = 8

FALLBACK_QA = (
    "我收到你的问题：“{text}”。当前服务端还没有配置大模型 API，"
    "我只能按内置规则回答时间、天气、计算、设备控制和提醒这类指令。"
    "在服务端设置 DXA_LLM_API_BASE 与 DXA_LLM_API_KEY 后，就能进行开放问答。"
)

DEVICE_HINTS = ("它", "这个", "那个", "再", "继续", "刚才", "调高", "调低",
                "调到", "调成", "设为", "设置", "温度", "亮度", "音量", "打开", "关闭")


def _last_device_from_history(history: list[dict], user_id: str = "") -> Optional[str]:
    for item in reversed(history or []):
        if item.get("role") != "user":
            continue
        parsed = devices.parse_device_command(str(item.get("content", "")), user_id)
        if parsed:
            return parsed["device_id"]
    return None


def _contextual_text(text: str, history: list[dict], user_id: str = "") -> str:
    """简单指代消解：把“它/再调高一点”补全为上一轮的设备指令。"""
    if not history or not any(word in text for word in DEVICE_HINTS):
        return text
    device_id = _last_device_from_history(history, user_id)
    if not device_id:
        return text
    name = (devices.find_device(device_id) or {}).get("name", "")
    if not name or name in text:
        return text
    return f"{name}{text}"


def _suggestions(intent: str, city: str) -> list[str]:
    base = [
        "现在几点了",
        f"{city}今天天气怎么样",
        "把客厅空调调到 26 度",
        "设置 7 点闹钟",
    ]
    extra = {
        "device": ["打开客厅主灯", "关闭扫地机器人", "空调调到 24 度"],
        "weather": [f"{city}明天天气", "空气质量怎么样", "出门要带伞吗"],
        "reminder": ["10 分钟后提醒我喝水", "设置明天 8 点闹钟", "取消所有提醒"],
        "media": ["播放音乐", "下一首", "音量调到 40"],
        "memo": ["记一下：明天交报告", "我的待办有哪些"],
        "scene": ["回家模式", "睡眠模式", "离家模式"],
    }.get(intent, [])
    result = extra + base
    seen: list[str] = []
    for item in result:
        if item not in seen:
            seen.append(item)
    return seen[:4]


# --------------------------------------------------------------------------
# 提醒与备忘
# --------------------------------------------------------------------------

def create_reminder(user_id: str, text: str, due: datetime, kind: str = "reminder") -> dict:
    reminder_id = uuid.uuid4().hex
    content = text
    for prefix in ("提醒我", "提醒", "设置", "定个", "定一个", "闹钟", "倒计时"):
        content = content.replace(prefix, "")
    content = content.strip("，。 ,.")
    if not content:
        content = "时间到了"
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO reminders (id,user_id,kind,text,due_at,repeat_rule,status,created_at,fired_at) "
            "VALUES (?,?,?,?,?,?,'pending',?,'')",
            (reminder_id, user_id, kind, content[:300],
             due.isoformat(timespec="seconds"), "", now_iso()),
        )
    return {
        "id": reminder_id, "text": content, "kind": kind,
        "due_at": due.isoformat(timespec="seconds"),
        "due_text": due.strftime("%m月%d日 %H:%M"),
    }


def create_memo(user_id: str, content: str) -> dict:
    memo_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO memos (id,user_id,content,due_at,done,created_at) VALUES (?,?,?,'',0,?)",
            (memo_id, user_id, content[:1000], now_iso()),
        )
    return {"id": memo_id, "content": content[:1000], "done": False}


def clear_reminders(user_id: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM reminders WHERE user_id=? AND status='pending'", (user_id,)
        )
        return cur.rowcount


# --------------------------------------------------------------------------
# 媒体指令
# --------------------------------------------------------------------------

def parse_media_command(text: str) -> dict:
    volume = re.search(r"音量\s*(?:调到|设为|调成|开到|到)?\s*(\d+)", text)
    if volume:
        return {"action": "volume", "value": int(volume.group(1))}
    if re.search(r"(下一首|切歌|换一首|下一曲)", text):
        return {"action": "next"}
    if re.search(r"(上一首|上一曲)", text):
        return {"action": "prev"}
    if re.search(r"(暂停|停止播放|别放了|关掉音乐)", text):
        return {"action": "pause"}
    if re.search(r"(继续播放|接着放|恢复播放|播放音乐|放首歌|播放)", text):
        return {"action": "play"}
    if re.search(r"(随机|单曲循环|循环播放)", text):
        return {"action": "mode", "value": "循环" if "循环" in text else "随机"}
    return {"action": "play"}


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------

def _adjust_relative(user_id: str, parsed: dict, text: str) -> dict:
    """把“再调高一点/调低一些”换算成具体数值，避免只识别到设备却不知道调多少。"""
    if parsed.get("action") != "set" or parsed.get("value") is not None:
        return parsed
    if not re.search(r"(调高|调低|高一点|低一点|高一些|低一些|大一点|小一点|大声点|小声点|再高|再低)", text):
        return parsed
    state = next((d["state"] for d in devices.get_devices(user_id) if d["id"] == parsed["device_id"]), {})
    up = bool(re.search(r"(调高|高一点|高一些|大一点|大声点|再高)", text))
    for key, delta, low, high in (("temperature", 1, 16, 32), ("brightness", 10, 1, 100), ("volume", 10, 0, 100)):
        if state.get(key) is not None:
            base = int(state[key])
            value = max(low, min(high, base + (delta if up else -delta)))
            return dict(parsed, value=value)
    return parsed


def answer(user: dict, text: str, history: list[dict] | None = None) -> dict:
    text = (text or "").strip()
    history = (history or [])[-MAX_HISTORY:]
    city = user.get("city") or config.DEFAULT_CITY
    city_code = user.get("city_code") or ""
    child_mode = bool(user.get("child_mode"))

    if child_mode:
        blocked = services.child_mode_blocked(text)
        if blocked:
            return {
                "answer": "这个问题不太适合现在聊，我们换个话题吧，比如让我给你讲个成语故事？",
                "intent": "qa", "result": {"blocked": True, "word": blocked},
                "actions": [], "media_action": None, "reminder": None, "memo": None,
                "suggestions": ["讲个成语故事", "今天天气怎么样", "背一首古诗"],
                "child_mode": True,
            }

    intent = services.detect_intent(text)
    result: dict[str, Any] = {}
    actions: list[dict] = []
    media_action: Optional[dict] = None
    reminder: Optional[dict] = None
    memo: Optional[dict] = None

    if intent == "time":
        data = services.get_time(city, city_code)
        answer_text = f"{data['date']} {data['time']}，{data['weekday']}。"
        result = data
    elif intent == "calendar":
        data = services.get_calendar(city, city_code)
        answer_text = f"今天是{data['date']}，{data['weekday']}"
        if data["holiday"]:
            answer_text += f"，是{data['holiday']}"
        if data["days_to_weekend"] == 0:
            answer_text += "，今天是周末。"
        else:
            answer_text += f"，距离周末还有 {data['days_to_weekend']} 天。"
        result = data
    elif intent == "weather":
        days = 3 if re.search(r"(明天|后天|三天|未来)", text) else 1
        data = services.get_weather(city, days=days, code=city_code)
        result = data
        if data.get("temperature") is None:
            answer_text = f"暂时无法获取{data.get('city') or city}天气：{data.get('error', '服务不可用')}。"
        else:
            answer_text = (
                f"{data.get('city') or city}现在{data['description']}，{data['temperature']}℃，"
                f"体感{data.get('feels_like', data['temperature'])}℃，"
                f"湿度{data['humidity']}%，今天 {data['low']}~{data['high']}℃。"
            )
            if data.get("rain_probability") is not None and data["rain_probability"] >= 50:
                answer_text += f"降水概率 {data['rain_probability']}%，出门记得带伞。"
            air = data.get("air") or {}
            air_parts = []
            if air.get("level"):
                air_parts.append(f"空气质量{air['level']}")
            if air.get("aqi") is not None:
                air_parts.append(f"AQI {air['aqi']}")
            pm25 = air.get("pm25")
            if pm25 is not None:
                try:
                    air_parts.append(f"PM2.5 {round(float(pm25))} 微克每立方米")
                except (TypeError, ValueError):
                    pass
            if air_parts:
                answer_text += "，".join(air_parts) + "。"
            if days > 1 and data.get("forecast"):
                parts = []
                for item in data["forecast"][1:days]:
                    parts.append(f"{item['date'][5:]} {item['description']} {item['low']}~{item['high']}℃")
                if parts:
                    answer_text += " 未来：" + "；".join(parts) + "。"
    elif intent == "calculate":
        answer_text = services.calculate(text)
    elif intent == "convert":
        converted = services.convert_units(text)
        if converted:
            answer_text = converted["text"] + "。"
            result = converted
        else:
            if re.search(r"(美元|人民币|欧元|日元|港币|港元|英镑|韩元|汇率|美金)", text):
                answer_text = ("货币换算需要接入实时汇率数据源（DXA_FX_API），当前版本支持长度、重量、"
                               "温度、面积、体积、速度和存储单位换算。")
            else:
                answer_text = "我没听清要换算的单位，可以说“100 千米换算成米”或“30 摄氏度换算成华氏度”。"
    elif intent == "translate":
        llm = services.call_llm(text, history, child_mode)
        answer_text = llm or "翻译需要服务端配置大模型 API，配置后我就能中英互译了。"
        result = {"provider": "llm" if llm else "fallback"}
    elif intent == "scene":
        scene = None
        for candidate in devices.get_scenes(user["id"]):
            if candidate["name"] in text or candidate["name"].replace("模式", "") in text:
                scene = candidate
                break
        if not scene:
            answer_text = "我没有找到这个场景，可以在设备页里创建自定义场景。"
        else:
            actions = scene["actions"]
            answer_text = f"正在执行{scene['name']}，联动 {len(actions)} 个设备。"
            result = {"scene": scene["name"], "actions": actions}
    elif intent == "device_status":
        all_devices = devices.get_devices(user["id"])
        device_id = next(
            (d["id"] for d in all_devices
             if d.get("name") and d["name"] in text
             and (d.get("authorized", True) or d.get("source") == "ha")),
            None,
        ) or devices._match_device(text, user["id"])
        if device_id:
            item = next((d for d in all_devices if d["id"] == device_id), {})
            state = item.get("state", {})
            answer_text = devices.describe_device(device_id, state, item) + "。"
            result = {"device_id": device_id, "state": state, "source": item.get("source", "demo")}
        else:
            parts = [devices.describe_device(d["id"], d["state"], d) for d in all_devices]
            answer_text = "；".join(parts) + "。" if parts else "当前还没有接入任何设备。"
            result = {"devices": len(all_devices)}
    elif intent == "device":
        resolved = _contextual_text(text, history, user["id"])
        parsed = devices.parse_device_command(resolved, user["id"])
        if not parsed:
            answer_text = "我没有听清要控制哪个设备，可以说“打开客厅主灯”或“空调调到 26 度”。"
        else:
            parsed = _adjust_relative(user["id"], parsed, resolved)
            outcome = devices.control_device(user["id"], parsed["device_id"], parsed["action"], parsed["value"])
            if outcome["ok"]:
                item = devices.find_device(parsed["device_id"]) or {}
                answer_text = devices.describe_device(parsed["device_id"], outcome["state"], item) + "，已执行。"
                actions = [{"device_id": parsed["device_id"], "action": parsed["action"],
                            "value": parsed["value"]}]
            else:
                answer_text = outcome["message"] + "。"
            result = outcome
    elif intent == "reminder":
        if re.search(r"(取消|删除).*(提醒|闹钟)", text):
            deleted = clear_reminders(user["id"])
            answer_text = f"已取消 {deleted} 个待触发的提醒。" if deleted else "当前没有待触发的提醒。"
            result = {"deleted": deleted}
        else:
            due = services.parse_due_time(text, city, city_code)
            if not due:
                answer_text = "请告诉我提醒时间，例如“10 分钟后提醒我喝水”或“设置明天 7 点半闹钟”。"
                result = {"parsed": False}
            else:
                kind = "countdown" if re.search(r"(分钟|秒|小时)\s*(?:后|之后)", text) else "reminder"
                reminder = create_reminder(user["id"], text, due, kind=kind)
                answer_text = f"好的，{reminder['due_text']} 我会提醒你：{reminder['text']}。"
                result = reminder
    elif intent == "memo":
        if re.search(r"(我的|有哪些|查看|看看).*(备忘|待办|日程)", text):
            with get_conn() as conn:
                rows = conn.execute(
                    "SELECT id,content,done FROM memos WHERE user_id=? AND done=0 ORDER BY created_at DESC LIMIT 10",
                    (user["id"],),
                ).fetchall()
            if rows:
                items = "；".join(f"{i+1}. {r['content']}" for i, r in enumerate(rows))
                answer_text = f"你有 {len(rows)} 条待办：{items}。"
            else:
                answer_text = "目前没有待办事项。"
            result = {"count": len(rows)}
        else:
            content = re.sub(r"^(帮我)?(记一下|记一笔|备忘|记录)[:：，,]?", "", text).strip()
            if len(content) < 2:
                answer_text = "要记什么呢？可以说“记一下：明天下午交报告”。"
            else:
                memo = create_memo(user["id"], content)
                answer_text = f"已记下：{content}。"
                result = memo
    elif intent == "media":
        media_action = parse_media_command(text)
        labels = {"play": "播放", "pause": "暂停", "next": "下一首", "prev": "上一首",
                  "volume": f"音量 {media_action.get('value')}", "mode": "播放模式"}
        answer_text = f"好的，{labels.get(media_action['action'], '播放控制')}。"
        result = {"media_action": media_action}
    elif intent == "traffic":
        road = re.search(r"(?:去|到|往)([\u4e00-\u9fa5A-Za-z0-9]{2,12})", text)
        data = services.get_traffic(city, road.group(1) if road else "", code=city_code)
        if data.get("source") == "provider":
            answer_text = f"{city}{data.get('road', '')}路况数据已获取：{json.dumps(data['data'], ensure_ascii=False)[:200]}"
        else:
            answer_text = f"{city}当前路况：{data.get('level', '未知')}。{data.get('hint', '')}"
        result = data
    elif intent == "restriction":
        plate = re.search(r"([京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-HJ-NP-Z][A-HJ-NP-Z0-9]{4,5})", text)
        data = services.get_restriction(city, plate.group(1) if plate else "", code=city_code)
        answer_text = data["text"]
        result = data
    elif intent == "find_phone":
        data = services.find_phone(text)
        answer_text = data["text"]
        result = data
    elif intent == "encyclopedia":
        llm = services.call_llm(text, history, child_mode)
        answer_text = llm or FALLBACK_QA.format(text=text)
        result = {"provider": "llm" if llm else "fallback"}
    else:
        llm = services.call_llm(text, history, child_mode)
        answer_text = llm or FALLBACK_QA.format(text=text)
        result = {"provider": "llm" if llm else "fallback"}

    return {
        "answer": answer_text, "intent": intent, "result": result,
        "actions": actions, "media_action": media_action,
        "reminder": reminder, "memo": memo,
        "suggestions": _suggestions(intent, city),
        "child_mode": child_mode,
    }


def _normalize_skill_text(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’]+", "", (text or "").strip()).lower()


def match_custom_skill(user_id: str, text: str) -> Optional[str]:
    """规范化 + 关键词/模糊命中；只在高度相似时命中，避免误伤内置意图。

    优先级：自定义技能 > 内置意图（由 routers/assistant.py 保证）。
    """
    import difflib

    query = _normalize_skill_text(text)
    if len(query) < 2:
        return None
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT question,answer FROM custom_skills WHERE user_id=? AND enabled=1 "
            "ORDER BY created_at DESC", (user_id,),
        ).fetchall()
    best: tuple[float, str] = (0.0, "")
    for row in rows:
        question = _normalize_skill_text(row["question"])
        if not question:
            continue
        if query == question:
            return row["answer"]
        # 关键词完全包含（至少 4 字）才算命中，短问题只走高相似度。
        contained = (len(question) >= 4 and question in query) or \
                    (len(query) >= 4 and query in question)
        ratio = difflib.SequenceMatcher(None, query, question).ratio()
        score = 1.0 if contained else ratio
        if score > best[0]:
            best = (score, row["answer"])
    threshold = 0.86 if len(query) >= 4 else 0.95
    return best[1] if best[0] >= threshold else None
