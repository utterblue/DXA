"""对已部署的飞牛实例做端到端冒烟（不污染现有账号，用完即删）。"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1].rstrip("/")
EXPECT_VERSION = os.getenv("DXA_EXPECT_VERSION", "1.5.0")
RESULTS: list[tuple[str, bool, object]] = []


def call(method, path, data=None, token=None, raw=False):
    url = BASE + urllib.parse.quote(path, safe="/?=&%:")
    headers = {}
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            p = r.read()
            return r.status, (p if raw else json.loads(p or b"null"))
    except urllib.error.HTTPError as e:
        p = e.read()
        try:
            return e.code, json.loads(p or b"null")
        except Exception:
            return e.code, p[:200]


def check(name, ok, extra=""):
    RESULTS.append((name, bool(ok), extra))
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(extra)) if extra != "" else ""), flush=True)


def main():
    status, page = call("GET", "/", raw=True)
    text = page.decode("utf-8", "replace") if isinstance(page, bytes) else ""
    check("控制台首页 200", status == 200 and "console.js" in text, status)
    for path in ("/assets/console.css", "/assets/console.js"):
        s, _b = call("GET", path, raw=True)
        check("静态资源 " + path, s == 200, s)
    s, hz = call("GET", "/healthz")
    check("healthz 版本 " + EXPECT_VERSION, s == 200 and hz.get("version") == EXPECT_VERSION, hz.get("version"))

    user = "vic_" + str(int(time.time()))[-8:]
    pw = "Vfy#2026abc"
    s, reg = call("POST", "/api/v1/auth/register", {"username": user, "password": pw, "confirm_password": pw})
    if not (s == 200 and reg.get("access_token")):
        check("注册临时账号", False, (s, reg))
        return
    check("注册临时账号", True, user)
    token = reg["access_token"]

    s, lg = call("POST", "/api/v1/auth/login", {"username": user, "password": pw})
    check("密码登录", s == 200 and lg.get("access_token"), s)
    s, prof = call("GET", "/api/v1/user/profile", token=token)
    check("读取资料", s == 200 and prof.get("username") == user, s)

    s, qr = call("GET", "/api/v1/device/qr", token=token)
    s2, au = call("POST", "/api/v1/device/auth", {"code": qr.get("code")}, token=token)
    check("二维码授权", s == 200 and s2 == 200 and au.get("authorized"), (s, s2))
    s, devs = call("GET", "/api/v1/device/list", token=token)
    demo_on = isinstance(devs, list) and any(d.get("source") == "demo" for d in devs)
    check("设备列表", s == 200 and isinstance(devs, list) and len(devs) >= 1,
          "%d 台（%s）" % (len(devs), "含演示" if demo_on else "仅真实设备"))

    if demo_on:
        s, c1 = call("POST", "/api/v1/device/control",
                     {"device_id": "ac-living", "action": "set", "value": 24}, token=token)
        check("空调设 24℃", s == 200 and c1.get("state", {}).get("temperature") == 24, s)
        s, c2 = call("POST", "/api/v1/device/control",
                     {"device_id": "light-living", "action": "set", "value": 55}, token=token)
        check("灯光亮度 55", s == 200 and c2.get("state", {}).get("brightness") == 55, s)
        s, _ = call("POST", "/api/v1/device/control",
                    {"device_id": "ac-living", "action": "set", "value": 45}, token=token)
        check("温度越界 400", s == 400, s)
    else:
        check("跳过演示设备控制（未开启演示设备）", True, "真实设备不做开关操作")

    s, st = call("GET", "/api/v1/device/status", token=token)
    check("设备状态汇总", s == 200 and st.get("total", 0) >= 1, st.get("total"))

    s, scenes = call("GET", "/api/v1/scenes", token=token)
    check("内置场景", s == 200 and len(scenes) >= 5, len(scenes) if isinstance(scenes, list) else scenes)
    if demo_on and isinstance(scenes, list) and scenes:
        s, ex = call("POST", "/api/v1/scenes/%s/execute" % scenes[0]["id"], token=token)
        check("执行内置场景", s == 200 and ex.get("executed"), s)
    else:
        check("跳过场景执行（场景内含演示设备）", True, "不操作真实设备")

    for t, label in (("现在几点", "时间"), ("今天天气怎么样", "天气"),
                     ("把客厅灯打开", "设备控制"), ("100 千米等于多少米", "单位换算")):
        s, a = call("POST", "/api/v1/assistant/query", {"text": t}, token=token)

    s, q1 = call("POST", "/api/v1/assistant/query", {"text": "把客厅灯调到 30%"}, token=token)
    cid = q1.get("conversation_id", "")
    s, q2 = call("POST", "/api/v1/assistant/query", {"text": "再调高一点", "conversation_id": cid}, token=token)
    if demo_on:
        check("多轮指代", s == 200 and q2.get("intent") == "device" and "40" in (q2.get("text") or ""),
              (q2.get("intent"), (q2.get("text") or "")[:26]))
    else:
        check("跳过多轮设备指代（无演示灯）", True, (q2.get("intent"), (q2.get("text") or "")[:26]))

    s, rem = call("POST", "/api/v1/reminders", {"text": "10 分钟后提醒我喝水"}, token=token)
    check("创建提醒", s == 200 and rem.get("id"), s)
    if rem.get("id"):
        s, _ = call("POST", "/api/v1/reminders/%s/snooze?minutes=5" % rem["id"], token=token)
        check("稍后提醒", s == 200, s)
    s, mem = call("POST", "/api/v1/memos", {"content": "部署验证用"}, token=token)
    check("创建备忘", s == 200 and mem.get("id"), s)
    s, md = call("POST", "/api/v1/media/state", {"action": "play"}, token=token)
    check("媒体播放", s == 200 and md.get("playing"), s)
    s, sk = call("POST", "/api/v1/skills", {"question": "早安", "answer": "早上好呀"}, token=token)
    check("自定义技能", s == 200 and sk.get("id"), s)
    s, sa = call("POST", "/api/v1/assistant/query", {"text": "早安"}, token=token)
    check("技能命中", s == 200 and sa.get("text") == "早上好呀", sa.get("text"))

    s, hist = call("GET", "/api/v1/history", token=token)
    check("指令历史", s == 200 and len(hist) >= 5, len(hist) if isinstance(hist, list) else s)
    s, csv = call("GET", "/api/v1/history/export", token=token, raw=True)
    check("历史导出 CSV", s == 200 and isinstance(csv, bytes) and len(csv) > 60, len(csv) if isinstance(csv, bytes) else s)
    s, stats = call("GET", "/api/v1/regions/stats")
    check("区划库完整", s == 200 and stats.get("districts", 0) >= 2800,
          "%s 省 / %s 区县" % (stats.get("provinces"), stats.get("districts")))
    s, search = call("GET", "/api/v1/regions/search?q=haidian&limit=10")
    check("拼音索引", s == 200 and any("海淀区" in i.get("label", "") for i in search.get("items", [])), s)
    s, prof = call("PUT", "/api/v1/user/profile", {"city_code": "110108"}, token=token)
    check("城市定位写入", s == 200 and prof.get("city_code") == "110108" and "海淀区" in (prof.get("city") or ""),
          prof.get("city"))
    s, weather = call("POST", "/api/v1/assistant/query", {"text": "今天天气怎么样"}, token=token)
    check("天气与定位一致", s == 200 and "海淀区" in (weather.get("text") or ""),
          (weather.get("text") or "")[:30] if s == 200 else s)
    air = ((weather.get("result") or {}).get("air") or {}) if s == 200 else {}
    if air.get("pm25") is not None:
        check("天气播报含 PM2.5", "PM2.5" in (weather.get("text") or ""),
              (weather.get("text") or "")[-40:])

    s, vc = call("GET", "/api/v1/voice/capabilities", token=token)
    check("语音能力", s == 200 and "tts" in vc, vc)
    s, wav = call("GET", "/api/v1/voice/synthesize?text=" + urllib.parse.quote("部署完成"), token=token, raw=True)
    check("TTS 合成", s == 200 and isinstance(wav, bytes) and len(wav) > 1000, len(wav) if isinstance(wav, bytes) else s)

    s, _ = call("DELETE", "/api/v1/user/account", token=token)
    check("清理临时账号", s == 200, s)
    s, _ = call("POST", "/api/v1/assistant/query", {"text": "现在几点"}, token=token)
    check("注销后令牌失效", s in (401, 403), s)

    ok = sum(1 for _n, o, _e in RESULTS if o)
    print("\n%d/%d passed" % (ok, len(RESULTS)))
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
