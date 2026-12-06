"""用最小 CDP 客户端验证 Web 控制台的城市选择对话框（省/市/县区 + 拼音索引）。

用法： python tests/ui_city_check.py [http://127.0.0.1:8037]
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nas_ui_check as cdp  # 复用最小 CDP 客户端

OUT = r"C:\Users\utter\AppData\Local\Temp\dxa-city-shot"
EDGE = cdp.EDGE
DPORT = 9338


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    user = "city_" + str(int(time.time()))[-8:]
    pw = "City#2026abc"
    reg = cdp.api("/api/v1/auth/register",
                  {"username": user, "password": pw, "confirm_password": pw})
    tok = reg["access_token"]
    print("临时账号:", user)

    profile_dir = os.path.join(OUT, "profile")
    proc = cdp.subprocess.Popen(
        [EDGE, "--headless=new", "--disable-gpu", "--no-sandbox",
         f"--remote-debugging-port={DPORT}", f"--user-data-dir={profile_dir}",
         "--window-size=1440,960", "about:blank"],
        stdout=cdp.subprocess.DEVNULL, stderr=cdp.subprocess.DEVNULL)
    ok = True
    try:
        for _ in range(40):
            time.sleep(0.5)
            try:
                cdp.DPORT = DPORT
                cdp.http("/json/version")
                break
            except Exception:  # noqa: BLE001
                continue
        else:
            raise RuntimeError("Edge 未就绪")

        tabs = cdp.http("/json/list")
        page = next(t for t in tabs if t["type"] == "page")
        ws = cdp.WS(page["webSocketDebuggerUrl"])
        ws.call(1, "Page.enable")
        ws.call(2, "Runtime.enable")
        ws.call(3, "Page.navigate", {"url": cdp.BASE + "/"})
        time.sleep(3)
        js = (f"localStorage.setItem('dxa_token', {json.dumps(tok)});"
              "localStorage.setItem('dxa_refresh','');"
              f"localStorage.setItem('dxa_user', {json.dumps(user)}); location.reload(); 'ok'")
        ws.call(4, "Runtime.evaluate", {"expression": js})
        time.sleep(4.5)

        ws.call(5, "Runtime.evaluate", {
            "expression": "document.querySelector('#nav .nav-item[data-view=profile]').click()"})
        time.sleep(2.5)
        ws.call(6, "Runtime.evaluate", {"expression": "document.getElementById('pfCityBtn').click()"})
        time.sleep(1.5)

        state = ws.call(7, "Runtime.evaluate", {
            "expression": "JSON.stringify({open:!document.getElementById('cityModal').classList.contains('hidden'),"
                          "provinces:document.getElementById('cityProvince').options.length,"
                          "cities:document.getElementById('cityCity').options.length,"
                          "districts:document.getElementById('cityDistrict').options.length,"
                          "preview:document.getElementById('cityPreview').innerText})",
            "returnByValue": True})
        info = json.loads(state["result"]["result"]["value"])
        print("对话框:", info)
        if not info["open"] or info["provinces"] < 30:
            ok = False

        shot = ws.call(8, "Page.captureScreenshot", {"format": "png"})
        picker_png = os.path.join(OUT, "city-picker.png")
        with open(picker_png, "wb") as f:
            f.write(cdp.base64.b64decode(shot["result"]["data"]))
        print("截图:", picker_png)

        # 拼音快速索引
        ws.call(9, "Runtime.evaluate", {
            "expression": "var e=document.getElementById('citySearch');e.focus();"
                          "e.value='haidian';e.dispatchEvent(new Event('input',{bubbles:true}));'ok'"})
        time.sleep(2.0)
        found = ws.call(10, "Runtime.evaluate", {
            "expression": "JSON.stringify({count:document.querySelectorAll('#cityResults .search-item[data-code]').length,"
                          "text:document.getElementById('cityResults').innerText.slice(0,80)})",
            "returnByValue": True})
        result = json.loads(found["result"]["result"]["value"])
        print("索引结果:", result)
        if result["count"] < 1 or "海淀" not in result["text"]:
            ok = False

        shot2 = ws.call(11, "Page.captureScreenshot", {"format": "png"})
        search_png = os.path.join(OUT, "city-search.png")
        with open(search_png, "wb") as f:
            f.write(cdp.base64.b64decode(shot2["result"]["data"]))
        print("截图2:", search_png)

        # 选中第一个结果并确定
        ws.call(12, "Runtime.evaluate", {
            "expression": "document.querySelector('#cityResults .search-item[data-code]').click();'ok'"})
        time.sleep(0.8)
        chosen = ws.call(13, "Runtime.evaluate", {
            "expression": "JSON.stringify({preview:document.getElementById('cityPreview').innerText,"
                          "disabled:document.getElementById('cityConfirm').disabled,"
                          "districts:document.getElementById('cityDistrict').options.length})",
            "returnByValue": True})
        picked = json.loads(chosen["result"]["result"]["value"])
        print("选中:", picked)
        if picked["disabled"] or "海淀" not in picked["preview"]:
            ok = False

        ws.call(14, "Runtime.evaluate", {"expression": "document.getElementById('cityConfirm').click()"})
        time.sleep(0.8)
        ws.call(15, "Runtime.evaluate", {
            "expression": "document.getElementById('profileForm').requestSubmit()"})
        time.sleep(2.5)
        msg = ws.call(16, "Runtime.evaluate", {
            "expression": "document.getElementById('profileMsg').innerText", "returnByValue": True})
        print("保存结果:", msg["result"]["result"]["value"])

        profile = cdp.api("/api/v1/user/profile", method="GET", token=tok)
        print("服务端资料:", profile.get("city"), profile.get("city_code"))
        if profile.get("city_code") != "110108" or "海淀区" not in (profile.get("city") or ""):
            ok = False

        shot3 = ws.call(17, "Page.captureScreenshot", {"format": "png"})
        final_png = os.path.join(OUT, "city-saved.png")
        with open(final_png, "wb") as f:
            f.write(cdp.base64.b64decode(shot3["result"]["data"]))
        print("截图3:", final_png)
    finally:
        proc.kill()
        try:
            cdp.api("/api/v1/user/account", method="DELETE", token=tok)
            print("临时账号已删除")
        except Exception as exc:  # noqa: BLE001
            print("删除临时账号失败:", exc)

    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
