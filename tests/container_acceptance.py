"""容器/发布版服务端全链路验收脚本。

用法：
    python tests/container_acceptance.py [http://127.0.0.1:8000]

要求目标实例使用干净数据目录（首个注册账号即管理员）。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXPECT_VERSION = os.getenv("DXA_EXPECT_VERSION", "1.6.0")
RESULTS: list[tuple[str, bool, object]] = []


def call(method: str, path: str, data=None, token: str | None = None, raw: bool = False):
    url = BASE + urllib.parse.quote(path, safe="/?=&%:")
    headers = {}
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = response.read()
            return response.status, (payload if raw else json.loads(payload or b"null"))
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            return exc.code, json.loads(payload or b"null")
        except Exception:  # noqa: BLE001
            return exc.code, payload[:200]


def check(name: str, ok: bool, extra: object = "") -> None:
    RESULTS.append((name, bool(ok), extra))
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(extra)) if extra != "" else ""))


def main() -> int:
    status, page = call("GET", "/", raw=True)
    html = page.decode("utf-8", "ignore") if isinstance(page, bytes) else str(page)
    check("控制台首页 200", status == 200, status)
    for text in ("手机验证码", "confirmPassword", "资料配置", "设备管理", "系统运维"):
        check("首页包含 " + text, text in html)
    status, css = call("GET", "/assets/console.css", raw=True)
    check("样式 200", status == 200 and b".device-card" in css, "%d bytes" % len(css))
    status, js = call("GET", "/assets/console.js", raw=True)
    check("脚本 200", status == 200 and b"assistant/query" in js, "%d bytes" % len(js))
    status, health = call("GET", "/healthz")
    check("healthz", status == 200 and health.get("version") == EXPECT_VERSION, health.get("version"))

    username = "acc_" + str(int(time.time()))[-8:]
    password = "Test#2024"
    status, reg = call("POST", "/api/v1/auth/register",
                       {"username": username, "password": password, "confirm_password": password})
    check("注册", status == 200 and "access_token" in reg, status)
    token = reg.get("access_token", "")
    refresh = reg.get("refresh_token", "")

    status, ref = call("POST", "/api/v1/auth/refresh", {"refresh_token": refresh})
    check("刷新轮换", status == 200 and ref.get("access_token"), status)
    token = ref.get("access_token", token)

    status, prof = call("GET", "/api/v1/user/profile", token=token)
    check("资料读取", status == 200 and prof.get("username") == username, prof.get("username"))
    status, stats = call("GET", "/api/v1/regions/stats")
    check("区划库规模", status == 200 and stats.get("districts", 0) >= 2800,
          "%s 省 / %s 市 / %s 区县" % (stats.get("provinces"), stats.get("cities"), stats.get("districts")))
    status, found = call("GET", "/api/v1/regions/search?q=xihu&limit=20")
    check("拼音索引", status == 200 and any("西湖区" in i.get("label", "") for i in found.get("items", [])),
          len(found.get("items", [])) if isinstance(found, dict) else found)
    status, resolved = call("GET", "/api/v1/regions/resolve?code=330106")
    check("区划解析", status == 200 and resolved.get("item", {}).get("district") == "西湖区",
          resolved.get("item", {}).get("label"))

    status, upd = call("PUT", "/api/v1/user/profile",
                       {"city_code": "330106", "wake_word": "小爱同学", "dnd_start": "23:00",
                        "dnd_end": "07:00"}, token=token)
    check("资料保存（省市区）",
          status == 200 and upd.get("city_code") == "330106" and "西湖区" in upd.get("city", ""),
          upd.get("city"))
    status, bad_city = call("PUT", "/api/v1/user/profile", {"city_code": "000000"}, token=token)
    check("非法区划被拒", status == 400, status)

    status, sms = call("POST", "/api/v1/auth/sms/send", {"phone": "13800138000"})
    if status == 200 and sms.get("dev_code"):
        check("短信发送（开发模式）", True, sms.get("dev_code"))
        status, _ = call("POST", "/api/v1/auth/sms/login",
                         {"phone": "13800138000", "code": sms.get("dev_code")})
        check("短信登录（开发模式）", status == 200, status)
    else:
        # 1.6.0 起开发模式默认关闭：未接网关时应拒绝而不是把验证码返回给调用方
        check("短信开发模式默认关闭", status == 503, status)
        check("验证码不外泄", "dev_code" not in (sms or {}), list((sms or {}).keys()))

    status, caps = call("GET", "/api/v1/admin/capabilities", token=token)
    check("能力自检", status == 200 and caps.get("version") == EXPECT_VERSION, caps.get("admin"))

    status, qr = call("GET", "/api/v1/device/qr", token=token)
    check("授权码", status == 200 and qr.get("code", "").startswith("DXA-"), qr.get("code"))
    status, auth = call("POST", "/api/v1/device/auth", {"code": qr.get("code")}, token=token)
    check("设备绑定", status == 200 and auth.get("authorized"), len(auth.get("devices", [])))

    status, devices = call("GET", "/api/v1/device/list", token=token)
    check("设备列表", status == 200 and len(devices) >= 8, len(devices) if isinstance(devices, list) else devices)
    status, ctl = call("POST", "/api/v1/device/control",
                       {"device_id": "ac-living", "action": "set", "value": 24}, token=token)
    check("空调 24℃", status == 200 and ctl.get("state", {}).get("temperature") == 24, status)
    status, ctl2 = call("POST", "/api/v1/device/control",
                        {"device_id": "light-living", "action": "set", "value": 60}, token=token)
    check("灯光亮度 60", status == 200 and ctl2.get("state", {}).get("brightness") == 60, status)
    status, _ = call("POST", "/api/v1/device/control",
                     {"device_id": "ac-living", "action": "set", "value": 45}, token=token)
    check("温度越界 400", status == 400, status)
    status, overview_devices = call("GET", "/api/v1/device/status", token=token)
    check("设备状态汇总", status == 200 and overview_devices.get("total", 0) >= 8,
          "%s/%s" % (overview_devices.get("online"), overview_devices.get("total")))

    status, scenes = call("GET", "/api/v1/scenes", token=token)
    check("场景列表", status == 200 and len(scenes) >= 5, len(scenes) if isinstance(scenes, list) else scenes)
    if isinstance(scenes, list) and scenes:
        status, executed = call("POST", "/api/v1/scenes/%s/execute" % scenes[0]["id"], token=token)
        check("场景执行", status == 200 and executed.get("executed", 0) > 0,
              executed.get("message") if status == 200 else executed)
        status, _ = call("DELETE", "/api/v1/scenes/%s" % scenes[0]["id"], token=token)
        check("内置场景只读", status == 400, status)
    status, scene = call("POST", "/api/v1/scenes",
                         {"name": "验收场景", "actions": [{"device_id": "light-living", "action": "on"}]},
                         token=token)
    check("新建场景", status == 200 and scene.get("id"), status)
    if scene.get("id"):
        call("DELETE", "/api/v1/scenes/%s" % scene["id"], token=token)

    cases = [("现在几点了", "time"), ("今天天气怎么样", "weather"), ("把客厅灯打开", "device"),
             ("算一下 12*8+6", "calculate"), ("播放音乐", "media"),
             ("明天早上 7 点提醒我开会", "reminder"), ("今天有什么安排", "calendar")]
    for text, intent in cases:
        status, answer = call("POST", "/api/v1/assistant/query", {"text": text}, token=token)
        check("问答 " + text,
              status == 200 and answer.get("intent") == intent and bool(answer.get("text")),
              (answer.get("intent"), (answer.get("text") or "")[:18]) if status == 200 else status)

    status, weather = call("POST", "/api/v1/assistant/query", {"text": "今天天气怎么样"}, token=token)
    check("天气按区县定位", status == 200 and "西湖区" in (weather.get("text") or ""),
          (weather.get("text") or "")[:34])
    air = ((weather.get("result") or {}).get("air") or {}) if status == 200 else {}
    if air.get("pm25") is not None:
        check("天气播报含 PM2.5", "PM2.5" in (weather.get("text") or ""),
              (weather.get("text") or "")[-46:])
    else:
        check("天气播报含 PM2.5（空气接口不可用时跳过）", True, "air unavailable")

    status, first = call("POST", "/api/v1/assistant/query", {"text": "把客厅灯调到 30%"}, token=token)
    conversation = first.get("conversation_id", "")
    status, second = call("POST", "/api/v1/assistant/query",
                          {"text": "再调高一点", "conversation_id": conversation}, token=token)
    check("多轮指代", status == 200 and second.get("intent") == "device" and "40" in (second.get("text") or ""),
          (second.get("text") or "")[:24])

    if first.get("log_id"):
        status, _ = call("POST", "/api/v1/assistant/feedback",
                         {"log_id": first["log_id"], "helpful": True}, token=token)
        check("回答反馈", status == 200, status)

    status, reminder = call("POST", "/api/v1/reminders", {"text": "10 分钟后提醒我喝水"}, token=token)
    check("新建提醒", status == 200 and reminder.get("id"), reminder.get("due_at"))
    status, reminders = call("GET", "/api/v1/reminders", token=token)
    check("提醒列表", status == 200 and len(reminders) >= 1, len(reminders) if isinstance(reminders, list) else reminders)
    if reminder.get("id"):
        status, _ = call("POST", "/api/v1/reminders/%s/snooze?minutes=5" % reminder["id"], token=token)
        check("稍后提醒", status == 200, status)
        call("DELETE", "/api/v1/reminders/%s" % reminder["id"], token=token)

    status, memo = call("POST", "/api/v1/memos", {"content": "买牛奶"}, token=token)
    check("新建备忘", status == 200 and memo.get("id"), status)
    status, memos = call("GET", "/api/v1/memos", token=token)
    check("备忘列表", status == 200 and len(memos) >= 1, len(memos) if isinstance(memos, list) else memos)

    status, media = call("POST", "/api/v1/media/state", {"action": "play"}, token=token)
    check("媒体播放", status == 200 and media.get("playing"), status)
    status, skill = call("POST", "/api/v1/skills", {"question": "早安", "answer": "早上好呀"}, token=token)
    check("创建技能", status == 200 and skill.get("id"), status)
    status, skill_answer = call("POST", "/api/v1/assistant/query", {"text": "早安"}, token=token)
    check("技能命中", status == 200 and skill_answer.get("text") == "早上好呀", skill_answer.get("text"))

    status, voice_caps = call("GET", "/api/v1/voice/capabilities", token=token)
    check("语音能力", status == 200 and "tts" in voice_caps, voice_caps)
    sstatus = call("GET", "/api/v1/voice/synthesize?text=" +
                   urllib.parse.quote("你好，欢迎使用小爱桌面助手"), token=token, raw=True)
    check("语音合成", sstatus[0] == 200 and len(sstatus[1]) > 1000, "%d bytes" % len(sstatus[1]))
    status, stream = call("GET", "/api/v1/voice/stream?text=" + urllib.parse.quote("你好。再见！"), token=token)
    check("分段语音", status == 200 and len(stream.get("segments", [])) >= 2, len(stream.get("segments", [])))

    status, history = call("GET", "/api/v1/history?keyword=" + urllib.parse.quote("天气"), token=token)
    check("历史检索", status == 200 and len(history) >= 1, len(history) if isinstance(history, list) else history)
    status, csv_data = call("GET", "/api/v1/history/export", token=token, raw=True)
    check("历史导出", status == 200 and len(csv_data) > 50, "%d bytes" % len(csv_data))
    status, stats = call("GET", "/api/v1/user/stats", token=token)
    check("个人统计", status == 200 and stats.get("commands", 0) > 0, stats.get("commands"))

    status, ops_overview = call("GET", "/api/v1/admin/overview", token=token)
    check("运维总览", status == 200 and "p95_latency_ms" in ops_overview, ops_overview.get("p95_latency_ms"))
    status, logs = call("GET", "/api/v1/admin/logs", token=token)
    check("运维日志", status == 200 and len(logs) > 0, len(logs) if isinstance(logs, list) else logs)
    mstatus, metrics = call("GET", "/api/v1/admin/metrics", token=token, raw=True)
    check("监控指标", mstatus == 200 and b"dxa_" in metrics,
          metrics.splitlines()[0][:32] if isinstance(metrics, bytes) else metrics)
    status, alerts = call("GET", "/api/v1/admin/alerts", token=token)
    check("告警列表", status == 200 and isinstance(alerts, list), len(alerts) if isinstance(alerts, list) else status)

    status, _ = call("GET", "/api/v1/device/list")
    check("未登录 401", status == 401, status)
    status, _ = call("GET", "/api/v1/nonexistent", token=token)
    check("未知路径 404", status == 404, status)
    status, _ = call("DELETE", "/api/v1/history", token=token)
    check("清空历史", status == 200, status)
    status, _ = call("DELETE", "/api/v1/user/account", token=token)
    check("注销账号", status == 200, status)
    status, _ = call("GET", "/api/v1/user/profile", token=token)
    check("注销后令牌失效", status == 401, status)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print("\n===== %d/%d passed =====" % (passed, len(RESULTS)))
    if passed != len(RESULTS):
        print("FAILED:", [name for name, ok, _ in RESULTS if not ok])
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
